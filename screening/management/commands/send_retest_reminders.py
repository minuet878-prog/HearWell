import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from time import sleep
from urllib.parse import quote, urlsplit

from anymail.exceptions import AnymailAPIError
from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import F
from django.template import loader
from django.urls import reverse
from django.utils import timezone

from screening.care_journey import second_ioi_ha_done, second_ioi_ha_from
from screening.forms import HELP_ADDRESS
from screening.main_flow import get_user_state, retest_due_on
from screening.models import (
    AidAndSubsidy,
    BenefitReminder,
    BenefitReminderSent,
    Questionnaire,
    RetestReminder,
    RetestReminderSent,
    count_guest,
)
from screening.questionnaires import ioi_ha

logger = logging.getLogger(__name__)

# Resend takes 10 requests a second for the whole team, the password and feedback mails too
# (resend.com/docs/api-reference/rate-limit): at most 2 a second leaves them room.
SEND_INTERVAL = 0.5  # seconds
# Resend's 429 for the quota used up, the day's (free plan) or the month's; its other 429 is the
# rate, rate_limit_exceeded (resend.com/docs/api-reference/errors).
QUOTA_USED_UP = ("daily_quota_exceeded", "monthly_quota_exceeded")


@dataclass(frozen=True)
class Kind:
    """One of the email reminders: each has its own switch and its own record of what was sent,
    both take the same run and the same daily limit (#855)."""

    reminders: type[RetestReminder] | type[BenefitReminder]
    sent: type[RetestReminderSent] | type[BenefitReminderSent]
    # (user, today): the day it falls due and the questionnaire to do again; None: nothing to do.
    falls_due: Callable
    template: str  # its _subject.txt, _email.txt and _email.html
    cancel_view: str


@dataclass(frozen=True)
class Due:
    """An account to send to today (spec #656 誰會收到)."""

    kind: Kind
    reminder: RetestReminder | BenefitReminder
    due_on: date
    questionnaire: Questionnaire  # the home page's own button opens the same one


class QuotaUsedUp(Exception):
    """Resend sends no more: the rest wait for the next day's run, none counted as failed."""


class Command(BaseCommand):
    help = (
        "Send each 聽覺困擾重測提醒 and 助聽器效益重測提醒 falling due today, the oldest first, at "
        "most RETEST_REMINDER_DAILY_LIMIT in all (spec #656, #855; run every day at 09:00 on the "
        "VPS)."
    )

    def handle(self, *args, **options):
        today = timezone.localdate()
        due = sorted(
            (each for kind in KINDS for each in _due(kind, today)),
            key=lambda each: (each.due_on, each.reminder.pk),
        )
        # What the day's earlier runs sent counts too: one run again by hand, or after a restart.
        sent_today = sum(kind.sent.objects.filter(sent_at__date=today).count() for kind in KINDS)
        left = max(settings.RETEST_REMINDER_DAILY_LIMIT - sent_today, 0)
        sent = 0
        for number, each in enumerate(due[:left]):
            if number:
                sleep(SEND_INTERVAL)
            try:
                sent += _send(each, today)
            except QuotaUsedUp:
                break
        self.stdout.write(f"Sent {sent} retest reminder(s).")


def _retest_falls_due(user, today):
    state = get_user_state(user, today)
    if state.life_impact is None:
        return None
    # The home page's 下次篩檢.
    return retest_due_on(state.life_impact), state.retest_questionnaire


def _benefit_falls_due(user, today):
    # The day the 照顧旅程's step 6 opens to its questionnaire, not once that step is done.
    aid = AidAndSubsidy.for_user(user)
    if aid is None or aid.fitted_on is None or second_ioi_ha_done(user, aid.fitted_on):
        return None
    return second_ioi_ha_from(aid.fitted_on), Questionnaire.objects.get(code=ioi_ha.CODE)


KINDS = (
    Kind(
        RetestReminder,
        RetestReminderSent,
        _retest_falls_due,
        "screening/retest_reminder",
        "reminder_cancel",
    ),
    Kind(
        BenefitReminder,
        BenefitReminderSent,
        _benefit_falls_due,
        "screening/benefit_reminder",
        "benefit_reminder_cancel",
    ),
)


def _sendable(reminders):
    """The reminders that may be sent: on, with a confirmed email, of an active account."""
    return (
        # Not the admins: create_superuser makes staff too.
        reminders.objects.filter(enabled=True, user__is_active=True, user__is_staff=False)
        .exclude(user__email="")
        # Only to an email its owner confirmed (security check 2026-11-19).
        .filter(user__confirmed_email=F("user__email"))
        .select_related("user")
    )


