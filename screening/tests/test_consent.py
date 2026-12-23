import json
import re
import uuid
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

from django.contrib.auth.views import redirect_to_login
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from screening import models
from screening.models import Audiogram, Consent, Questionnaire, Submission, User
from screening.tests import test_layout
from screening.tests.helpers import consented_user, fake_definition, register, step_bar

PASSWORD = "Xk9#mPq2vLw"
TEMPLATES = Path(__file__).resolve().parents[1] / "templates" / "screening"
# Readability batch 3 (the owner's C2 A, 2026-11-16): the highlights in three groups,
# each word as it was; only their order moved to fit the groups. Not a new consent version
# (ADR 0061): what people are told did not change. Spec #733 (version 9) added the 整體統計 to
# the first line.
HIGHLIGHT_GROUPS = (
    (
        "用來做什麼",
        (
            "只用來算分數、給建議、保存您的紀錄，以及做認不出是誰的整體統計；不拿去賣或做廣告。",
            "結果只是參考，不是醫療診斷。",
        ),
    ),
    (
        "登入和寄信時",
        (
            "忘記密碼時，才會寄重設密碼信到您的信箱；寄信服務 Resend 在美國，信保存 30 天。",  # 6
            "用 LINE 登入時，只拿 LINE 給您的代號，不拿名稱、大頭貼、email 和好友名單。",  # 8
            "用 Google 登入時，只拿 Google 給您的代號和 email，不拿名稱、大頭貼。",  # 7 (#505)
        ),
    ),
    (
        "存在哪裡、您的權利",
        (
            "資料存在網站主機和資料庫；網站出錯時送去錯誤監控的內容，不包含您的名稱、作答或分數。",
            "您可以隨時要求查詢、更正或刪除您的資料。",
        ),
    ),
)
HIGHLIGHTS = tuple(line for _title, lines in HIGHLIGHT_GROUPS for line in lines)


def highlight(start):
    """The one highlight that starts with these words."""
    (line,) = (line for line in HIGHLIGHTS if line.startswith(start))
    return line


def _consent_url(next_url):
    # Same "?next=" format Django uses for the login redirect.
    return redirect_to_login(next_url, reverse("consent")).url


