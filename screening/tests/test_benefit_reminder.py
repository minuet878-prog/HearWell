"""#855 (docs/planning/hearing-aid-guide/benefit-reminder-spec.md): the email 助聽器效益重測提醒,
sent the day hearing aids are worn 3 months, the day a second IOI-HA can be done. Its numbers
(1 to 8) are the spec's 驗收條件. It never writes a real email: Django's tests keep them in
mail.outbox."""

import json
import re
from datetime import date, timedelta
from io import StringIO
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.core import mail
from django.core.management import call_command
from django.db import connection
from django.test import Client, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from screening import models
from screening.models import (
    AidAndSubsidy,
    BenefitReminder,
    BenefitReminderSent,
    GuestMonth,
    Questionnaire,
    RetestReminder,
    RetestReminderSent,
    User,
)
from screening.questionnaires import ioi_ha
from screening.tests import test_layout, test_reminder_switch, test_retest_reminder_mail
from screening.tests.helpers import consented_user, took_ioi_ha

FITTED_ON = date(2026, 8, 17)
DUE_ON = date(2026, 11, 17)  # + 3 months
MAILS = test_retest_reminder_mail.__name__

# The owner's words, settled on 2026-12-23 (the spec, its 實作中本人補充 among them).
SUBJECT = "聽伴 效益問卷提醒"
BODY = "您開始戴助聽器已經 3 個月了。建議再做一次效益問卷，和第一次比較，看看助聽器的幫助。"
FOOT = "您在聽伴打開了 email 助聽器效益重測提醒，所以收到這封信。不想再收到："
CANCEL_WORDS = (
    "按下「取消提醒」後，這個帳號就不會再收到助聽器效益重測提醒信。"
    "其他提醒、您的帳號和紀錄都不會受影響。"
)
CANCELLED_WORDS = "之後不會再寄助聽器效益重測提醒信給這個帳號。想再收到，可以登入後到帳號設定打開。"
INVALID_WORDS = (
    "這可能是比較舊的提醒信，或連結沒有複製完整。要關掉助聽器效益重測提醒，請登入後到帳號設定。"
)
BUTTON = ">到期時寄 email 提醒我</button>"


@override_settings(SITE_URL="https://tingpal.test")
class BenefitReminderTestCase(test_retest_reminder_mail.ReminderMailTestCase):
    """run_on, person (an account with the 聽覺困擾重測提醒 on) and answer from the other mail."""

    @classmethod
    def setUpTestData(cls):
        call_command("seed_questionnaires", stdout=StringIO())  # IOI-HA

    def wearer(self, username, fitted_on=FITTED_ON, on_since=FITTED_ON, email=None, **kw):
        """Someone with hearing aids since fitted_on (None: no date) and only the benefit
        reminder on, since on_since (None: never turned on)."""
        email = f"{username}@example.com" if email is None else email
        user = consented_user(username=username, email=email, **kw)
        AidAndSubsidy.objects.create(user=user, fitted_on=fitted_on)
        if on_since is not None:
            BenefitReminder.objects.create(user=user, enabled=True, enabled_on=on_since)
        return user


