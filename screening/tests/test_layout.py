import re
from datetime import date

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from screening.audiogram import DEGREE_LEVELS, degree_level
from screening.models import (
    Audiogram,
    Category,
    Question,
    Questionnaire,
    ReportShare,
    Submission,
)
from screening.scoring import classify
from screening.tests import test_report
from screening.tests.helpers import consented_user

LINK_CARD = re.compile(r'<a\b[^>]*class="[^"]*\blink-card\b[^"]*"[^>]*>.*?</a>', re.S)
BADGE = re.compile(r'<span class="level-badge level-badge-([a-z_]+)">([^<]*)</span>')
ARROW = '<span class="link-card-arrow" aria-hidden="true">\u203a</span>'  # the arrow sign


def _main(content):
    """The page without its footer."""
    return content.split('<footer class="site-footer"', 1)[0]


def _footer(content):
    parts = content.split('<footer class="site-footer"', 1)
    return parts[1] if len(parts) == 2 else ""


def _text(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).strip()


def _cards(content):
    return LINK_CARD.findall(_main(content))


class LayoutTests(TestCase):
    """Spec docs/specs/phase-09/phase9_ui_refresh_1_shared.md.

    Acceptance 3-10 (1, 2, 11 are e2e)."""

    _hhie_s = test_report.HealthReportTests._hhie_s
    _ioi_ha = test_report.HealthReportTests._ioi_ha
    _audiogram = test_report.HealthReportTests._audiogram

    @classmethod
    def setUpTestData(cls):
        cls.hhie_s = Questionnaire.objects.create(questionnaire_name="HHIE-S", code="hhie-s")
        cls.hhie_questions = Question.objects.bulk_create(
            Question(
                questionnaire=cls.hhie_s,
                question_text=f"假 HHIE 題{i}",
                question_number=i,
                category=Category.EMOTIONAL if i <= 5 else Category.SOCIAL,
            )
            for i in range(1, 11)
        )
        cls.ioi_ha = Questionnaire.objects.create(questionnaire_name="IOI-HA", code="ioi-ha")
        cls.ioi_questions = Question.objects.bulk_create(
            Question(questionnaire=cls.ioi_ha, question_text=f"假 IOI 題{i}", question_number=i)
            for i in range(1, 8)
        )

    def setUp(self):
        self.user = consented_user(username="layout_a", birth_year=1955)
        self.client.force_login(self.user)

    def _get(self, url):
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200, url)
        return response.content.decode()

    def _hearing_audiograms(self):
        # Right 65 dB HL 中重度, left 15 dB HL 正常; the older one has no points at all.
        full = self._audiogram(
            self.user, date(2026, 9, 28), right_air=(60, 65, 70, 65), left_air=(10, 15, 20, 15)
        )
        empty = Audiogram.objects.create(user=self.user, tested_on=date(2026, 1, 5))
        return full, empty

    # 3
    def test_footer_on_every_page(self):
        self._hhie_s(self.user, test_report.AIDED, wearing=True, days_ago=1)
        self.client.post(reverse("report_share_create"), {"confirm": "1"})
        share = ReportShare.objects.get()
        signed_in = [reverse("index"), reverse("my_hearing"), reverse("audiogram_list")]
        signed_out = [
            reverse("index"),
            reverse("login"),
            reverse("register"),
            reverse("password_reset"),
            reverse("privacy"),
            reverse("family_guide"),
            reverse("learn"),
            reverse("shared_cover", args=[share.token]),
            reverse("shared_report", args=[share.token]),
        ]
        pages = [(url, True) for url in signed_in] + [(url, False) for url in signed_out]
        pages.append((reverse("shared_cover", args=["x" * 43]), False))
        for url, logged_in in pages:
            if not logged_in:
                self.client.logout()
            with self.subTest(url=url, logged_in=logged_in):
                content = self.client.get(url).content.decode()
                footer = _footer(content)
                for name in ("family_guide", "privacy"):
                    self.assertIn(f'href="{reverse(name)}"', footer)
                # Footer redesign: "加到手機主畫面" left the footer; the home page card and the
                # account page keep it.
                self.assertNotIn(f'href="{reverse("add_to_home")}"', footer)
                self.assertIn("結果僅供參考，不能取代聽力檢查與醫師診斷。", footer)
                self.assertIn('href="mailto:hearwellweb@gmail.com"', footer)
                self.assertIn("hearwellweb@gmail.com", _text(footer))

    # 4
    def test_my_hearing_family_link_only_in_footer(self):
        self._hhie_s(self.user, test_report.AIDED, wearing=True, days_ago=1)
        content = self._get(reverse("my_hearing"))
        self.assertNotIn(f'href="{reverse("family_guide")}"', _main(content))
        self.assertIn(f'href="{reverse("family_guide")}"', _footer(content))

    # 5 (changed by the owner after review: the footer made these two links repeat)
    def test_home_links_moved_to_footer_disclaimer_stays(self):
        content = self._get(reverse("index"))
        # #427 (spec #426): the new user's 家人專區 card is the page body's only link there.
        self.assertEqual(_main(content).count(f'href="{reverse("family_guide")}"'), 1)
        self.assertIn(f'href="{reverse("family_guide")}"', _footer(content))
        # The trust line (brand refresh).
        self.assertIn("內容由台灣執業聽力師設計與審定。", re.sub(r"<[^>]+>", "", _main(content)))

    # 6
    def test_record_cards_have_level_badges(self):
        records = {
            "normal": self._hhie_s(self.user, [0] * 10, wearing=False, days_ago=3),
            "mild_to_moderate": self._hhie_s(
                self.user, test_report.AIDED, wearing=True, days_ago=2
            ),
            "severe": self._hhie_s(self.user, test_report.UNAIDED, wearing=False, days_ago=1),
        }
        cards = [c for c in _cards(self._get(reverse("my_hearing"))) if "action-card" not in c]
        self.assertEqual(len(cards), 3)
        for level, submission in records.items():
            with self.subTest(level=level):
                card = next(c for c in cards if reverse("result", args=[submission.pk]) in c)
                text = classify(submission.total_answer_score, "hhie-s")["text"]
                self.assertEqual(BADGE.findall(card), [(level, text)])

        ioi = self._ioi_ha(self.user, basis=records["severe"])
        cards = _cards(self._get(f"{reverse('my_hearing')}?questionnaire=ioi-ha"))
        card = next(c for c in cards if reverse("result", args=[ioi.pk]) in c)
        self.assertEqual(BADGE.findall(card), [])
        self.assertIn("常模組別", card)

    # 7
    def test_audiogram_degree_badges(self):
        full, empty = self._hearing_audiograms()
        cards = _cards(self._get(reverse("audiogram_list")))
        full_card = next(
            c for c in cards if f'href="{reverse("audiogram_detail", args=[full.pk])}"' in c
        )
        empty_card = next(
            c for c in cards if f'href="{reverse("audiogram_detail", args=[empty.pk])}"' in c
        )
        self.assertEqual(BADGE.findall(full_card), [("severe", "中重度"), ("normal", "正常")])
        self.assertEqual(BADGE.findall(empty_card), [("unknown", "資料不足")] * 2)

        # #201: both ears on top; #465 (the #464 mockup 3A): each a block in the same colours.
        blocks = re.compile(
            r'result-banner-(\w+) audiogram-ear-block"[^>]*>\s*<p[^>]*>[^<]*</p>\s*'
            r'<p class="audiogram-ear-block-degree">([^<]*)</p>'
        )
        detail = _main(self._get(reverse("audiogram_detail", args=[full.pk])))
        self.assertEqual(blocks.findall(detail), [("severe", "中重度"), ("normal", "正常")])
        detail = _main(self._get(reverse("audiogram_detail", args=[empty.pk])))
        self.assertEqual(blocks.findall(detail), [("unknown", "資料不足")] * 2)

    # 7: the clinical mapping itself (spec 4.4, the owner's decision Q4 A)
    def test_degree_to_level_mapping(self):
        expected = {
            "正常": "normal",
            "輕度": "mild_to_moderate",
            "中度": "mild_to_moderate",
            "中重度": "severe",
            "重度": "severe",
            "極重度": "severe",
        }
        self.assertEqual(DEGREE_LEVELS, expected)
        for name, level in expected.items():
            self.assertEqual(degree_level(name), level)
        self.assertEqual(degree_level(None), "unknown")

    # 8
    def test_clickable_cards_are_single_links(self):
        made = self._hhie_s(self.user, test_report.AIDED, wearing=True, days_ago=1)
        submission = Submission.objects.get(pk=made.pk)  # created_at was moved after creating
        full, _ = self._hearing_audiograms()
        cases = {
            reverse("questionnaire_list") + "?choose=self": (
                reverse("screening", args=[self.hhie_s.pk]),
                ["HHIE-S", "65 歲以上"],
            ),
            reverse("my_hearing"): (
                reverse("result", args=[submission.pk]),
                [
                    f"{timezone.localtime(submission.created_at):%Y/%m/%d}",
                    "總分：20",
                    "有戴",
                    "輕度到中度影響",
                ],
            ),
            reverse("audiogram_list"): (
                reverse("audiogram_detail", args=[full.pk]),
                ["2026/09/28", "右耳", "中重度", "左耳", "正常"],
            ),
        }
        for page, (href, texts) in cases.items():
            with self.subTest(page=page):
                content = self._get(page)
                card = next(c for c in _cards(content) if f'href="{href}"' in c)
                # One link: no link or button nested inside the card.
                self.assertEqual(card.count("<a"), 1)
                self.assertNotIn("<button", card)
                self.assertIn(ARROW, card)
                for text in texts:
                    self.assertIn(text, _text(card))
                self.assertNotIn("查看結果", _main(content))
                self.assertNotIn("stretched-link", content)

    # 9
    def test_my_hearing_has_one_solid_button_the_report(self):
        # #465 (the #464 mockup 1A): the report is the page's one solid button, at the bottom
        # of the page since the owner's 2026-11-28 walkthrough.
        self._hhie_s(self.user, test_report.AIDED, wearing=True, days_ago=1)
        main = _main(self._get(reverse("my_hearing")))
        self.assertEqual(main.count("btn-primary"), 1)
        button = (
            f'<a class="btn btn-primary btn-lg w-full mt-6 mb-4" href="{reverse("health_report")}">'
            "看／印聽力報告</a>"
        )
        self.assertIn(button, main)
        self.assertLess(main.index("傳給家人看"), main.index(button))

    # 10 (#193: sharing moved to its own page; the report keeps one link to it)
    def test_report_page_one_solid_button(self):
        self._hhie_s(self.user, test_report.AIDED, wearing=True, days_ago=1)
        main = _main(self._get(reverse("health_report")))
        solid = re.compile(r'class="btn btn-primary[^"]*"[^>]*>([^<]*)<')
        self.assertEqual(solid.findall(main), ["列印或存成 PDF"])
        # #471 (mockup #470 B): sharing is a list row after the report.
        share = reverse("share_report")
        link = rf'<a class="link-card action-card" href="{share}" id="report-share">'
        self.assertRegex(main, "(?s)" + link + r".*?分享報告給家人<")


