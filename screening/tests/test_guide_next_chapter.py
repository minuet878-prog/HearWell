import re
from datetime import date

from django.test import TestCase
from django.urls import reverse

from screening.models import AidAndSubsidy, User
from screening.tests import test_guide, test_guide_summary, test_layout
from screening.tests.helpers import consented_user, took_ioi_ha

TITLES = {
    "assessment": "身障鑑定與鑑定醫院",
    "form-9": "九號表：申請助聽器補助",
    "before-you-go": "去找助聽器公司之前",
    "types-and-prices": "助聽器的種類與價格",
    "after-fitting": "配戴助聽器之後",
    "form-25": "二十五號表：使用效益驗證",
}
# #860 (ADR 0095): what 下一章 leads to from each chapter, by the way through the reader's own
# 引導卡 (ADR 0093), as the spec's table writes it; None for no row. 身障證明 first:
CERTIFICATE_FIRST = {
    "assessment": "before-you-go",
    "form-9": "before-you-go",  # off the cards: on along the route to the first one on them
    "before-you-go": "types-and-prices",
    "types-and-prices": "after-fitting",
    "after-fitting": None,
    "form-25": None,
}
CERTIFICATE_LAST = CERTIFICATE_FIRST | {"assessment": None, "after-fitting": "assessment"}
# With the 補助站, 二十五號表 among them unless 不適用; signed out too, to read all six:
WITH_SUBSIDY = CERTIFICATE_FIRST | {"assessment": "form-9", "after-fitting": "form-25"}
WITHOUT_FORM_25 = WITH_SUBSIDY | {"after-fitting": None}
# 已經在戴: only 配戴助聽器之後 on the cards, and 二十五號表 for someone who has it to do.
WORN = {
    "assessment": "after-fitting",
    "form-9": "after-fitting",
    "before-you-go": "after-fitting",
    "types-and-prices": "after-fitting",
    "after-fitting": None,
    "form-25": None,
}
WORN_WITH_FORM_25 = WORN | {"after-fitting": "form-25"}
FITTED_ON = date(2026, 12, 1)
NEXT_ROW = re.compile(r'<a class="link-card" href="(/guide/[^"]*)">(.*?)</a>', re.S)


def next_rows(content):
    """Every 下一章 row of a chapter page: (address, the words a screen reader says)."""
    return [
        (href, text_without_hidden(row))
        for href, row in NEXT_ROW.findall(content)
        if "下一章" in row
    ]


def text_without_hidden(html):
    html = re.sub(r'<span[^>]*aria-hidden="true"[^>]*>.*?</span>', "", html, flags=re.S)
    return test_layout._text(html)