class PrivacyPageTests(TestCase):
    """Spec phase7_consent_privacy.md, acceptance 1 and 2."""

    SECTIONS = (
        "誰在蒐集",
        "為什麼蒐集",
        "蒐集哪些資料",
        "存放在哪裡、保存多久",
        "會交給誰",
        "您可以要求什麼",
        "不提供資料會怎樣",
        "不是醫療診斷",
    )

    def test_anyone_can_read_it_with_version_and_date(self):
        response = self.client.get(reverse("privacy"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f"第 {models.CONSENT_VERSION} 版")
        self.assertContains(response, models.PRIVACY_UPDATED_ON.strftime("%Y/%m/%d"))
        for section in self.SECTIONS:
            with self.subTest(section=section):
                self.assertContains(response, section)

    def test_lists_only_services_the_site_still_uses(self):
        # #181, ADR 0014: cdnjs went with Bootstrap and the font comes from our own host, so
        # neither is listed; one fewer service was a minor fix that kept version 1 (#286 then
        # raised it to 2 for the 助聽器與補助資料). #452: Render and Neon went with the move to
        # Vultr. Google Fonts went with the font; Google itself is named for signing in (#505).
        response = self.client.get(reverse("privacy"))
        self.assertNotContains(response, "cdnjs")
        self.assertNotContains(response, "Google Fonts")
        self.assertNotContains(response, "googleapis")
        for service in ("Vultr", "Sentry"):
            with self.subTest(service=service):
                self.assertContains(response, service)

    def test_no_placeholder_left(self):
        # Acceptance 16: operator, contact and regions are filled in before release.
        response = self.client.get(reverse("privacy"))
        self.assertNotContains(response, "待補")
        self.assertContains(response, "聽伴開發者")
        # In the notice itself (who, requests, the contact card at the bottom since #197); the
        # site footer adds one more on every page.
        notice = response.content.decode().split('<footer class="site-footer"')[0]
        self.assertEqual(notice.count('href="mailto:hearwellweb@gmail.com"'), 3)
        self.assertContains(response, "日本東京")

    def test_it_names_what_error_monitoring_sends(self):
        response = self.client.get(reverse("privacy"))
        self.assertContains(response, "Sentry")
        self.assertContains(response, "歐盟")

    def test_every_page_links_to_it_in_the_footer(self):
        user = consented_user(username="footer_reader")
        pages = ("index", "login", "register", "privacy")
        for name in pages:
            with self.subTest(page=name, logged_in=False):
                self._assert_footer_link(self.client.get(reverse(name)))
        self.client.force_login(user)
        for name in ("index", "my_hearing", "audiogram_list"):
            with self.subTest(page=name, logged_in=True):
                self._assert_footer_link(self.client.get(reverse(name)))

    def test_register_page_no_longer_links_near_the_button(self):
        # Its line on agreeing after registering went in the owner's 2026-11-27 walkthrough; the
        # footer still links it (test_footer_links_privacy_everywhere), and the consent page next.
        response = self.client.get(reverse("register"))
        form_part = response.content.decode().split("<footer")[0]
        self.assertNotIn("註冊後，會請您閱讀並同意", form_part)

    def _assert_footer_link(self, response):
        footer = response.content.decode().split("<footer", 1)[1]
        self.assertIn(f'href="{reverse("privacy")}"', footer)


class PrivacyHighlightsTests(TestCase):
    """#197 (spec #183 stories 75-79): highlights on top, contact card at the bottom."""

    def _list_items(self, html):
        return [test_layout._text(item) for item in re.findall(r"<li>(.*?)</li>", html, re.S)]

    def _privacy_main(self):
        content = self.client.get(reverse("privacy")).content.decode()
        return content[content.index("<main") : content.index("</main>")]

    def test_highlights_on_top_match_the_consent_page(self):
        main = self._privacy_main()
        top = main[main.index("先看重點") : main.index("誰在蒐集")]
        self.assertEqual(self._list_items(top), list(HIGHLIGHTS))
        self.client.force_login(User.objects.create_user(username="highlights_reader"))
        consent = self.client.get(reverse("consent")).content.decode()
        summary = consent[consent.index("重點") : consent.index("閱讀完整的隱私權說明")]
        self.assertEqual(self._list_items(summary), list(HIGHLIGHTS))

    def test_highlights_come_in_three_titled_groups_on_both_pages(self):
        # Readability batch 3 (C2 A): a title over each group, under the section's own title.
        main = self._privacy_main()
        pages = {"privacy": main[main.index("先看重點") : main.index("誰在蒐集")]}
        self.client.force_login(User.objects.create_user(username="grouped_highlights"))
        consent = self.client.get(reverse("consent")).content.decode()
        start, end = consent.index('id="highlights-title"'), consent.index("閱讀完整的隱私權說明")
        pages["consent"] = consent[start:end]
        for page, html in pages.items():
            with self.subTest(page=page):
                groups = re.findall(r"<h3[^>]*>(.*?)</h3>\s*<ul[^>]*>(.*?)</ul>", html, re.S)
                self.assertEqual(
                    [(title, tuple(self._list_items(items))) for title, items in groups],
                    list(HIGHLIGHT_GROUPS),
                )
                # All in sight: none of them behind a dropdown in the highlights' section.
                self.assertNotIn("<details", html[: html.index("</section>")])

    def test_grouping_the_highlights_is_not_a_new_version(self):
        # ADR 0061: only the order and the titles changed, so who agreed to version 8 is not
        # asked again. A later version for new words updates this number: spec #733's 整體統計.
        self.assertEqual(models.CONSENT_VERSION, 9)

    def test_highlights_are_written_in_one_place(self):
        files = [
            path.name
            for path in TEMPLATES.rglob("*.html")
            if highlight("用 LINE 登入時") in path.read_text(encoding="utf-8")
        ]
        self.assertEqual(files, ["consent_highlights.html"])

    def test_the_sharing_section_has_the_share_page_wording(self):
        main = self._privacy_main()
        # #471 (mockup #470 privacy B): each section folds into a row (test_account_redesign).
        sharing = main[main.index("您主動分享時") : main.index("您可以要求什麼")]
        self.assertIn("在「分享報告給家人」頁產生分享連結後", test_layout._text(sharing))
        self.assertNotIn("「聽力報告」頁", sharing)

    def test_contact_card_comes_last(self):
        main = self._privacy_main()
        last = main[main.index("有問題或要刪除資料？") :]
        self.assertGreater(main.index("有問題或要刪除資料？"), main.index("說明改版"))
        self.assertIn('href="mailto:hearwellweb@gmail.com"', last)
        self.assertIn("到「帳號設定」自己下載、刪除", test_layout._text(last))

    def test_aid_and_subsidy_is_listed_with_the_health_data(self):
        # #292 (spec #291 acceptance 25): every answer on the route and the chapters read,
        # written in once for the whole feature (spec #291's draft).
        main = self._privacy_main()
        collected = main[main.index("蒐集哪些資料") : main.index("存放在哪裡、保存多久")]
        # #361: the answers on the route are a list of their own (PrivacyPageT361Tests).
        self.assertIn(
            "健康資料：每一次篩檢問卷的作答和分數、作答時有沒有戴助聽器、"
            "您自己輸入或從 iPhone 匯入的聽力圖（匯入用的 PDF 讀完就丟，不保存）、"
            "您在選配路線上的回答 有沒有聽覺機能的身心障礙證明 九號表與核定公文的進度 "
            "核定單耳或雙耳與補助等級 助聽器開始配戴的日期與戴哪一耳 有沒有用身障補助買 "
            "二十五號表完成了沒 以及您看過哪些選配指引頁面、是否查過醫療院所、是否算過補助。",
            test_layout._text(collected),
        )

    def test_the_date_includes_the_spec_354_wording(self):
        # #354 (owner, 2026-10-25) was a minor fix: the date moved and nobody agreed again.
        # #400 moved it again the same way (test_qa_log).
        self.assertGreaterEqual(models.PRIVACY_UPDATED_ON, date(2026, 10, 25))

    def test_the_date_includes_the_spec_741_wording(self):
        # Spec #741 (the owner at acceptance, 2026-11-21): the guide pages and the hospital search
        # read, the to-do ticks gone; a minor fix, so the date moved to the day it goes live and
        # the version stayed 9.
        self.assertGreaterEqual(models.PRIVACY_UPDATED_ON, date(2026, 11, 22))
        self.assertEqual(models.CONSENT_VERSION, 9)

    def test_the_new_name_raises_the_version_so_everyone_agrees_again(self):
        # ADR 0039: who is collecting now reads 聽伴, so version 3 (#452 raised it to 4).
        self.assertGreaterEqual(models.CONSENT_VERSION, 3)
        user = User.objects.create_user(username="agreed_to_version_2")
        Consent.objects.create(user=user, version=2)
        self.client.force_login(user)
        url = reverse("my_hearing")
        self.assertRedirects(self.client.get(url), _consent_url(url))

    def test_aid_and_subsidy_raises_the_version_so_everyone_agrees_again(self):
        # #286 (spec #284 acceptance 23): what is collected changed, so version 2.
        self.assertGreaterEqual(models.CONSENT_VERSION, 2)
        user = User.objects.create_user(username="agreed_to_version_1")
        Consent.objects.create(user=user, version=1)
        self.client.force_login(user)
        url = reverse("my_hearing")
        self.assertRedirects(self.client.get(url), _consent_url(url))
        self.client.post(reverse("consent"), {"agree": "", "next": url})
        self.assertEqual(self.client.get(url).status_code, 200)


class NewUserTests(TestCase):
    """Acceptance 3."""

    def _register(self, next_url=None):
        data = {
            "username": "newcomer",
            "email": "newcomer@example.com",
            "password1": PASSWORD,
            "password2": PASSWORD,
        }
        if next_url:
            data["next"] = next_url
        return self.client.post(reverse("register"), data)

    def test_register_leads_to_consent_without_a_record(self):
        response = self._register()
        self.assertRedirects(response, reverse("consent"))
        self.assertFalse(Consent.objects.exists())

    def test_register_keeps_where_they_were_going(self):
        target = reverse("questionnaire_list")
        self.assertRedirects(self._register(target), _consent_url(target))


class ConsentPageTests(TestCase):
    """Acceptance 4, 5, 6."""

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username="undecided", password=PASSWORD)

    def setUp(self):
        self.client.force_login(self.user)

    def test_page_shows_summary_full_text_link_and_two_buttons(self):
        response = self.client.get(reverse("consent"))
        self.assertContains(response, "重點")
        self.assertContains(response, f'href="{reverse("privacy")}"')
        self.assertContains(response, ">我同意，開始篩檢</button>")
        self.assertContains(response, ">不同意</button>")

    def test_step_two_of_two_with_progress_bar(self):
        # Issue #151.
        response = self.client.get(reverse("consent"))
        self.assertContains(response, "第 2 步／共 2 步：同意隱私權")
        self.assertEqual(step_bar(response), (2, 2))

    # #360 (spec #354): the title and step as on the register page, the rest below them as flat
    # blocks with no card (ADR 0022). #471 (mockup #470 D1 B): a plain title, no banner.
    def test_title_and_step_on_top_and_the_rest_below(self):
        main = self.client.get(reverse("consent")).content.decode()
        main = main.split('id="main-content"', 1)[1].split("</main>", 1)[0]
        # The bird and the step bar, then the rest.
        cut = main.index("<p>聽伴會保存您的篩檢作答")
        top, below = main[:cut], main[cut:]
        # The owner's 2026-11-27 walkthrough: the lead became the title.
        self.assertIn('<h1 class="bird-title">使用之前，請先看看這些說明</h1>', top)
        self.assertNotIn("bird-lead", top)
        self.assertIn("第 2 步／共 2 步：同意隱私權", top)
        self.assertNotIn("auth-hero", main)
        self.assertIn("聽伴會保存您的篩檢作答", below)
        self.assertIn(">我同意，開始篩檢</button>", below)
        self.assertNotIn("card", below)

    def test_anonymous_is_sent_to_login(self):
        self.client.logout()
        self.assertRedirects(
            self.client.get(reverse("consent")), redirect_to_login(reverse("consent")).url
        )

    def test_agree_records_time_and_version_then_goes_back(self):
        target = reverse("my_hearing")
        before = timezone.now()
        response = self.client.post(reverse("consent"), {"agree": "", "next": target})
        self.assertRedirects(response, target)
        consent = Consent.objects.get(user=self.user)
        self.assertEqual(consent.version, models.CONSENT_VERSION)
        self.assertGreaterEqual(consent.agreed_at, before)

    def test_agree_without_next_goes_home(self):
        response = self.client.post(reverse("consent"), {"agree": ""})
        self.assertRedirects(response, reverse("index"))

    def test_agree_with_external_next_goes_home(self):
        for bad in ("https://evil.example.com", "//evil.example.com"):
            with self.subTest(next=bad):
                Consent.objects.all().delete()
                response = self.client.post(reverse("consent"), {"agree": "", "next": bad})
                self.assertRedirects(response, reverse("index"))

    def test_next_is_kept_on_the_page(self):
        target = reverse("my_hearing")
        response = self.client.get(_consent_url(target))
        self.assertContains(
            response, f'<input type="hidden" name="next" value="{target}">', html=True
        )

    def test_decline_logs_out_and_explains_without_touching_the_account(self):
        questionnaire = Questionnaire.objects.create(questionnaire_name="測試問卷", code="test")
        Submission.objects.create(user=self.user, questionnaire=questionnaire)
        response = self.client.post(reverse("consent"), {"decline": ""}, follow=True)
        self.assertRedirects(response, reverse("index"))
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertContains(response, "沒有同意就不能使用篩檢功能，您的帳號仍在")
        self.assertTrue(User.objects.filter(pk=self.user.pk).exists())
        self.assertEqual(Submission.objects.filter(user=self.user).count(), 1)
        self.assertFalse(Consent.objects.exists())

    def test_get_does_not_record_consent(self):
        self.client.get(reverse("consent"))
        self.assertFalse(Consent.objects.exists())

    def test_already_consented_is_sent_on(self):
        Consent.objects.create(user=self.user, version=models.CONSENT_VERSION)
        self.assertRedirects(self.client.get(reverse("consent")), reverse("index"))
        target = reverse("my_hearing")
        self.assertRedirects(self.client.get(_consent_url(target)), target)