class FooterOneRowTests(TestCase):
    """Readability batch 1 (docs/planning/redesign/mockup-readability-batch1.html, the owner's A):
    the footer's links with short names, the family zone's too; one row until spec #633 made them
    two (e2e FeedbackTest)."""

    def _links(self, content):
        return re.findall(r'<a href="([^"]+)"[^>]*>.*?</svg>([^<]*)</a>', _footer(content), re.S)

    # Spec #633 (#636, #640): 關於聽伴 and 意見回饋 join them, after the family zone (the #634
    # mockup's A).
    FEEDBACK = f"{reverse('feedback')}?page=index&amp;next=%2F"

    def test_a_visitor_sees_the_links_with_short_names(self):
        content = self.client.get(reverse("index")).content.decode()
        self.assertEqual(
            self._links(content),
            [
                (reverse("family_guide"), "家人專區"),
                (reverse("about"), "關於聽伴"),
                (self.FEEDBACK, "意見回饋"),
                (reverse("privacy"), "隱私權說明"),
            ],
        )

    def test_a_signed_in_user_also_sees_account_settings(self):
        self.client.force_login(consented_user(username="footer_row"))
        content = self.client.get(reverse("index")).content.decode()
        self.assertEqual(
            self._links(content),
            [
                (reverse("family_guide"), "家人專區"),
                (reverse("about"), "關於聽伴"),
                (self.FEEDBACK, "意見回饋"),
                (reverse("privacy"), "隱私權說明"),
                (reverse("account_settings"), "帳號設定"),
            ],
        )