def _due(kind, today):
    """A Due for each account to send this kind to today."""
    for reminder in _sendable(kind.reminders):
        due = _due_for(kind, reminder, today)
        if due is None:
            continue
        record = kind.sent.objects.filter(user=reminder.user, due_on=due.due_on).first()
        if record is None or record.to_try_on(today):
            yield due


def _due_for(kind, reminder, today):
    """Its Due when it has fallen due by today, None when not."""
    falls_due = kind.falls_due(reminder.user, today)
    if falls_due is None:
        return None
    due_on, questionnaire = falls_due
    # Already due when it was turned on: not this time (Q6).
    if not reminder.enabled_on <= due_on <= today:
        return None
    return Due(kind, reminder, due_on, questionnaire)


def _send(due, today):
    """1 when it went, 0 when it did not. Written down as sent before it goes, the owner's call on
    the cross review (Codex 3): rather one missed than one twice. A run stopped while sending
    leaves it sent; the home page still says 再做一次."""
    with transaction.atomic():
        # Looked at again just before it goes (cross review, Codex 2): the list was made before
        # the first one went, and since then it may have been turned off, done again and so on.
        sendable = _sendable(due.kind.reminders).select_for_update(of=("self",))
        reminder = sendable.filter(pk=due.reminder.pk).first()
        now = None if reminder is None else _due_for(due.kind, reminder, today)
        if now is None or now.due_on != due.due_on:
            return 0
        # Locked, so a run at the same moment waits, then finds it sent.
        record, created = due.kind.sent.objects.select_for_update().get_or_create(
            user=reminder.user, due_on=now.due_on
        )
        if not record.to_try_on(today):
            return 0
        record.attempts += 1
        record.sent_at = timezone.now()
        record.save()
    try:
        _message(now).send()
    except AnymailAPIError as error:
        if _quota_used_up(error):
            _not_tried(record, created)
            raise QuotaUsedUp from error
        _failed(record, today)
        return 0
    except Exception:
        _failed(record, today)
        return 0
    count_guest("reminders_sent")
    return 1


def _quota_used_up(error):
    # Resend names the limit in its JSON body; anymail keeps the response.
    if error.status_code != 429:
        return False
    try:
        body = error.response.json()
    except ValueError:  # not Resend's JSON (cross review, Codex 4): that one failed, no more
        return False
    # JSON but no object, such as null or a list (Codex's second look at 4): no name either.
    return isinstance(body, dict) and body.get("name") in QUOTA_USED_UP


def _failed(record, today):
    # A fixed message: the mail service's own words may hold the address (Sentry and this
    # machine's log drop them: config.monitoring).
    logger.exception("A retest reminder could not be sent")
    record.sent_at = None
    record.last_failed_on = today
    record.save()


def _not_tried(record, created):
    # Resend's quota used up: as it was before, for the next day's run, not counted as failed.
    if created:
        record.delete()
    else:
        record.attempts -= 1
        record.sent_at = None
        record.save()


def _message(due):
    kind, reminder, user = due.kind, due.reminder, due.reminder.user
    # The home page's 再做一次 or 做效益問卷, through the consent page: it signs in first when
    # needed (signed out, the address alone would open the guest version), then goes straight on.
    path = reverse("screening", args=[due.questionnaire.pk])
    open_url = f"{settings.SITE_URL}{reverse('consent')}?next={quote(path)}"
    cancel_url = settings.SITE_URL + reverse(kind.cancel_view, args=[reminder.cancel_token])
    context = {
        "user": user,
        "open_url": open_url,
        "cancel_url": cancel_url,
        "site_url": settings.SITE_URL,
        "domain": urlsplit(settings.SITE_URL).netloc,
    }
    subject = "".join(loader.render_to_string(f"{kind.template}_subject.txt", context).splitlines())
    message = EmailMultiAlternatives(
        subject,
        loader.render_to_string(f"{kind.template}_email.txt", context),
        settings.DEFAULT_FROM_EMAIL,
        [user.email],
        reply_to=[HELP_ADDRESS],
        # RFC 8058: Gmail and Outlook show 取消訂閱 and POST to the cancel address themselves.
        headers={
            "List-Unsubscribe": f"<{cancel_url}>",
            "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
        },
    )
    message.attach_alternative(
        loader.render_to_string(f"{kind.template}_email.html", context), "text/html"
    )
    return message
