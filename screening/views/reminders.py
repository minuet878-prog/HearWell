from dataclasses import dataclass

from django.http import HttpResponseBadRequest, HttpResponseRedirect
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from screening.models import BenefitReminder, RetestReminder
from screening.views.common import email_link_page, form_address, health_data_page, safe_next


@dataclass(frozen=True)
class Kind:
    """One of the two email reminders, each turned on and cancelled by itself (#855): what its
    cancel pages call it, what they say cancelling leaves alone (the owner's words), and its own
    addresses."""

    model: type[RetestReminder] | type[BenefitReminder]
    name: str
    unaffected: str
    cancel_view: str
    cancelled_view: str


RETEST = Kind(
    RetestReminder,
    "聽覺困擾重測提醒",
    "您的帳號和篩檢紀錄",
    "reminder_cancel",
    "reminder_cancelled",
)
BENEFIT = Kind(
    BenefitReminder,
    "助聽器效益重測提醒",
    "其他提醒、您的帳號和紀錄",
    "benefit_reminder_cancel",
    "benefit_reminder_cancelled",
)


@form_address
@health_data_page
def retest_reminder(request):
    return _turn(request, RETEST)


@form_address
@health_data_page
def benefit_reminder(request):
    return _turn(request, BENEFIT)


def _turn(request, kind):
    # #659 (spec #656 acceptance 2, 3, 5, 6): request.user's own reminder on (enabled=1) or off
    # (0), from the account settings, (#661) a result page or the home page, back to its next.
    enabled = request.POST.get("enabled")
    if enabled not in ("0", "1"):
        return HttpResponseBadRequest()
    user = request.user
    if enabled == "0":
        reminder = kind.model.objects.filter(user=user).first()
        if reminder is not None:
            reminder.turn_off()
    # Without one there is nowhere to send it (acceptance 5); without its 確認信 answered, it
    # may be someone else's (security check 2026-11-19).
    elif user.email_confirmed:
        reminder, _ = kind.model.objects.get_or_create(user=user)
        reminder.turn_on(timezone.localdate())
    return HttpResponseRedirect(safe_next(request) or reverse("account_settings"))


# RFC 8058's one-click: a mail program POSTs List-Unsubscribe=One-Click to this address without a
# CSRF token, so the cancel code alone says whose reminder it is (spec #656).
@csrf_exempt
@require_http_methods(["GET", "POST"])
def reminder_cancel(request, token):
    return _cancel(request, token, RETEST)


@csrf_exempt
@require_http_methods(["GET", "POST"])
def benefit_reminder_cancel(request, token):
    return _cancel(request, token, BENEFIT)


def _cancel(request, token, kind):
    """#662 (spec #656 acceptance 32-38): GET only shows the page, since an email scanner opening
    the link must not cancel; POST, its button or a mail program's one-click, turns it off."""
    if request.method == "GET":
        reminder = kind.model.objects.select_related("user").filter(cancel_token=token).first()
        if reminder is not None:
            return email_link_page(
                request, "screening/reminder_cancel.html", {"kind": kind, "reminder": reminder}
            )
    elif kind.model.cancel(token):  # one already off answers the same
        if request.POST.get("List-Unsubscribe") == "One-Click":
            # RFC 8058: a mail program's one-click is answered here, not sent on.
            return _cancelled(request, kind)
        return HttpResponseRedirect(reverse(kind.cancelled_view))
    # Wrong, or gone with its account: the same answer for both.
    return email_link_page(request, "screening/reminder_invalid.html", {"kind": kind}, status=404)


@require_http_methods(["GET"])
def reminder_cancelled(request):
    return _cancelled(request, RETEST)


@require_http_methods(["GET"])
def benefit_reminder_cancelled(request):
    return _cancelled(request, BENEFIT)


def _cancelled(request, kind):
    return email_link_page(request, "screening/reminder_cancelled.html", {"kind": kind})
