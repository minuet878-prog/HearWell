"""#659 (spec #656 acceptance 1-6, 43-45, 40), #855: the two email reminders turned on and off
in the account settings, a row and a switch each in one block (the owner's pick 甲, 2026-12-23)."""

import json
import re
from datetime import UTC, date, datetime
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from screening.models import RetestReminder, Submission, User
from screening.questionnaires import hhie_s
from screening.tests import test_layout
from screening.tests.helpers import consented_user, submission_with_answers

TAIPEI = ZoneInfo("Asia/Taipei")
# 01:00 on 2026/11/17 in Taiwan, still the 16th in UTC: the day it was turned on is Taiwan's.
NOW = datetime(2026, 11, 16, 17, tzinfo=UTC)
# Acceptance 13: 「✓ 已開啟，到期會寄到〈信箱〉」, the tick drawn before the words. Only the result
# page's offer says this now (test_result_reminder borrows it).
TICKED_ON = re.compile(
    r'<p class="reminder-on[^"]*"><svg [^>]*aria-hidden="true"[^>]*>'
    r'<path d="M5 12\.5l4\.5 4\.5L19 7\.5"/></svg>'
    r"<span[^>]*>已開啟，到期會寄到 ([^<]+)</span></p>"
)

# A row: the reminder's name, one short line saying whether it is on, and its switch.
RETEST, BENEFIT = "聽覺困擾重測", "助聽器效益重測"
STATE_LINE = re.compile(
    r'<h3 id="[\w-]+" class="reminder-name m-0">([^<]+)</h3>\s*'
    r'<p class="reminder-state m-0([^"]*)">([^<]+)</p>'
)
SWITCH = re.compile(
    r'<button class="reminder-switch[^"]*" type="submit" role="switch" aria-checked="(\w+)" '
    r'aria-labelledby="([\w-]+)">'
)
OFF, ON = ("", "沒有打開"), (" text-primary font-bold", "已打開")
# What the section no longer says: the reasons are in the privacy notice.
GONE = ("打開後，上次做完滿半年", "目前", "會寄到", "已開啟")


def admin_rows(page):
    """What each row of an admin list shows, by column; a yes/no icon by its alt text."""
    rows = re.findall(r"<tr>(.*?)</tr>", page.split("<tbody>")[1].split("</tbody>")[0], re.S)
    return [
        {
            name: test_layout._text(re.sub(r'<img [^>]*alt="(\w+)"[^>]*>', r"\1", cell))
            for name, cell in re.findall(r'class="field-(\w+)[^"]*">(.*?)</t[dh]>', row, re.S)
        }
        for row in rows
    ]