class StepSixTests(BenefitReminderTestCase):
    """1, 7: the home page's step 6."""

    def setUp(self):
        self.enterContext(test_retest_reminder_mail.at(date(2026, 10, 1)))
        self.user = self.wearer("step_six", email="a@example.com", on_since=None)
        self.answer(self.user, date(2026, 9, 1))
        self.client.force_login(self.user)

    def step(self, number):
        home = self.client.get("/").content.decode()
        steps = home[home.index('<ol class="journey-steps"') :].split('<li class="journey-step ')
        return steps[number]

    def press(self):
        """Step 6's own form, as a browser sends it."""
        form = re.search(r"<form .*?</form>", self.step(6), re.S)[0]
        self.assertIn('method="post"', form)
        fields = dict(re.findall(r'name="(\w+)" value="([^"]*)"', form))
        fields.pop("csrfmiddlewaretoken")
        return self.client.post(re.search(r'action="([^"]*)"', form)[1], fields)

    # 1
    def test_one_press_turns_it_on_and_leaves_step_7_s_off(self):
        before = self.step(6)
        self.assertLess(before.index("2026/11/17 起可以再做一次。"), before.index(BUTTON))
        self.assertIn(BUTTON, self.step(7))
        response = self.press()
        # Back to step 6, which a browser opens to show what the link names.
        self.assertRedirects(response, "/#benefit-reminder", fetch_redirect_response=False)
        reminder = BenefitReminder.objects.get(user=self.user)
        self.assertEqual((reminder.enabled, reminder.enabled_on), (True, date(2026, 10, 1)))
        after = self.step(6)
        self.assertIn('id="benefit-reminder"', after)
        self.assertIn("已開啟，到期會寄到 a@example.com", after)
        self.assertNotIn(BUTTON, after)
        self.assertIn(BUTTON, self.step(7))
        self.assertFalse(RetestReminder.objects.exists())

    def test_one_press_leaves_step_7_s_on(self):
        RetestReminder.objects.create(user=self.user, enabled=True, enabled_on=date(2026, 9, 1))
        self.press()
        self.assertTrue(BenefitReminder.objects.get(user=self.user).enabled)
        reminder = RetestReminder.objects.get(user=self.user)
        self.assertEqual((reminder.enabled, reminder.enabled_on), (True, date(2026, 9, 1)))
        self.assertIn("已開啟，到期會寄到 a@example.com", self.step(7))

    def test_turning_step_7_s_on_leaves_step_6_s_off(self):
        self.client.post(reverse("retest_reminder"), {"enabled": "1", "next": "/"})
        self.assertIn("已開啟，到期會寄到 a@example.com", self.step(7))
        self.assertIn(BUTTON, self.step(6))
        self.assertFalse(BenefitReminder.objects.exists())

    # 7
    def test_without_an_email_or_unconfirmed_it_leads_to_the_account_settings(self):
        for email, link in (
            ("", "到帳號設定補上 email"),
            ("a@example.com", "到帳號設定重寄確認信"),
        ):
            with self.subTest(email=email):
                User.objects.filter(pk=self.user.pk).update(email=email, confirmed_email="")
                step = self.step(6)
                self.assertRegex(step, rf'<a [^>]*href="/account"[^>]*>{link}</a>')
                self.assertNotIn(BUTTON, step)
                self.client.post(reverse("benefit_reminder"), {"enabled": "1"})
                self.assertFalse(BenefitReminder.objects.exists())

    def test_only_until_its_day_and_with_a_fitting_date(self):
        AidAndSubsidy.objects.update(fitted_on=date(2026, 7, 1))  # 3 months today
        self.assertNotIn(BUTTON, self.step(6))
        self.assertIn("做效益問卷", self.step(6))
        AidAndSubsidy.objects.update(fitted_on=None)
        self.assertNotIn(BUTTON, self.step(6))


class TurnedOnAndOffTests(BenefitReminderTestCase):
    def setUp(self):
        self.user = self.wearer("own", on_since=None)
        self.other = self.wearer("other")
        self.client.force_login(self.user)
        self.url = reverse("benefit_reminder")

    def test_only_one_s_own(self):
        self.client.post(self.url, {"enabled": "1"})
        self.client.post(self.url, {"enabled": "0"})
        self.assertFalse(BenefitReminder.objects.get(user=self.user).enabled)
        other = BenefitReminder.objects.get(user=self.other)
        self.assertEqual((other.enabled, other.enabled_on), (True, FITTED_ON))

    def test_signed_out_changes_nothing(self):
        self.client.logout()
        response = self.client.post(self.url, {"enabled": "1"})
        self.assertTrue(response.url.startswith(reverse("login")))
        self.assertFalse(BenefitReminder.objects.filter(user=self.user).exists())

    def test_only_post_with_on_or_off(self):
        self.assertEqual(self.client.get(self.url).status_code, 405)
        self.assertEqual(self.client.post(self.url, {"enabled": "yes"}).status_code, 400)