class FooterCopyAddressTests(TestCase):
    """#580 (spec #576 acceptance 19 and 24): 複製信箱 beside the footer's contact address, on
    every page; the page sends it hidden, and copy-link.js shows it where the browser can copy."""

    BUTTON = re.compile(
        r'<button type="button" class="btn btn-outline-primary copy-address" '
        r'data-copy="hearwellweb@gmail.com" hidden>(.*?)</button>',
        re.S,
    )
    MAIL = '<a href="mailto:hearwellweb@gmail.com">hearwellweb@gmail.com</a>'

    def assert_footer_copies(self, name):
        content = self.client.get(reverse(name)).content.decode()
        footer = _footer(content)
        # The address is still a mail link, and the button comes after it.
        self.assertIn(self.MAIL, footer)
        buttons = self.BUTTON.findall(footer)
        self.assertEqual([_text(button) for button in buttons], ["複製信箱"])
        self.assertLess(footer.index(self.MAIL), footer.index("data-copy="))
        # Where 已複製 is said to a screen reader, for every such button of the page.
        self.assertEqual(footer.count('aria-live="polite" data-copy-status'), 1)
        # The one script behind every copy button, once (the share and family pages had it).
        self.assertEqual(content.count("screening/copy-link.js"), 1)

    def test_a_visitor_has_it_on_every_page(self):
        for name in ("index", "privacy", "family_guide", "guide", "login"):
            with self.subTest(page=name):
                self.assert_footer_copies(name)

    def test_a_signed_in_user_has_it_on_every_page(self):
        user = consented_user(username="footer_copy")
        self.client.force_login(user)
        ReportShare.objects.create(user=user)
        for name in ("index", "family_guide", "account_settings", "share_report", "my_hearing"):
            with self.subTest(page=name):
                self.assert_footer_copies(name)