class ReminderSwitchTests(TestCase):
    fixtures = ("questions_fixture.json",)  # HHIE-S

    def setUp(self):
        self.enterContext(patch("django.utils.timezone.now", return_value=NOW))
        self.user = consented_user(username="reminder_a", email="a@example.com")
        self.client.force_login(self.user)
        self.url = reverse("retest_reminder")

    def _page(self):
        response = self.client.get(reverse("account_settings"))
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        start = content.index('<section id="retest-reminder"')
        return content[start : content.index("</section>", start)]

    def _states(self, page):
        """Each row's state line by the reminder's name."""
        return {name: (tone, words) for name, tone, words in STATE_LINE.findall(page)}

    def _switches(self, page):
        """Each switch's aria-checked by the name screen readers read for it."""
        names = dict(re.findall(r'<h3 id="([\w-]+)"[^>]*>([^<]+)</h3>', page))
        return {names[id_]: checked for checked, id_ in SWITCH.findall(page)}

    def _section(self):
        """The text of the account settings' email 提醒 section."""
        return test_layout._text(self._page())

    def _hhie_s(self, on):
        """An HHIE-S record made at noon, Taiwan time, on that day."""
        submission = submission_with_answers(self.user, hhie_s.CODE, [0] * 10)
        moment = datetime(on.year, on.month, on.day, 12, tzinfo=TAIPEI)
        Submission.objects.filter(pk=submission.pk).update(created_at=moment)
        return submission

    def _turn(self, enabled, **fields):
        return self.client.post(self.url, {"enabled": enabled, **fields})

    def _reminder(self):
        return RetestReminder.objects.get(user=self.user)

    # 1
    def test_off_by_default_says_so_under_the_title(self):
        page = self._page()
        self.assertEqual(self._states(page), {RETEST: OFF, BENEFIT: OFF})
        self.assertEqual(self._switches(page), {RETEST: "false", BENEFIT: "false"})
        text = test_layout._text(page)
        for words in GONE:
            self.assertNotIn(words, text)
        self.assertFalse(RetestReminder.objects.filter(user=self.user, enabled=True).exists())

    # 2
    def test_turning_it_on_keeps_taiwan_s_day_and_leaves_the_other_off(self):
        response = self._turn("1")
        self.assertRedirects(response, reverse("account_settings"), fetch_redirect_response=False)
        reminder = self._reminder()
        self.assertTrue(reminder.enabled)
        self.assertEqual(reminder.enabled_on, date(2026, 11, 17))
        page = self._page()
        self.assertEqual(self._states(page), {RETEST: ON, BENEFIT: OFF})
        self.assertEqual(self._switches(page), {RETEST: "true", BENEFIT: "false"})
        text = test_layout._text(page)
        for words in GONE:
            self.assertNotIn(words, text)

    # Spec #741 (the owner at acceptance, 2026-11-21): on and not yet due, the block names no
    # date; the home page's countdown says when.
    def test_on_and_not_due_names_no_date(self):
        self._hhie_s(date(2026, 6, 1))
        self._turn("1")
        page = self._page()
        text = test_layout._text(page)
        for words in ("下次篩檢", "2026/12/01", "早上 9 點寄信"):
            with self.subTest(words=words):
                self.assertNotIn(words, text)
        self.assertEqual(self._states(page)[RETEST], ON)
        self.assertEqual(self._switches(page)[RETEST], "true")
        # Not due yet: the home page has the date.
        home = test_layout._text(self.client.get(reverse("index")).content.decode())
        self.assertIn("2026/12/01", home)

    # 3
    def test_turning_it_off(self):
        self._turn("1")
        response = self._turn("0")
        self.assertRedirects(response, reverse("account_settings"), fetch_redirect_response=False)
        reminder = self._reminder()
        self.assertFalse(reminder.enabled)
        self.assertIsNone(reminder.enabled_on)
        page = self._page()
        self.assertEqual(self._states(page), {RETEST: OFF, BENEFIT: OFF})
        self.assertEqual(self._switches(page), {RETEST: "false", BENEFIT: "false"})

    def test_on_again_has_a_new_cancel_code(self):
        self._turn("1")
        first = self._reminder().cancel_token
        self._turn("1")  # pressed twice: still the same reminder
        self.assertEqual(self._reminder().cancel_token, first)
        self._turn("0")
        self._turn("1")
        again = self._reminder()
        self.assertTrue(again.enabled)
        self.assertNotEqual(again.cancel_token, first)
        self.assertGreaterEqual(len(again.cancel_token), 43)  # token_urlsafe(32)

    # Spec #741 (the owner at acceptance, 2026-11-21): on and due, the block no longer asks for
    # it now nor links to it, whether it fell due before the day it was turned on or that day;
    # the home page asks for the retest.
    def test_on_and_due_neither_asks_for_it_now_nor_names_a_date(self):
        record = self._hhie_s(date(2026, 3, 10))
        self._turn("1")
        for last in (date(2026, 3, 10), date(2026, 5, 17)):  # due before 11/17, due on 11/17
            with self.subTest(last=last):
                moment = datetime(last.year, last.month, last.day, 12, tzinfo=TAIPEI)
                Submission.objects.filter(pk=record.pk).update(created_at=moment)
                page = self._page()
                text = test_layout._text(page)
                for words in (
                    "您現在就可以再做一次",
                    "再做一次",
                    "上一次是",
                    "不另外寄信",
                    "下次篩檢",
                ):
                    with self.subTest(words=words):
                        self.assertNotIn(words, text)
                screening = reverse("screening", args=[record.questionnaire.pk])
                self.assertNotIn(f'href="{screening}"', page)
                self.assertNotIn("<a ", page)
                self.assertEqual(self._states(page)[RETEST], ON)
                self.assertEqual(self._switches(page)[RETEST], "true")
                # Due indeed: the home page asks for it.
                home = self.client.get(reverse("index")).content.decode()
                self.assertIn(f'href="{screening}">再做一次', home)

    def test_off_says_nothing_of_doing_it_now(self):
        self._hhie_s(date(2026, 3, 10))
        self.assertNotIn("您現在就可以再做一次", self._section())

    # 5
    def test_without_an_email_it_cannot_be_turned_on(self):
        self.user.email = ""
        self.user.save()
        page = self._page()
        text = test_layout._text(page)
        self.assertEqual(self._states(page), {RETEST: OFF, BENEFIT: OFF})
        self.assertEqual(self._switches(page), {})
        self.assertEqual(text.count("您還沒有設定email"), 1)
        self.assertNotIn(f'action="{self.url}"', page)
        self._turn("1")
        self.assertFalse(RetestReminder.objects.filter(user=self.user, enabled=True).exists())

    def test_unconfirmed_says_why_once_and_only_one_already_on_can_be_turned(self):
        self._turn("1")
        User.objects.filter(pk=self.user.pk).update(confirmed_email="")
        page = self._page()
        self.assertEqual(self._states(page), {RETEST: ON, BENEFIT: OFF})
        self.assertEqual(self._switches(page), {RETEST: "true"})
        self.assertEqual(page.count("您的 email 還沒確認，確認以後才能收提醒。"), 1)
        self.assertIn(">重寄確認信</button>", page)
        self._turn("0")
        self.assertFalse(self._reminder().enabled)

    # 6
    def test_each_row_s_own_form_turns_only_that_one_on_and_off_without_javascript(self):
        for name, url, other in (
            (RETEST, self.url, BENEFIT),
            (BENEFIT, reverse("benefit_reminder"), RETEST),
        ):
            for turned in ("true", "false"):
                with self.subTest(name=name, turned=turned):
                    forms = re.findall(r"<form .*?</form>", self._page(), re.S)
                    form = next(f for f in forms if f'action="{url}"' in f)
                    self.assertIn('method="post"', form)
                    fields = dict(re.findall(r'name="(\w+)" value="([^"]*)"', form))
                    fields.pop("csrfmiddlewaretoken")
                    self.client.post(url, fields)
                    page = self._page()
                    self.assertEqual(self._switches(page), {name: turned, other: "false"})
                    state = ON if turned == "true" else OFF
                    self.assertEqual(self._states(page), {name: state, other: OFF})

    # #661 sends the result page's form here too: back to its next, a same-site one only.
    def test_back_to_a_same_site_next(self):
        response = self._turn("1", next="/my_hearing")
        self.assertRedirects(response, "/my_hearing", fetch_redirect_response=False)
        response = self._turn("0", next="https://example.com/")
        self.assertRedirects(response, reverse("account_settings"), fetch_redirect_response=False)

    def test_signed_out_changes_nothing(self):
        self.client.logout()
        response = self._turn("1")
        self.assertTrue(response.url.startswith(reverse("login")))
        self.assertFalse(RetestReminder.objects.exists())

    def test_only_post_with_on_or_off(self):
        self.assertEqual(self.client.get(self.url).status_code, 405)
        self.assertEqual(self._turn("yes").status_code, 400)
        self.assertFalse(RetestReminder.objects.exists())

    def test_only_one_s_own_reminder(self):
        other = consented_user(username="reminder_b", email="b@example.com")
        RetestReminder.objects.create(user=other, enabled=True, enabled_on=date(2026, 11, 1))
        self._turn("1")
        self._turn("0")
        other_reminder = RetestReminder.objects.get(user=other)
        self.assertTrue(other_reminder.enabled)
        self.assertEqual(other_reminder.enabled_on, date(2026, 11, 1))