class WhenItIsSentTests(BenefitReminderTestCase):
    # 2
    def test_once_on_the_day_3_months_are_worn(self):
        user = self.wearer("due_today")
        self.assertEqual(self.run_on(DUE_ON - timedelta(days=1)), [])
        self.assertEqual(self.run_on(DUE_ON), ["due_today@example.com"])
        self.assertEqual(self.run_on(DUE_ON, hour=15), [])
        self.assertEqual(self.run_on(DUE_ON + timedelta(days=1)), [])
        sent = BenefitReminderSent.objects.get()
        self.assertEqual((sent.user, sent.due_on, sent.attempts), (user, DUE_ON, 1))
        self.assertEqual(GuestMonth.objects.get().reminders_sent, 1)

    # 3
    def test_a_changed_fitting_date_moves_the_day(self):
        user = self.wearer("moved")
        AidAndSubsidy.objects.filter(user=user).update(fitted_on=date(2026, 8, 25))
        self.assertEqual(self.run_on(DUE_ON), [])
        self.assertEqual(self.run_on(date(2026, 11, 25)), ["moved@example.com"])

    def test_no_fitting_date_nothing_to_send(self):
        user = self.wearer("no_date")
        AidAndSubsidy.objects.filter(user=user).update(fitted_on=None)
        self.wearer("no_aid_record", on_since=None)
        BenefitReminder.objects.create(
            user=consented_user(username="no_aid", email="n@example.com"),
            enabled=True,
            enabled_on=FITTED_ON,
        )
        self.assertEqual(self.run_on(DUE_ON), [])

    # 4
    def test_not_once_the_second_one_is_done(self):
        # The run missed the day itself; the second was done on it.
        user = self.wearer("done")
        took_ioi_ha(user, date(2026, 8, 20))
        took_ioi_ha(user, DUE_ON)
        self.assertEqual(self.run_on(DUE_ON + timedelta(days=1)), [])
        self.assertFalse(BenefitReminderSent.objects.exists())

    def test_two_done_before_3_months_do_not_count(self):
        # As step 6 of the 照顧旅程 (the owner, 2026-12-23).
        user = self.wearer("early")
        took_ioi_ha(user, date(2026, 8, 20))
        took_ioi_ha(user, date(2026, 9, 20))
        self.assertEqual(self.run_on(DUE_ON), ["early@example.com"])

    def test_sent_without_a_first_one_too(self):
        # The owner's pick (實作中本人補充 3): whoever turned it on gets it.
        self.wearer("no_first")
        self.assertEqual(self.run_on(DUE_ON), ["no_first@example.com"])

    # 5
    def test_each_reminder_sends_only_its_own(self):
        retest_only = self.person("retest_only")
        AidAndSubsidy.objects.create(user=retest_only, fitted_on=FITTED_ON)
        benefit_only = self.wearer("benefit_only")
        self.answer(benefit_only, test_retest_reminder_mail.ANSWERED_ON)
        self.run_on(DUE_ON)
        self.assertEqual(
            {message.to[0]: message.subject for message in mail.outbox},
            {
                "retest_only@example.com": test_retest_reminder_mail.SUBJECT,
                "benefit_only@example.com": SUBJECT,
            },
        )
        self.assertEqual(len(mail.outbox), 2)
        self.assertEqual(RetestReminderSent.objects.get().user, retest_only)
        self.assertEqual(BenefitReminderSent.objects.get().user, benefit_only)

    def test_both_on_and_due_the_same_day_send_one_each(self):
        user = self.person("both")
        AidAndSubsidy.objects.create(user=user, fitted_on=FITTED_ON)
        BenefitReminder.objects.create(user=user, enabled=True, enabled_on=FITTED_ON)
        self.run_on(DUE_ON)
        self.assertCountEqual(
            [message.subject for message in mail.outbox],
            [SUBJECT, test_retest_reminder_mail.SUBJECT],
        )

    # 7, and the accounts the other mail leaves out
    def test_only_when_on_to_a_confirmed_email_of_an_active_account(self):
        self.wearer("gets_it")
        self.wearer("never_on", on_since=None)
        off = self.wearer("turned_off")
        BenefitReminder.objects.get(user=off).turn_off()
        self.wearer("no_email", email="")
        unconfirmed = self.wearer("unconfirmed")
        User.objects.filter(pk=unconfirmed.pk).update(confirmed_email="")
        self.wearer("deactivated", is_active=False)
        self.wearer("staff", is_staff=True)
        self.assertEqual(self.run_on(DUE_ON), ["gets_it@example.com"])

    def test_not_when_the_day_had_passed_before_it_was_turned_on(self):
        self.wearer("too_late", on_since=DUE_ON + timedelta(days=1))
        self.assertEqual(self.run_on(DUE_ON + timedelta(days=1)), [])

    def test_not_when_done_or_moved_while_the_run_is_sending_the_others(self):
        changes = {
            "done": lambda user: took_ioi_ha(user, DUE_ON),
            "moved": lambda user: AidAndSubsidy.objects.filter(user=user).update(
                fitted_on=date(2026, 8, 25)
            ),
            "turned_off": lambda user: BenefitReminder.objects.get(user=user).turn_off(),
        }
        for name, change in changes.items():
            with self.subTest(change=name):
                self.wearer(
                    f"first_{name}", fitted_on=date(2026, 8, 16), on_since=date(2026, 8, 16)
                )
                changed = self.wearer(f"changed_{name}")
                took_ioi_ha(changed, date(2026, 8, 20))
                mail.outbox.clear()
                with (
                    test_retest_reminder_mail.at(DUE_ON),
                    patch(
                        f"{test_retest_reminder_mail.COMMAND_LOGGER}.sleep",
                        side_effect=lambda _seconds, change=change, user=changed: change(user),
                    ),
                ):
                    call_command("send_retest_reminders", stdout=StringIO())
                self.assertEqual([m.to[0] for m in mail.outbox], [f"first_{name}@example.com"])

    @override_settings(EMAIL_BACKEND=f"{MAILS}.FailingBackend")
    def test_a_failed_one_is_tried_two_more_days(self):
        self.wearer("fails", email="fails@example.com")
        for days, attempts in ((0, 1), (1, 2), (2, 3)):
            with self.assertLogs(test_retest_reminder_mail.COMMAND_LOGGER, "ERROR"):
                self.run_on(DUE_ON + timedelta(days=days))
            self.assertEqual(BenefitReminderSent.objects.get().attempts, attempts)
        with self.assertNoLogs(test_retest_reminder_mail.COMMAND_LOGGER, "ERROR"):
            self.run_on(DUE_ON + timedelta(days=3))

    @override_settings(RETEST_REMINDER_DAILY_LIMIT=2)
    def test_both_share_the_day_s_limit_the_oldest_first(self):
        self.person("retest_16th", answered_on=date(2026, 5, 16))
        self.wearer("benefit_15th", fitted_on=date(2026, 8, 15), on_since=date(2026, 8, 15))
        self.wearer("benefit_17th")
        self.assertEqual(
            self.run_on(DUE_ON), ["benefit_15th@example.com", "retest_16th@example.com"]
        )
        self.assertEqual(self.run_on(DUE_ON, hour=15), [])
        self.assertEqual(self.run_on(DUE_ON + timedelta(days=1)), ["benefit_17th@example.com"])