class GateTests(TestCase):
    """Acceptance 7, 8, 9, 11."""

    @classmethod
    def setUpTestData(cls):
        # Existed before this release: data but no consent record.
        cls.user = User.objects.create_user(username="old_timer", password=PASSWORD)
        cls.questionnaire = Questionnaire.objects.create(questionnaire_name="測試問卷", code="test")
        cls.submission = Submission.objects.create(user=cls.user, questionnaire=cls.questionnaire)
        cls.audiogram = Audiogram.objects.create(user=cls.user, tested_on=date(2026, 1, 1))

    def setUp(self):
        self.enterContext(register(fake_definition("test")))

    def _health_urls(self):
        return (
            reverse("questionnaire_list"),
            reverse("screening", args=[self.questionnaire.id]),
            reverse("my_hearing"),
            reverse("result", args=[self.submission.id]),
            reverse("audiogram_list"),
            reverse("audiogram_new"),
            reverse("audiogram_compare"),
            reverse("audiogram_detail", args=[self.audiogram.id]),
            reverse("audiogram_edit", args=[self.audiogram.id]),
            reverse("audiogram_delete", args=[self.audiogram.id]),
        )

    def test_existing_account_sees_consent_after_login_and_keeps_data(self):
        response = self.client.post(
            reverse("login"), {"username": "old_timer", "password": PASSWORD}, follow=True
        )
        self.assertEqual(response.request["PATH_INFO"], reverse("consent"))
        self.assertEqual(Submission.objects.filter(user=self.user).count(), 1)
        self.assertEqual(Audiogram.objects.filter(user=self.user).count(), 1)

    def test_health_pages_lead_to_consent_and_back(self):
        self.client.force_login(self.user)
        for url in self._health_urls():
            with self.subTest(url=url):
                self.assertRedirects(
                    self.client.get(url), _consent_url(url), fetch_redirect_response=False
                )

    def test_post_to_health_pages_is_blocked_too(self):
        self.client.force_login(self.user)
        url = reverse("audiogram_delete", args=[self.audiogram.id])
        self.client.post(url)
        self.assertTrue(Audiogram.objects.filter(pk=self.audiogram.pk).exists())

    def test_back_to_the_page_after_agreeing(self):
        self.client.force_login(self.user)
        target = reverse("my_hearing")
        response = self.client.post(reverse("consent"), {"agree": "", "next": target})
        self.assertRedirects(response, target)

    def test_a_form_sent_before_agreeing_comes_back_to_its_page(self):
        # tingpal.tw, 2026-11-13: a tick on the home page before agreeing to version 8 came back
        # after agreeing as GET /journey_todo_tick, which takes only POST: 405. A form's address
        # is no page to come back to; the page it was on (its next) is, else the home page.
        self.client.force_login(self.user)
        sent = (
            (reverse("route_answer"), {"next": reverse("guide")}, reverse("guide")),
            (reverse("notice_received"), {"next": reverse("guide")}, reverse("guide")),
            (reverse("report_share_create"), {}, reverse("index")),
            (reverse("report_share_cancel", args=[1]), {}, reverse("index")),
            (reverse("route_answer"), {"next": "https://evil.example.com"}, reverse("index")),
        )
        for url, data, back in sent:
            with self.subTest(url=url, data=data):
                self.assertRedirects(
                    self.client.post(url, data), _consent_url(back), fetch_redirect_response=False
                )

    def test_agreeing_after_a_form_sent_lands_on_its_page(self):
        self.client.force_login(self.user)
        consent_page = self.client.post(reverse("route_answer"), {"next": "/"}, follow=True)
        agreed = self.client.post(
            reverse("consent"), {"agree": "", "next": consent_page.context["next"]}, follow=True
        )
        self.assertEqual(agreed.status_code, 200)
        self.assertEqual(agreed.request["PATH_INFO"], reverse("index"))

    def test_open_pages_stay_open(self):
        self.client.force_login(self.user)
        for name in ("index", "privacy", "add_to_home", "consent"):
            with self.subTest(page=name):
                self.assertEqual(self.client.get(reverse(name)).status_code, 200)
        self.assertRedirects(self.client.post(reverse("logout")), reverse("index"))

    def test_someone_elses_consent_does_not_count(self):
        consented_user(username="agreed")
        self.client.force_login(self.user)
        url = reverse("my_hearing")
        self.assertRedirects(self.client.get(url), _consent_url(url))