class ReminderDataTests(TestCase):
    """Spec #656 acceptance 43-45: deleting the account, 下載我的資料, the admin."""

    def setUp(self):
        self.user = consented_user(username="reminder_data", email="d@example.com")
        self.reminder = RetestReminder.objects.create(
            user=self.user, enabled=True, enabled_on=date(2026, 11, 3)
        )

    # 43
    def test_deleting_the_account_deletes_the_reminder(self):
        other = consented_user(username="reminder_kept", email="k@example.com")
        RetestReminder.objects.create(user=other, enabled=True, enabled_on=date(2026, 11, 3))
        self.user.delete_with_data()
        self.assertEqual(list(RetestReminder.objects.values_list("user", flat=True)), [other.pk])

    # 44
    def test_my_data_says_whether_it_is_on_and_since_when_without_the_code(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("download_my_data"))
        self.assertEqual(
            json.loads(response.content)["retest_reminder"],
            {"enabled": True, "enabled_on": "2026-11-03"},
        )
        self.assertNotIn(self.reminder.cancel_token, response.content.decode())

    def test_my_data_without_one_says_off(self):
        RetestReminder.objects.all().delete()
        self.client.force_login(self.user)
        data = json.loads(self.client.get(reverse("download_my_data")).content)
        self.assertEqual(data["retest_reminder"], {"enabled": False, "enabled_on": None})

    # 45
    def test_the_admin_only_looks_and_never_shows_the_code(self):
        admin = User.objects.create_superuser(username="reminder_admin", password="pw")
        self.client.force_login(admin)
        changelist = reverse("admin:screening_retestreminder_changelist")
        page = self.client.get(changelist).content.decode()
        headers = re.findall(r'<th scope="col" class="[^"]*column-(\w+)', page)
        self.assertEqual(headers, ["user", "enabled", "enabled_on"])
        self.assertEqual(
            admin_rows(page),
            [{"user": "reminder_data", "enabled": "True", "enabled_on": "2026年11月3日"}],
        )
        change = reverse("admin:screening_retestreminder_change", args=[self.reminder.pk])
        detail = self.client.get(change)
        self.assertEqual(detail.status_code, 200)
        self.assertContains(detail, "reminder_data")
        for content in (page, detail.content.decode()):
            self.assertNotIn(self.reminder.cancel_token, content)
        add = reverse("admin:screening_retestreminder_add")
        self.assertNotIn(add, page)
        self.assertEqual(self.client.get(add).status_code, 403)
        self.assertEqual(self.client.post(change, {"enabled": ""}).status_code, 403)
        delete = reverse("admin:screening_retestreminder_delete", args=[self.reminder.pk])
        self.assertEqual(self.client.post(delete, {"post": "yes"}).status_code, 403)
        self.assertTrue(RetestReminder.objects.get(pk=self.reminder.pk).enabled)

    def test_the_admin_list_takes_the_same_queries_for_many(self):
        # CODING_STANDARDS 15 (cross review): a row more for each account that turns it on.
        # Two rows, then seven (Codex's second look: two and many, as the standard says).
        self.client.force_login(User.objects.create_superuser(username="owner", password="pw"))
        second = consented_user(username="reminder_second", email="s@example.com")
        RetestReminder.objects.create(user=second, enabled=True, enabled_on=date(2026, 11, 3))
        changelist = reverse("admin:screening_retestreminder_changelist")
        self.client.get(changelist)  # the first request also looks up what the admin caches
        with CaptureQueriesContext(connection) as two:
            self.assertContains(self.client.get(changelist), "reminder_second")
        for number in range(5):
            user = consented_user(username=f"many_{number}", email=f"m{number}@example.com")
            RetestReminder.objects.create(user=user, enabled=True, enabled_on=date(2026, 11, 3))
        with self.assertNumQueries(len(two)):
            self.assertContains(self.client.get(changelist), "many_4")