class WhatItSaysTests(BenefitReminderTestCase):
    def setUp(self):
        self.user = self.wearer("wang_baba", password="Fake-pass-1357")
        self.run_on(DUE_ON)
        (self.message,) = mail.outbox
        self.html = self.message.alternatives[0].content
        token = BenefitReminder.objects.get(user=self.user).cancel_token
        self.cancel_url = "https://tingpal.test" + reverse("benefit_reminder_cancel", args=[token])

    def test_the_owner_s_words_in_both_forms(self):
        self.assertEqual(self.message.subject, SUBJECT)
        text = self.message.body
        self.assertLess(text.index("wang_baba 您好："), text.index(BODY))
        self.assertLess(text.index(BODY), text.index("做效益問卷：\n"))
        self.assertIn(f"{FOOT}取消提醒\n{self.cancel_url}", text)
        self.assertIn(BODY, self.html)
        self.assertRegex(self.html, r'<a href="[^"]*"[^>]*>做效益問卷</a>')
        self.assertRegex(
            self.html, re.escape(f'{FOOT}<a href="{self.cancel_url}"') + "[^>]*>取消提醒</a>"
        )
        self.assertEqual(self.message.extra_headers["List-Unsubscribe"], f"<{self.cancel_url}>")

    def test_no_score(self):
        for body in (self.message.body, self.html):
            self.assertNotIn("分數", body)
            self.assertNotRegex(body, r"\d+ ?分")

    def test_its_button_signs_in_then_opens_ioi_ha(self):
        (url,) = set(re.findall(r'<a href="([^"]*)"[^>]*>做效益問卷</a>', self.html))
        link = urlsplit(url)
        signed_out = self.client.get(f"{link.path}?{link.query}")
        login = urlsplit(signed_out["Location"])
        self.assertEqual(login.path, reverse("login"))
        (after_login,) = parse_qs(login.query)["next"]
        self.client.login(username="wang_baba", password="Fake-pass-1357")
        questionnaire = Questionnaire.objects.get(code=ioi_ha.CODE)
        self.assertRedirects(
            self.client.get(after_login), reverse("screening", args=[questionnaire.pk])
        )


