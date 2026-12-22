import re
from datetime import date, timedelta

from django.core.management import call_command
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from screening.fitting_route import Progress, fitting_state
from screening.models import AidAndSubsidy, Questionnaire, RetestReminder, User
from screening.questionnaires import hhie_s
from screening.tests.helpers import consented_user, took_ioi_ha

URL = "/guide/progress"
DAY = date(2026, 5, 1)
WORN = {"step": "wearing", "fitted_on": "2026-05-01", "ear": "left"}


class ProgressTestCase(TestCase):
    """我的進度 (ADR 0093): the one page asking how far the user has got."""

    @classmethod
    def setUpTestData(cls):
        call_command("loaddata", "questions_fixture", verbosity=0)
        call_command("seed_questionnaires", verbosity=0)

    def setUp(self):
        self.user = consented_user(username="my_progress")
        self.client.force_login(self.user)

    def kept(self, *names, user=None):
        aid = AidAndSubsidy.for_user(user or self.user)
        return tuple(getattr(aid, name) for name in names)

    def progress(self):
        return fitting_state(self.user, timezone.localdate()).progress

    def chosen(self):
        """Each radio chosen on the page, as {name: value}."""
        page = self.client.get(URL).content.decode()
        found = re.findall(r'<input type="radio" name="(\w+)" value="([^"]+)"[^>]* checked', page)
        return dict(found)


class ProgressAnswerTests(ProgressTestCase):
    def test_each_step_keeps_what_it_takes_as_done_and_reads_back(self):
        for step, certificate, form_9, notice in (
            ("applying", "applying", None, None),
            ("certificate", "yes", False, None),
            ("form-9", "yes", True, False),
            ("no-certificate", "no_subsidy", False, None),
            ("below", "below", None, None),
        ):
            with self.subTest(step=step):
                response = self.client.post(URL, {"step": step})
                self.assertRedirects(response, "/guide", fetch_redirect_response=False)
                names = ("certificate", "form_9_done", "notice_received")
                self.assertEqual(self.kept(*names), (certificate, form_9, notice))
                self.assertEqual(self.progress(), step)
                self.assertEqual(self.chosen()["step"], step)
        self.assertEqual(AidAndSubsidy.objects.count(), 1)

    def test_the_notice_keeps_its_ears_and_level(self):
        self.client.post(URL, {"step": "notice", "approved_ears": "one", "level": "mid"})
        names = ("certificate", "form_9_done", "notice_received", "approved_ears", "level")
        self.assertEqual(self.kept(*names), ("yes", True, True, "one", "mid"))
        chosen = self.chosen()
        self.assertEqual((chosen["approved_ears"], chosen["level"]), ("one", "mid"))
        self.assertIn("notice", fitting_state(self.user, timezone.localdate()).done)

    def test_the_notice_without_its_ears_or_level_is_asked_again(self):
        response = self.client.post(URL, {"step": "notice"})
        self.assertContains(response, "請選擇單耳或雙耳")
        self.assertContains(response, "請選擇補助的等級")
        self.assertFalse(AidAndSubsidy.objects.exists())

    def test_wearing_with_the_subsidy_keeps_its_level_and_form_25(self):
        sent = WORN | {"subsidy": "disability", "level": "mid", "form_25_done": "True"}
        self.client.post(URL, sent)
        names = ("fitted_on", "ear", "subsidy", "level", "form_25_done", "certificate")
        self.assertEqual(self.kept(*names), (DAY, "left", "disability", "mid", True, "yes"))
        self.assertEqual(self.progress(), Progress.WEARING)
        self.assertEqual(self.chosen()["form_25_done"], "True")

    def test_wearing_paid_otherwise_keeps_no_level_or_form_25(self):
        sent = WORN | {"subsidy": "other", "level": "mid", "form_25_done": "True"}
        self.client.post(URL, sent)
        self.assertEqual(self.kept("subsidy", "level", "form_25_done"), ("other", "", None))

    def test_wearing_after_the_notice_keeps_the_notice(self):
        self.client.post(URL, {"step": "notice", "approved_ears": "both", "level": "mid"})
        self.assertEqual(self.chosen()["subsidy"], "disability")
        self.client.post(URL, WORN | {"ear": "both", "subsidy": "disability", "level": "mid"})
        self.assertEqual(self.kept("notice_received", "approved_ears"), (True, "both"))

    def test_wearing_needs_the_date_and_the_subsidy(self):
        response = self.client.post(URL, {"step": "wearing"})
        self.assertContains(response, "請選擇開始戴的日期")
        self.assertContains(response, "請選擇有沒有用身障補助")
        self.assertFalse(AidAndSubsidy.objects.exists())

    def test_a_date_after_today_is_refused_and_today_is_not(self):
        today = timezone.localdate()
        sent = WORN | {"subsidy": "other"}
        tomorrow = (today + timedelta(days=1)).isoformat()
        response = self.client.post(URL, sent | {"fitted_on": tomorrow})
        self.assertContains(response, "開始配戴日期不能是未來")
        self.assertFalse(AidAndSubsidy.objects.exists())
        self.client.post(URL, sent | {"fitted_on": today.isoformat()})
        self.assertEqual(self.kept("fitted_on"), (today,))

    def test_what_is_left_in_a_question_not_shown_is_not_read(self):
        sent = {"step": "applying", "fitted_on": "2099-01-01", "ear": "x", "subsidy": "x"}
        self.assertEqual(self.client.post(URL, sent).status_code, 302)
        self.assertEqual(self.kept("certificate", "fitted_on", "ear"), ("applying", None, ""))

    def test_no_step_or_one_not_offered_is_asked_again(self):
        self.assertContains(self.client.post(URL, {"level": "mid"}), "請選擇現在到哪一步")
        self.assertEqual(self.client.post(URL, {"step": "bought"}).status_code, 200)
        self.assertFalse(AidAndSubsidy.objects.exists())

    def test_a_wearer_applying_for_the_next_pair_goes_through_the_application(self):
        self.client.post(URL, WORN | {"subsidy": "disability", "level": "mid"})
        took_ioi_ha(self.user, DAY)
        self.client.post(URL, {"step": "certificate"})
        self.assertEqual(self.kept("fitted_on", "subsidy", "level"), (None, "", ""))
        state = fitting_state(self.user, timezone.localdate())
        self.assertTrue(state.wearing)  # by the questionnaire, yet from the route's first stop
        self.assertEqual((state.progress, state.stop), (Progress.CERTIFICATE, "audiogram"))

    def test_a_wearer_applying_again_without_an_audiogram_starts_the_home_page_at_step_1(self):
        # The cross review, 2026-12-23: step 5's card was 記錄聽力圖 with form 25's button.
        took_ioi_ha(self.user, DAY)
        self.client.post(URL, {"step": "certificate"})
        home = self.client.get("/").content.decode()
        hero = home[home.index("hero-card") :].split("</section>")[0]
        self.assertIn("第 1 步，共 7 步", hero)
        self.assertNotIn("看二十五號表要帶什麼", home)

    def test_a_questionnaire_s_wearer_can_say_not_started_or_short_of_the_standard(self):
        # The owner, 2026-12-22: what is chosen here shows, not 已經在戴 from the questionnaire.
        took_ioi_ha(self.user, DAY)
        self.assertEqual(self.progress(), Progress.WEARING)
        for step in ("no-certificate", "below"):
            with self.subTest(step=step):
                self.client.post(URL, {"step": step})
                self.assertEqual(self.progress(), step)
        # 沒有 to the certificate question alone says nothing about it.
        AidAndSubsidy.objects.update(certificate="no_subsidy", form_9_done=None)
        self.assertEqual(self.progress(), Progress.WEARING)