class ApiGateTests(TestCase):
    """Acceptance 10, 11."""

    @classmethod
    def setUpTestData(cls):
        cls.user = User.objects.create_user(username="api_undecided")
        consented_user(username="api_agreed")

    def _urls(self):
        return (reverse("api:submissions"), reverse("api:questionnaires"))

    def test_blocked_with_403_until_agreed(self):
        self.client.force_login(self.user)
        for url in self._urls():
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 403)
        Consent.objects.create(user=self.user, version=models.CONSENT_VERSION)
        for url in self._urls():
            with self.subTest(url=url, agreed=True):
                self.assertEqual(self.client.get(url).status_code, 200)

    def test_writes_are_blocked_too(self):
        self.client.force_login(self.user)
        response = self.client.post(reverse("api:audiograms"), {}, content_type="application/json")
        self.assertEqual(response.status_code, 403)
        self.assertFalse(Audiogram.objects.exists())

    def test_writes_work_once_agreed(self):
        self.client.force_login(self.user)
        self.user.give_consent()
        body = {
            "tested_on": "2026-10-01",
            "source": "exam",
            "points": [
                {"ear": "right", "conduction": "air", "frequency": f, "db": 40}
                for f in (500, 1000, 2000, 4000)
            ],
        }
        response = self.client.post(
            reverse("api:audiograms"),
            json.dumps(body),
            content_type="application/json",
            headers={"Idempotency-Key": str(uuid.uuid4())},
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(Audiogram.objects.get().user, self.user)

    def test_anonymous_unchanged(self):
        for url in self._urls():
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 403)