class NextChapterTests(TestCase):
    """#579 (spec #576): a chapter ends by naming the next one; #860 (ADR 0095): the next on the
    reader's own 引導卡, all six signed out."""

    def chapter(self, slug):
        return self.client.get(reverse("guide_chapter", args=[slug])).content.decode()

    def assert_next(self, expected):
        for slug, following in expected.items():
            with self.subTest(chapter=slug):
                content = self.chapter(slug)
                if following is None:
                    self.assertNotIn("下一章", content)
                    self.assertNotIn("link-card", content)
                else:
                    row = (f"/guide/{following}", f"下一章 {TITLES[following]}")
                    self.assertEqual(next_rows(content), [row])

    def sign_in(self, username, **answers):
        """Someone signed in with these answers in their 助聽器與補助資料, none without any."""
        user = consented_user(username=username)
        if answers:
            AidAndSubsidy.objects.create(user=user, **answers)
        self.client.force_login(user)
        return user

    make_audiogram = test_guide_summary.GuideSummaryTests.make

    def test_signed_out_every_chapter_leads_on_to_the_next_one(self):
        # Acceptance 1, as the owner changed it on 2026-12-23: all six, one after another.
        self.assert_next(WITH_SUBSIDY)

    def test_nothing_answered_the_certificate_chapter_comes_first(self):
        # Acceptance 2.
        self.sign_in("next_unanswered")
        self.assert_next(CERTIFICATE_FIRST)

    def test_before_any_progress_the_estimate_tells_where_the_certificate_chapter_comes(self):
        # Acceptance 3, 5: the exam's estimate against the threshold.
        reached, short = test_guide_summary.PTA_60, test_guide_summary.PTA_53_75
        unheard = {"no_response_at": ("left", 4000)}
        for name, right, left, more, expected in (
            ("reached", reached, reached, {}, CERTIFICATE_FIRST),
            ("uncertain", (40,) * 4, (80,) * 4, unheard, CERTIFICATE_FIRST),
            ("short", short, reached, {}, CERTIFICATE_LAST),
        ):
            with self.subTest(estimate=name):
                user = self.sign_in(f"next_{name}")
                self.make_audiogram(right, left, user=user, **more)
                self.assert_next(expected)

    def test_not_started_the_certificate_chapter_comes_first_whatever_the_estimate(self):
        # Acceptance 2: 還沒開始辦, with an estimate short of the threshold too.
        user = self.sign_in("next_not_started", certificate="no_subsidy", form_9_done=False)
        self.assert_next(CERTIFICATE_FIRST)
        self.make_audiogram(test_guide_summary.PTA_53_75, test_guide_summary.PTA_60, user=user)
        self.assert_next(CERTIFICATE_FIRST)

    def test_below_the_standard_the_certificate_chapter_comes_last(self):
        # Acceptance 4.
        self.sign_in("next_below", certificate="below")
        self.assert_next(CERTIFICATE_LAST)

    def test_applying_or_with_a_certificate_the_subsidy_chapters_are_among_them(self):
        # Acceptance 6: the four steps of the application.
        form_9 = {"certificate": "yes", "form_9_done": True}
        for name, answers in (
            ("applying", {"certificate": "applying"}),
            ("certificate", {"certificate": "yes", "form_9_done": False}),
            ("form_9", form_9 | {"notice_received": False}),
            ("notice", form_9 | {"notice_received": True}),
        ):
            with self.subTest(progress=name):
                self.sign_in(f"next_{name}", **answers)
                self.assert_next(WITH_SUBSIDY)

    def test_form_25_not_applicable_is_not_led_to(self):
        # Acceptance 7: approved at 簡易型.
        notice = {"certificate": "yes", "form_9_done": True, "notice_received": True}
        self.sign_in("next_basic", **notice, approved_ears="both", level="basic")
        self.assert_next(WITHOUT_FORM_25)

    def test_wearing_with_form_25_to_do_every_chapter_leads_to_after_fitting_then_it(self):
        # Acceptance 8.
        answers = {"certificate": "yes", "form_9_done": True, "notice_received": True}
        self.sign_in("next_worn_25", **answers, fitted_on=FITTED_ON, subsidy="disability")
        self.assert_next(WORN_WITH_FORM_25)

    def test_wearing_without_form_25_to_do_after_fitting_is_the_last(self):
        # Acceptance 9: the 補助站 folded, or bought with another subsidy.
        for name, answers in (
            ("folded", {"certificate": "no_subsidy"}),
            ("below", {"certificate": "below"}),
            ("other", {"certificate": "yes", "subsidy": "other"}),
        ):
            with self.subTest(who=name):
                self.sign_in(f"next_worn_{name}", **answers, fitted_on=FITTED_ON)
                self.assert_next(WORN)

    def test_wearing_by_the_latest_questionnaire_until_applying_for_the_next_pair(self):
        # Acceptance 10, and 12: the same chapter opened again after 我的進度 changes.
        user = self.sign_in("next_worn_questionnaire")
        took_ioi_ha(user, FITTED_ON)
        self.assert_next(WORN)
        self.client.post(reverse("guide_progress"), {"step": "applying"})
        self.assert_next(WITH_SUBSIDY)

    def test_without_agreeing_to_the_current_notice_the_order_is_still_the_reader_s_own(self):
        # Spec #860, Implementation Decisions: as the notes at the chapter's foot are.
        user = User.objects.create_user(username="next_not_consented")
        AidAndSubsidy.objects.create(user=user, certificate="below")
        self.client.force_login(user)
        self.assert_next(CERTIFICATE_LAST)

    def test_it_goes_by_the_reader_s_own_answers_and_is_never_cached(self):
        # Acceptance 15: nothing of someone else's that decides an order changes this one: the
        # answers of one, the exam of another, the questionnaire of a third.
        below = consented_user(username="next_other_below")
        AidAndSubsidy.objects.create(user=below, certificate="below")
        short = consented_user(username="next_other_short")
        self.make_audiogram(test_guide_summary.PTA_53_75, test_guide_summary.PTA_60, user=short)
        took_ioi_ha(consented_user(username="next_other_worn"), FITTED_ON)
        self.sign_in("next_own")
        self.assert_next(CERTIFICATE_FIRST)
        for slug in TITLES:
            with self.subTest(chapter=slug):
                response = self.client.get(reverse("guide_chapter", args=[slug]))
                self.assertIn("no-store", response["Cache-Control"])

    BACK_BUTTON = test_guide.ChapterTidyT367Tests.BACK_BUTTON

    def main(self, slug):
        content = self.chapter(slug)
        return content[content.index("<main") : content.index("</main>")]

    def row_at(self, main):
        return main.index('<a class="link-card" href="/guide/')

    # Spec #576 acceptance 16: what a chapter's end had is still there, after the row.
    def test_signed_out_the_row_is_before_the_way_back_and_the_sources(self):
        main = self.main("assessment")
        self.assertIn(
            f'<p class="mt-4 mb-0"><a class="inline-link" href="/guide">{test_guide.BACK}</a></p>',
            main,
        )
        self.assertLess(main.index("</article>"), self.row_at(main))
        self.assertLess(self.row_at(main), main.index(self.BACK_BUTTON))
        self.assertLess(main.index(self.BACK_BUTTON), main.index("<summary>資料來源</summary>"))

    def test_signed_in_the_row_is_between_the_note_and_the_way_back(self):
        # Acceptance 14.
        self.sign_in("next_note", certificate="no_subsidy")
        main = self.main("assessment")
        self.assertLess(main.index("看沒有身障證明時"), self.row_at(main))
        self.assertLess(self.row_at(main), main.index(self.BACK_BUTTON))