class OneStepTests(ProgressTestCase):
    """The owner, 2026-12-22: opened from a step, the page asks that step's questions alone."""

    STEP = re.compile(r'<fieldset[^>]* data-asks="step"( hidden)?')

    def test_the_fitting_date_is_asked_without_the_choice_of_steps(self):
        for step, title in (("wearing", "記下開始配戴的日期"), ("notice", "收到核定公文")):
            with self.subTest(step=step):
                page = self.client.get(URL, {"step": step, "next": "/"}).content.decode()
                self.assertIn(f"<title>{title}", page)
                self.assertEqual(self.STEP.findall(page), [" hidden"])
                self.assertRegex(page, rf'name="step" value="{step}"[^>]* checked')
        sent = WORN | {"subsidy": "other", "next": "/"}
        response = self.client.post(f"{URL}?step=wearing&next=/", sent)
        self.assertRedirects(response, "/", fetch_redirect_response=False)
        self.assertEqual(self.kept("fitted_on"), (DAY,))

    def test_an_error_keeps_the_page_to_that_step(self):
        response = self.client.post(f"{URL}?step=wearing", {"step": "wearing"})
        self.assertContains(response, "請選擇開始戴的日期")
        self.assertEqual(self.STEP.findall(response.content.decode()), [" hidden"])

    def test_any_other_step_shows_the_whole_page(self):
        for step in ("applying", "x", ""):
            page = self.client.get(URL, {"step": step}).content.decode()
            self.assertEqual(self.STEP.findall(page), [""])