class RevisionTests(TestCase):
    """Acceptance 12, 13."""

    @classmethod
    def setUpTestData(cls):
        cls.user = consented_user(username="reader")

    def setUp(self):
        self.client.force_login(self.user)
        self.url = reverse("my_hearing")

    def test_major_revision_asks_again_and_keeps_the_old_record(self):
        bumped = models.CONSENT_VERSION + 1
        # User reads its own module's copy; the views read the package's (#380).
        with (
            mock.patch("screening.models.accounts.CONSENT_VERSION", bumped),
            mock.patch.object(models, "CONSENT_VERSION", bumped),
        ):
            self.assertRedirects(self.client.get(self.url), _consent_url(self.url))
            self.client.post(reverse("consent"), {"agree": "", "next": self.url})
            self.assertEqual(self.client.get(self.url).status_code, 200)
        versions = list(
            Consent.objects.filter(user=self.user).order_by("id").values_list("version", flat=True)
        )
        self.assertEqual(versions, [models.CONSENT_VERSION, models.CONSENT_VERSION + 1])

    def test_minor_revision_does_not_ask_again(self):
        later = models.PRIVACY_UPDATED_ON + timedelta(days=30)
        with mock.patch.object(models, "PRIVACY_UPDATED_ON", later):
            self.assertEqual(self.client.get(self.url).status_code, 200)
            self.assertContains(self.client.get(reverse("privacy")), later.strftime("%Y/%m/%d"))


