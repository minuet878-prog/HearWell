"""#854: 出生年 filled in and edited from account settings, on a page of its own with the register
page's field, checks and age. The numbers are the issue's acceptance criteria."""

import re

from django.test import TestCase
from django.urls import reverse

from screening.models import Submission, User
from screening.tests import test_birth_age, test_layout, test_report, test_system_messages
from screening.tests.helpers import consented_user

BIRTH_YEAR = reverse("birth_year")
ACCOUNT = reverse("account_settings")
NOTE = "要修改請寫信到"
COPY = "data-copy="


def _main(response):
    content = response.content.decode()
    return content[content.index("<main") : content.index("</main>")]


class AccountRowTests(TestCase):
    def setUp(self):
        self.user = consented_user(username="row_a", email="a@example.com", birth_year=1955)
        self.client.force_login(self.user)

    def _blank(self):
        self.user.birth_year = None
        self.user.save()

    def _row(self):
        """(the words shown, the link's words, its name for screen readers) of 出生年's row."""
        row = re.search(r"<dt[^>]*>出生年</dt>(.*?)</div>", _main(self.client.get(ACCOUNT)), re.S)
        value = re.search(r"<dd[^>]*>(.*?)</dd>", row.group(1), re.S).group(1)
        links = re.findall(
            rf'<a class="btn btn-outline-primary btn-pill" href="{BIRTH_YEAR}" '
            r'aria-label="([^"]*)">([^<]*)</a>',
            row.group(1),
        )
        self.assertEqual(len(links), 1)
        return test_layout._text(value), links[0][1], links[0][0]

    # 1
    def test_a_blank_one_offers_to_set_it(self):
        self._blank()
        self.assertEqual(self._row(), ("未填", "設定", "設定出生年"))

    # 2
    def test_a_filled_one_offers_to_change_it(self):
        self.assertEqual(self._row(), ("民國 44 年（1955）", "修改", "修改出生年"))

    # 3
    def test_neither_says_to_write_and_the_footer_still_has_the_address(self):
        for blank in (False, True):
            with self.subTest(blank=blank):
                if blank:
                    self._blank()
                response = self.client.get(ACCOUNT)
                self.assertNotIn(NOTE, _main(response))
                self.assertNotIn(COPY, _main(response))
                footer = test_layout._footer(response.content.decode())
                self.assertIn('href="mailto:hearwellweb@gmail.com"', footer)
                self.assertIn('data-copy="hearwellweb@gmail.com"', footer)