class CancelTests(BenefitReminderTestCase):
    """6: the mail's 取消提醒, without signing in, turns only this one off."""

    def setUp(self):
        self.user = self.wearer("wang_mama")
        self.reminder = BenefitReminder.objects.get(user=self.user)
        self.retest = RetestReminder.objects.create(
            user=self.user, enabled=True, enabled_on=FITTED_ON
        )
        self.url = reverse("benefit_reminder_cancel", args=[self.reminder.cancel_token])
        self.client = Client(enforce_csrf_checks=True)

    def assert_only_the_benefit_one_is_off(self):
        self.reminder.refresh_from_db()
        self.retest.refresh_from_db()
        self.assertEqual((self.reminder.enabled, self.retest.enabled), (False, True))

    def test_opening_it_cancels_nothing_and_its_button_only_this_one(self):
        page = self.client.get(self.url).content.decode()
        text = test_layout._text(page)
        self.assertIn("取消 email 助聽器效益重測提醒", text)
        self.assertIn("帳號 wang_mama", text)
        self.assertIn(CANCEL_WORDS, text)
        self.reminder.refresh_from_db()
        self.assertTrue(self.reminder.enabled)
        self.assertIn(f'<form method="post" action="{self.url}"', page)
        response = self.client.post(self.url, follow=True)
        self.assertRedirects(response, reverse("benefit_reminder_cancelled"))
        text = test_layout._text(response.content.decode())
        self.assertIn("已取消 email 助聽器效益重測提醒。", text)
        self.assertIn(CANCELLED_WORDS, text)
        self.assert_only_the_benefit_one_is_off()

    def test_a_mail_program_s_one_click(self):
        response = self.client.post(
            self.url,
            "List-Unsubscribe=One-Click",
            content_type="application/x-www-form-urlencoded",
        )
        self.assertContains(response, CANCELLED_WORDS)
        self.assert_only_the_benefit_one_is_off()

    def test_one_reminder_s_code_does_not_cancel_the_other(self):
        for name, token in (
            ("benefit_reminder_cancel", self.retest.cancel_token),
            ("reminder_cancel", self.reminder.cancel_token),
        ):
            with self.subTest(address=name):
                url = reverse(name, args=[token])
                self.assertEqual(self.client.get(url).status_code, 404)
                self.assertEqual(self.client.post(url).status_code, 404)
        self.reminder.refresh_from_db()
        self.retest.refresh_from_db()
        self.assertTrue(self.reminder.enabled and self.retest.enabled)

    def test_an_old_link_says_so(self):
        self.reminder.turn_off()
        self.reminder.turn_on(DUE_ON)
        self.assertContains(self.client.get(self.url), INVALID_WORDS, status_code=404)

    def test_the_pages_are_not_cached_or_referred_and_keep_the_code_to_themselves(self):
        self.user.consents.all().delete()
        self.client.force_login(self.user)  # signed in before agreeing: still opens
        for url in (self.url, reverse("benefit_reminder_cancelled")):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertIn("no-store", response["Cache-Control"])
                self.assertEqual(response["X-Robots-Tag"], "noindex, nofollow")
                self.assertEqual(response["Referrer-Policy"], "no-referrer")
        footer = self.client.get(self.url).content.decode().split("<footer")[1]
        self.assertIn("?page=benefit_reminder_cancel", footer)
        self.assertNotIn(self.reminder.cancel_token, footer)