class PrivacyPageT361Tests(TestCase):
    """#361 (spec #354): links that say where they go, the health data's answers as a list of
    their own, and the last heading like the others. Its folded list of the sections on top went
    in #471, where the sections themselves fold into rows (test_account_redesign)."""

    def setUp(self):
        content = self.client.get(reverse("privacy")).content.decode()
        self.main = content[content.index("<main") : content.index("</main>")]

    def _headings(self):
        return re.findall(r'<h2 id="([^"]+)" class="([^"]+)">(.*?)</h2>', self.main)

    def test_links_say_where_they_go(self):
        download = re.search(
            rf'<a [^>]*href="{reverse("download_my_data")}"[^>]*>(.*?)</a>', self.main
        )
        delete = re.search(rf'<a [^>]*href="{reverse("delete_account")}"[^>]*>(.*?)</a>', self.main)
        self.assertEqual(download.group(1), "下載我的資料")
        self.assertEqual(delete.group(1), "刪除帳號")
        for vague in ("這裡下載", "這裡刪除"):
            self.assertNotIn(vague, self.main)

    def test_route_answers_are_a_second_level_list_in_the_same_words(self):
        item = re.search(
            r"<li>(健康資料：.*?)</li>\s*<li>您有沒有打開 email 聽覺困擾重測提醒", self.main, re.S
        ).group(1)
        inner = re.search(r"<ul>(.*?)</ul>", item, re.S).group(1)
        self.assertEqual(
            re.findall(r"<li>(.*?)</li>", inner),
            [
                "有沒有聽覺機能的身心障礙證明",
                "九號表與核定公文的進度",
                "核定單耳或雙耳與補助等級",
                "助聽器開始配戴的日期與戴哪一耳",
                "有沒有用身障補助買",
                "二十五號表完成了沒",
            ],
        )
        outer = re.sub(r"\s+", "", re.sub(r"<ul>.*?</ul>", "", item, flags=re.S))
        self.assertEqual(
            outer,
            "健康資料：每一次篩檢問卷的作答和分數、作答時有沒有戴助聽器、"
            # Whitespace is stripped above, the spaces around iPhone and PDF too.
            "您自己輸入或從iPhone匯入的聽力圖（匯入用的PDF讀完就丟，不保存）、"
            "您在選配路線上的回答以及您看過哪些選配指引頁面、是否查過醫療院所、是否算過補助。",
        )

    def test_every_section_heading_is_the_same_level(self):
        # #471 (mockup #470 privacy B): the open sections' titles and the folded rows' titles,
        # each kind alike; all are level 2.
        classes = {anchor: kind for anchor, kind, _ in self._headings()}
        # #400 the question log, #526 忘記密碼時, #505 Google, #506 LINE, #641 意見回饋, #664 email
        # 重測提醒, #733 整體統計.
        self.assertEqual(len(classes), 19)
        open_ones = {classes.pop("highlights-title"), classes.pop("contact-title")}
        self.assertEqual(open_ones, {"h4"})
        self.assertEqual(set(classes.values()), {"fold-row-title"})