class ProgressSyncTests(ProgressTestCase):
    """The owner, 2026-12-22: 首頁的進度也跟這個同步."""

    def setUp(self):
        super().setUp()
        questionnaire = Questionnaire.objects.get(code=hhie_s.CODE)
        self.user.submissions.create(questionnaire=questionnaire)

    def test_what_is_told_there_shows_on_my_guide_and_the_home_page(self):
        self.client.post(URL, {"step": "form-9"})
        self.assertContains(self.client.get("/guide"), "九號表做好了，在等核定公文")
        home = self.client.get("/").content.decode()
        ticked = re.findall(r'class="journey-check is-done" href="([^"]+)"', home)
        self.assertEqual(ticked, ["/guide/assessment", "/guide/form-9"])

    def test_the_home_card_s_answer_shows_there(self):
        AidAndSubsidy.objects.create(user=self.user, certificate="yes")
        data = {"stop": "form-9", "form_9_done": "True"}
        self.client.post(reverse("route_answer"), data)
        self.assertEqual(self.chosen()["step"], "form-9")


class ProgressPageTests(ProgressTestCase):
    def test_signed_out_goes_to_log_in_and_keeps_nothing(self):
        self.client.logout()
        for response in (self.client.get(URL), self.client.post(URL, {"step": "applying"})):
            self.assertTrue(response["Location"].startswith(reverse("login")))
        self.assertFalse(AidAndSubsidy.objects.exists())

    def test_without_consent_goes_to_the_consent_page_and_keeps_nothing(self):
        self.client.force_login(User.objects.create_user(username="progress_no_consent"))
        for response in (self.client.get(URL), self.client.post(URL, {"step": "applying"})):
            self.assertTrue(response["Location"].startswith(reverse("consent")))
        self.assertFalse(AidAndSubsidy.objects.exists())

    def test_only_the_signed_in_user_s_own_changes(self):
        other = consented_user(username="progress_other")
        AidAndSubsidy.objects.create(user=other, certificate="yes", form_9_done=True)
        self.assertNotIn("step", self.chosen())
        self.client.post(URL, {"step": "applying"})
        self.assertEqual(self.kept("certificate", "form_9_done", user=other), ("yes", True))

    def test_without_the_csrf_token_it_is_refused(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        self.assertEqual(client.post(URL, {"step": "applying"}).status_code, 403)
        self.assertFalse(AidAndSubsidy.objects.exists())

    def test_neither_the_page_nor_the_answer_is_cached(self):
        for response in (self.client.get(URL), self.client.post(URL, {"step": "applying"})):
            self.assertIn("no-store", response["Cache-Control"])

    def test_it_goes_back_to_where_it_was_opened_and_never_to_another_site(self):
        self.assertContains(
            self.client.get(URL, {"next": "/"}), '<input type="hidden" name="next" value="/">'
        )
        for next_url, back in (("/", "/"), ("https://example.com/", "/guide")):
            with self.subTest(next_url=next_url):
                response = self.client.post(URL, {"step": "applying", "next": next_url})
                self.assertRedirects(response, back, fetch_redirect_response=False)


class StepSevenReminderTests(ProgressTestCase):
    """The owner, 2026-12-22: the 照顧旅程's step 7 offers to turn the email 重測提醒 on."""

    BUTTON = ">到期時寄 email 提醒我</button>"

    def setUp(self):
        super().setUp()
        questionnaire = Questionnaire.objects.get(code=hhie_s.CODE)
        self.user.submissions.create(questionnaire=questionnaire)

    def email(self, confirmed):
        address = "a@example.com"
        User.objects.filter(pk=self.user.pk).update(
            email=address, confirmed_email=address if confirmed else ""
        )

    def home(self):
        return self.client.get("/").content.decode()

    def test_with_a_confirmed_email_one_press_turns_it_on(self):
        self.email(True)
        self.assertIn(self.BUTTON, self.home())
        response = self.client.post(reverse("retest_reminder"), {"enabled": "1", "next": "/"})
        self.assertRedirects(response, "/", fetch_redirect_response=False)
        self.assertTrue(RetestReminder.objects.get(user=self.user).enabled)
        home = self.home()
        self.assertNotIn(self.BUTTON, home)
        self.assertIn("已開啟，到期會寄到 a@example.com", home)

    def test_without_an_email_or_unconfirmed_it_leads_to_the_account_settings(self):
        self.assertIn(">到帳號設定補上 email</a>", self.home())
        self.email(False)
        home = self.home()
        self.assertRegex(home, r'<a [^>]*href="/account"[^>]*>到帳號設定重寄確認信</a>')
        self.assertNotIn(self.BUTTON, home)