class DataTests(BenefitReminderTestCase):
    # 8
    def test_deleting_the_account_deletes_the_setting_and_what_was_sent(self):
        leaving, staying = self.wearer("leaving"), self.wearer("staying")
        self.run_on(DUE_ON)
        self.assertEqual(BenefitReminderSent.objects.count(), 2)
        leaving.delete_with_data()
        for model in (BenefitReminder, BenefitReminderSent):
            self.assertEqual(list(model.objects.values_list("user", flat=True)), [staying.pk])

    def test_my_data_says_whether_it_is_on_and_since_when_without_the_code(self):
        user = self.wearer("my_data")
        self.client.force_login(user)
        content = self.client.get(reverse("download_my_data")).content.decode()
        self.assertEqual(
            json.loads(content)["benefit_reminder"],
            {"enabled": True, "enabled_on": FITTED_ON.isoformat()},
        )
        self.assertNotIn(BenefitReminder.objects.get().cancel_token, content)
        BenefitReminder.objects.all().delete()
        data = json.loads(self.client.get(reverse("download_my_data")).content)
        self.assertEqual(data["benefit_reminder"], {"enabled": False, "enabled_on": None})

    def test_the_admin_only_looks_and_never_shows_the_code(self):
        self.wearer("looked_at")
        self.run_on(DUE_ON)
        self.client.force_login(User.objects.create_superuser(username="owner", password="pw"))
        for model, column in (("benefitreminder", "enabled_on"), ("benefitremindersent", "due_on")):
            with self.subTest(model=model):
                changelist = reverse(f"admin:screening_{model}_changelist")
                page = self.client.get(changelist).content.decode()
                (row,) = test_reminder_switch.admin_rows(page)
                self.assertEqual(row["user"], "looked_at")
                self.assertIn(column, row)
                self.assertNotIn(BenefitReminder.objects.get().cancel_token, page)
                add = reverse(f"admin:screening_{model}_add")
                self.assertEqual(self.client.get(add).status_code, 403)

    def test_the_admin_lists_take_the_same_queries_for_two_and_many(self):
        # CODING_STANDARDS 15 (cross review): a row more for each account and each email sent.
        for number in range(2):
            self.wearer(f"two_{number}")
        self.run_on(DUE_ON)
        self.client.force_login(User.objects.create_superuser(username="owner", password="pw"))
        changelists = [
            reverse(f"admin:screening_{model}_changelist")
            for model in ("benefitreminder", "benefitremindersent")
        ]
        queries = {}
        for changelist in changelists:
            self.client.get(changelist)  # the first request also looks up what the admin caches
            with CaptureQueriesContext(connection) as two:
                self.assertContains(self.client.get(changelist), "two_1")
            queries[changelist] = len(two)
        for number in range(5):
            self.wearer(f"many_{number}")
        self.run_on(DUE_ON)
        for changelist in changelists:
            with self.subTest(changelist=changelist), self.assertNumQueries(queries[changelist]):
                self.assertContains(self.client.get(changelist), "many_4")


class SameDayAsTheHomePageTests(BenefitReminderTestCase):
    def test_step_6_s_day_is_the_schedule_s(self):
        user = self.wearer("same_day", fitted_on=date(2026, 8, 31), on_since=date(2026, 8, 31))
        self.answer(user, date(2026, 9, 1))
        self.client.force_login(user)
        with test_retest_reminder_mail.at(date(2026, 11, 29)):
            home = self.client.get("/").content.decode()
        self.assertIn("2026/11/30 起可以再做一次。", home)
        self.assertEqual(self.run_on(date(2026, 11, 29)), [])
        self.assertEqual(self.run_on(date(2026, 11, 30)), ["same_day@example.com"])


class PrivacyTests(TestCase):
    def test_the_notice_covers_it(self):
        self.assertGreaterEqual(models.PRIVACY_UPDATED_ON, date(2026, 12, 23))
        text = test_layout._text(self.client.get(reverse("privacy")).content.decode())
        for words in (
            "您打開 email 助聽器效益重測提醒時，在開始戴助聽器滿 3 個月那天寄一封提醒信給您，"
            "可以隨時取消。",
            "您在「帳號設定」或首頁打開 email 助聽器效益重測提醒後，開始戴助聽器滿 3 個月的"
            "那天早上，我們會寄一封提醒信到您帳號的 email。已經做完第二次效益問卷就不寄。",
            "您在「帳號設定」、首頁或結果頁打開 email 聽覺困擾重測提醒後，",
            "兩種提醒分開打開，取消一種不影響另一種。",
        ):
            with self.subTest(words=words):
                self.assertIn(words, text)