# Spec #633 (#641): 意見回饋 is kept 90 days too; spec #794 (#796): deleted records too.
BACKUP_DAYS = (
    "刪除的資料（包括刪除的紀錄、刪除的帳號、超過 90 天的提問紀錄和意見回饋），"
    "在備份中最多再保留 10 天，之後自動清除。"
)


class VpsPrivacyTests(TestCase):
    """#452 (spec #450 acceptance 7-11, ADR 0042): the notice describes the VPS in Tokyo, the
    backup on the operator's computer and the 10 days, and asks everyone to agree to version 4."""

    def setUp(self):
        content = self.client.get(reverse("privacy")).content.decode()
        self.main = content[content.index("<main") : content.index("</main>")]

    def _section(self, start, end):
        html = self.main[self.main.index(f'id="{start}"') : self.main.index(f'id="{end}"')]
        return test_layout._text(html)

    def test_where_it_is_kept_names_the_vps_the_backup_and_how_long(self):
        storage = self._section("storage-title", "recipients-title")
        for words in (
            "網站主機和資料庫：Vultr，位於日本東京的機房。",
            "所以您的資料會傳到日本存放。",
            "另一份加密的備份存在營運者在台灣的電腦。",
            "網站主機會留下連線紀錄（包含 IP 位址），用來維持網站運作，保存 14 天後自動刪除。",
            BACKUP_DAYS,
        ):
            with self.subTest(words=words):
                self.assertIn(words, storage)

    def test_the_backup_days_come_after_the_90_days_they_refer_to(self):
        # Self-review of #450: read before the 90 days, 「超過 90 天的提問紀錄」 means nothing yet.
        storage = self._section("storage-title", "recipients-title")
        for kept in ("提問紀錄保存 90 天後自動刪除", "意見回饋保存 90 天後自動刪除"):
            with self.subTest(kept=kept):
                self.assertGreater(storage.index(BACKUP_DAYS), storage.index(kept))

    def test_the_old_hosts_and_6_hours_are_gone(self):
        response = self.client.get(reverse("privacy"))
        for words in ("Render", "Neon", "美國俄亥俄州", "6 小時"):
            with self.subTest(words=words):
                self.assertNotContains(response, words)

    def test_who_receives_it_lists_vultr_and_sentry_as_before(self):
        recipients = self._section("recipients-title", "sharing-title")
        self.assertIn("Vultr（網站主機與資料庫）：存放上面所有資料。", recipients)
        # Word for word as in version 3, the <strong> included.
        self.assertIn(
            "<li>Sentry（錯誤監控，資料存放在歐盟）：網站出錯時，只送出錯誤的種類、在程式的哪個位置、"
            "網址路徑（不含「?」後面的部分）、時間，以及伺服器的技術資訊（例如程式版本）。"
            "<strong>不會</strong>送出您的名稱、電子郵件、出生年、IP 位址、密碼、"
            "作答內容或分數。</li>",
            self.main,
        )
        services = re.findall(r"<li>(\w+)（", self.main[self.main.index('id="recipients-title"') :])
        self.assertEqual(services[:2], ["Vultr", "Sentry"])

    def test_it_shows_version_4_and_the_new_date(self):
        # Spec #478 raised it to 5 since, with its own date.
        self.assertGreaterEqual(models.CONSENT_VERSION, 4)
        self.assertGreaterEqual(models.PRIVACY_UPDATED_ON, date(2026, 11, 12))
        version, updated_on = models.CONSENT_VERSION, f"{models.PRIVACY_UPDATED_ON:%Y/%m/%d}"
        self.assertIn(f"第 {version} 版，{updated_on} 更新", self.main)

    def test_who_agreed_to_version_3_agrees_again_to_version_4(self):
        user = User.objects.create_user(username="agreed_to_version_3")
        Consent.objects.create(user=user, version=3)
        self.client.force_login(user)
        url = reverse("my_hearing")
        self.assertRedirects(self.client.get(url), _consent_url(url))
        response = self.client.post(reverse("consent"), {"agree": "", "next": url})
        self.assertRedirects(response, url)
        versions = (
            Consent.objects.filter(user=user).order_by("id").values_list("version", flat=True)
        )
        # The current version, 5 since spec #478 and 6 since #526.
        self.assertEqual(list(versions), [3, models.CONSENT_VERSION])