class BirthYearPageTests(test_birth_age.BirthAgePlace, TestCase):
    def setUp(self):
        self.user = consented_user(username="edit_a", email="a@example.com")
        self.other = consented_user(username="edit_b", email="b@example.com", birth_year=1940)
        self.client.force_login(self.user)

    def _fill(self, year):
        User.objects.filter(pk=self.user.pk).update(birth_year=year)

    def _saved(self, user=None):
        return User.objects.get(pk=(user or self.user).pk).birth_year

    def _value(self, response):
        field = re.search(r'<input[^>]*name="roc_birth_year"[^>]*>', _main(response)).group()
        value = re.search(r'value="([^"]*)"', field)
        return value.group(1) if value else ""

    # 4
    def test_a_blank_one_opens_empty_with_the_agreed_words(self):
        response = self.client.get(BIRTH_YEAR)
        main = _main(response)
        self.assertRegex(main, r"<h1[^>]*>出生年</h1>")
        self.assertIn('<label for="id_roc_birth_year">民國出生年（選填）</label>', main)
        self.assertRegex(main, r'<button type="submit"[^>]*>儲存</button>')
        self.assertRegex(main, rf'<a [^>]*href="{ACCOUNT}" data-return-link>取消，回帳號設定</a>')
        self.assertEqual(self._value(response), "")
        self.assertNotIn("<select", main)

    # 5, 6: the script and its place are the register page's; what it shows is in e2e.
    def test_a_filled_one_opens_with_its_year_and_the_age_place(self):
        self._fill(1955)
        response = self.client.get(BIRTH_YEAR)
        self.assertEqual(self._value(response), "44")
        self.assert_age_place(response)

    # 7
    def test_a_good_year_is_saved_and_account_settings_says_so(self):
        response = self.client.post(BIRTH_YEAR, {"roc_birth_year": "44"}, follow=True)
        self.assertRedirects(response, ACCOUNT)
        self.assertEqual(self._saved(), 1955)
        self.assertEqual(
            test_system_messages.banners(response.content.decode()),
            [("success", "status", "出生年已更新。")],
        )
        self.assertIn("民國 44 年（1955）", test_layout._text(_main(response)))

    # 8
    def test_clearing_it_makes_it_blank_again(self):
        self._fill(1955)
        response = self.client.post(BIRTH_YEAR, {"roc_birth_year": ""}, follow=True)
        self.assertRedirects(response, ACCOUNT)
        self.assertIsNone(self._saved())
        self.assertEqual(
            test_system_messages.banners(response.content.decode()),
            [("success", "status", "出生年已更新。")],
        )
        self.assertRegex(test_layout._text(_main(response)), r"出生年\s*未填")

    # 9
    def test_what_registering_refuses_is_not_saved_and_stays_in_the_box(self):
        self._fill(1955)
        too_young = str(test_birth_age.this_roc_year() - 17)
        for typed in ("0", too_young, "abc"):
            with self.subTest(typed=typed):
                registering = self.client_class().post(
                    reverse("register"), {"roc_birth_year": typed}
                )
                response = self.client.post(BIRTH_YEAR, {"roc_birth_year": typed})
                self.assertEqual(response.status_code, 200)
                errors = response.context["form"].errors["roc_birth_year"]
                self.assertEqual(errors, registering.context["form"].errors["roc_birth_year"])
                self.assertIn(errors[0], _main(response))
                self.assertEqual(self._value(response), typed)
                self.assertRegex(
                    _main(response), r'<input[^>]*name="roc_birth_year"[^>]* autofocus'
                )
                self.assertEqual(self._saved(), 1955)

    # 10
    def test_only_the_signed_in_accounts_birth_year_changes(self):
        def everything_else(user):
            fields = User.objects.filter(pk=user.pk).values().get()
            return {name: value for name, value in fields.items() if name != "birth_year"}

        before = everything_else(self.user)
        self.client.post(
            f"{BIRTH_YEAR}?user={self.other.pk}&id={self.other.pk}",
            {
                "roc_birth_year": "44",
                "user": self.other.pk,
                "id": self.other.pk,
                "pk": self.other.pk,
                "username": "someone_else",
                "email": "changed@example.com",
                "is_superuser": "1",
            },
        )
        self.assertEqual(self._saved(), 1955)
        self.assertEqual(self._saved(self.other), 1940)
        self.assertEqual(everything_else(self.user), before)

    # 11
    def test_signed_out_it_goes_to_log_in_and_changes_nothing(self):
        self._fill(1955)
        self.client.logout()
        login = f"{reverse('login')}?next={BIRTH_YEAR}"
        self.assertRedirects(self.client.get(BIRTH_YEAR), login)
        self.assertRedirects(self.client.post(BIRTH_YEAR, {"roc_birth_year": "30"}), login)
        self.assertEqual(self._saved(), 1955)

    def test_it_is_never_cached(self):
        # On a shared computer, Back after logging out does not show the year.
        self.assertIn("no-store", self.client.get(BIRTH_YEAR)["Cache-Control"])


class RecordsStayTests(TestCase):
    _hhie_s = test_report.HealthReportTests._hhie_s
    setUpTestData = test_report.HealthReportTests.__dict__["setUpTestData"]

    # 12
    def test_answers_and_scores_stay_as_they_were(self):
        user = consented_user(username="records_a", birth_year=1955)
        self.client.force_login(user)
        self._hhie_s(user, [4] * 10, wearing=False, days_ago=3)

        def record():
            submission = Submission.objects.get(user=user)
            answers = list(submission.answers.order_by("pk").values_list("question_id", "score"))
            return submission.questionnaire_id, answers, submission._calculate_scores()

        before = record()
        self.assertTrue(before[1])
        # Under 65 now: the other HHI's age, and still the same record.
        self.client.post(BIRTH_YEAR, {"roc_birth_year": "80"})
        self.assertEqual(User.objects.get(pk=user.pk).birth_year, 1991)
        self.assertEqual(record(), before)