# The highlight naming the 重設密碼信 (#526), on the privacy notice's top and the consent page.
RESET_HIGHLIGHT = highlight("忘記密碼時")
# Its line under 會交給誰, word for word as the owner approved it on 2026-11-13, with 不會 in
# <strong> as Sentry's; #664 (spec #656) added the email 重測提醒.
RESEND_RECIPIENT = (
    "<li>Resend（寄信服務，資料存放在美國）：只在您申請重設密碼、或打開 email 提醒時，"
    "經手收件信箱和信的內容（使用者名稱、重設連結或提醒信的連結），保存 30 天後自動刪除。"
    "<strong>不會</strong>拿到您的出生年、作答或分數。</li>"
)


class PasswordResetPrivacyTests(TestCase):
    """#526 (spec #355): the notice says the email is used for the 重設密碼信 only, names Resend
    in the United States and its 30 days, and what the forgot-password page keeps for an hour;
    what is collected and who receives it changed, so everyone agrees again to version 6."""

    def setUp(self):
        content = self.client.get(reverse("privacy")).content.decode()
        self.main = content[content.index("<main") : content.index("</main>")]

    def _section(self, start, end):
        html = self.main[self.main.index(f'id="{start}"') : self.main.index(f'id="{end}"')]
        return test_layout._text(html)

    def test_why_it_is_collected_includes_the_reset_email(self):
        why = self._section("why-title", "collected-title")
        self.assertIn("您忘記密碼時，寄重設密碼信給您。", why)

    def test_a_section_of_its_own_says_when_it_writes_and_what_it_keeps(self):
        section = self._section("password-reset-title", "question-log-title")
        for words in (
            "忘記密碼時",
            # #664 (spec #656) replaced 「網站不寄其他信」 with the email 重測提醒
            # (test_reminder_privacy).
            "只有您自己申請時才寄。",
            "信裡有您的使用者名稱和設新密碼的連結",
            "Resend（資料存放在美國）",
            "保存 30 天後自動刪除",
            "刪除帳號時，已寄出的信也要到 30 天才會刪除。",
            "暫存您的 IP 位址和輸入的電子郵件",
            "換算過的代碼（不是原文），一小時後自動清除。",
        ):
            with self.subTest(words=words):
                self.assertIn(words, section)

    def test_where_it_is_kept_says_the_reset_email_goes_to_the_united_states(self):
        storage = self._section("storage-title", "recipients-title")
        # #664 (spec #656) added the 重測提醒信.
        self.assertIn(
            "重設密碼信和提醒信會傳到美國的寄信服務 Resend，保存 30 天後自動刪除。", storage
        )

    def test_who_receives_it_adds_resend_after_vultr_and_sentry(self):
        self.assertIn(RESEND_RECIPIENT, self.main)
        services = re.findall(r"<li>(\w+)（", self.main[self.main.index('id="recipients-title"') :])
        self.assertEqual(services[:3], ["Vultr", "Sentry", "Resend"])

    def test_the_highlights_name_the_reset_email(self):
        self.assertContains(self.client.get(reverse("privacy")), f"<li>{RESET_HIGHLIGHT}</li>")
        self.client.force_login(User.objects.create_user(username="reset_highlights"))
        self.assertContains(self.client.get(reverse("consent")), f"<li>{RESET_HIGHLIGHT}</li>")

    def test_version_6(self):
        # Spec #505 raised it to 7 for Google (test_google_sign_in).
        self.assertGreaterEqual(models.CONSENT_VERSION, 6)

    def test_who_agreed_to_version_5_agrees_again(self):
        user = User.objects.create_user(username="reset_agreed_to_version_5")
        Consent.objects.create(user=user, version=5)
        self.client.force_login(user)
        url = reverse("my_hearing")
        self.assertRedirects(self.client.get(url), _consent_url(url))
        response = self.client.post(reverse("consent"), {"agree": "", "next": url})
        self.assertRedirects(response, url)
        versions = Consent.objects.filter(user=user).order_by("id")
        self.assertEqual(
            list(versions.values_list("version", flat=True)), [5, models.CONSENT_VERSION]
        )
