import re
from datetime import date

from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from screening.models import AidAndSubsidy
from screening.tests import test_guide_summary, test_subsidy_estimate
from screening.tests.helpers import consented_user, took_ioi_ha

PTA_55 = test_guide_summary.PTA_55
PTA_45 = (45, 45, 45, 45)
# ADR 0093: my guide's 引導卡 are 照顧旅程 step 5's list with 記錄聽力圖 and 試算補助 before it, and
# the 章節磚 (#779) under them. The three ways through, by 身障證明 and the estimate:
FIRST = ("audiogram", "subsidy")
LAST = ("types-and-prices", "fitted", "benefit")
APPLYING = (*FIRST, "certificate", "form-9", "notice", "before-you-go", *LAST, "form-25")
MAY_QUALIFY = (*FIRST, "certificate", "before-you-go", *LAST)
SHORT = (*FIRST, "before-you-go", *LAST, "certificate")
WEARING = (*FIRST, "fitted", "benefit")
TILES = ("assessment", "form-9", "before-you-go", "types-and-prices", "after-fitting", "form-25")
CARD = re.compile(r'<li class="guide-card[^"]*" data-card="([a-z0-9-]+)".*?</li>', re.S)
TILE = re.compile(r'<a class="chapter-tile" href="/guide/([a-z0-9-]+)"')
BUTTON = re.compile(r'<a class="btn btn-hero btn-lg guide-card-button" href="([^"]+)">')
STAMP = "已完成"


def cards(response):
    """Each 引導卡's (slug, markup), in page order."""
    content = response.content.decode()
    return [(match.group(1), match.group(0)) for match in CARD.finditer(content)]


def buttons(markup):
    return BUTTON.findall(markup)


class GuideCardsSignedOutTests(TestCase):
    """#774 acceptance 1, ADR 0093: signed out, the cards of someone not answered yet, one button
    each and none done, the six chapter tiles under them, and neither the route nor a question."""

    @classmethod
    def setUpTestData(cls):
        call_command("loaddata", "questions_fixture", verbosity=0)
        call_command("seed_questionnaires", verbosity=0)

    def setUp(self):
        self.response = self.client.get(reverse("guide"))

    def test_the_cards_come_in_order_with_one_button_each_and_none_done(self):
        found = cards(self.response)
        self.assertEqual([slug for slug, _ in found], list(MAY_QUALIFY))
        for slug, markup in found:
            with self.subTest(card=slug):
                self.assertEqual(len(buttons(markup)), 1)
                self.assertNotIn(STAMP, markup)

    def test_the_six_chapter_tiles_come_after_the_cards_in_reading_order(self):
        content = self.response.content.decode()
        self.assertEqual(TILE.findall(content), list(TILES))
        self.assertLess(content.rindex('class="guide-card'), content.index('class="chapter-tile"'))

    def test_neither_the_route_nor_any_question_is_on_the_page(self):
        content = self.response.content.decode()
        self.assertNotIn('class="route', content)
        self.assertNotIn("<form", content[content.index("<main") : content.index("</main>")])

    def test_the_subsidy_card_leads_to_the_subsidy_estimate(self):
        # #774 acceptance 6.
        self.assertEqual(buttons(dict(cards(self.response))["subsidy"]), [reverse("guide_subsidy")])

    def test_the_old_edit_address_shows_the_page(self):
        # #774 acceptance 24: /guide?edit=form-9, kept from the route, opens the cards.
        response = self.client.get(reverse("guide"), {"edit": "form-9"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual([slug for slug, _ in cards(response)], list(MAY_QUALIFY))


class GuideCardStampTests(TestCase):
    """#774 acceptance 2-5, ADR 0093: signed in, each card 已完成 by the audiogram, the chapter
    opened, the estimate's result or 我的進度, the same as the 照顧旅程's step 5."""

    @classmethod
    def setUpTestData(cls):
        call_command("loaddata", "questions_fixture", verbosity=0)
        call_command("seed_questionnaires", verbosity=0)

    def setUp(self):
        self.user = consented_user(username="card_stamps")
        self.client.force_login(self.user)

    make = test_guide_summary.GuideSummaryTests.make

    def cards(self):
        return cards(self.client.get(reverse("guide")))

    def slugs(self):
        return tuple(slug for slug, _ in self.cards())

    def stamped(self):
        """The slugs of the cards stamped 已完成, in page order."""
        return [slug for slug, markup in self.cards() if STAMP in markup]

    def card(self, slug):
        return dict(self.cards())[slug]

    def aid(self, **answers):
        AidAndSubsidy.objects.update_or_create(user=self.user, defaults=answers)

    def test_signed_in_without_records_no_card_is_stamped(self):
        self.assertEqual(self.stamped(), [])

    def test_a_readable_audiogram_stamps_the_audiogram_card(self):
        self.make(PTA_55, PTA_55)
        self.assertEqual(self.stamped(), ["audiogram"])
        self.assertEqual(buttons(self.card("audiogram")), [reverse("audiogram_new")])

    def test_an_audiogram_with_too_little_data_is_not_stamped_and_its_button_edits_it(self):
        audiogram = self.make((20, 20, 20, 20), (20, 20, 20, 20))
        audiogram.points.filter(ear="left", frequency=4000).delete()
        self.assertEqual(self.stamped(), [])
        markup = self.card("audiogram")
        self.assertEqual(buttons(markup), [reverse("audiogram_edit", args=[audiogram.pk])])
        self.assertIn(">修改這張聽力圖</a>", markup)

    def test_the_two_chapters_viewed_stamp_their_cards(self):
        for chapter in ("before-you-go", "types-and-prices"):
            self.client.get(reverse("guide_chapter", args=[chapter]))
        self.assertEqual(self.stamped(), ["before-you-go", "types-and-prices"])

    def test_the_estimate_walked_to_its_result_stamps_the_subsidy_card(self):
        # The answers on the way stamp nothing; the result does, and what it was answered with.
        url = reverse("guide_subsidy")
        answers = test_subsidy_estimate._given(test_subsidy_estimate._answers())
        *on_the_way, last = answers
        given = {}
        for name in on_the_way:
            given[name] = answers[name]
            self.client.post(url, {"shown": name, **given})
        self.assertEqual(self.stamped(), [])
        given[last] = answers[last]
        self.assertContains(self.client.post(url, {"shown": last, **given}), "預估最高補助")
        self.assertEqual(self.stamped(), ["subsidy", "certificate", "form-9", "notice"])

    def test_the_application_s_answers_stamp_its_cards_and_not_the_estimate_s(self):
        self.aid(
            certificate="yes",
            form_9_done=True,
            notice_received=True,
            approved_ears="both",
            level="mid",
        )
        self.assertEqual(self.stamped(), ["certificate", "form-9", "notice"])

    def test_wearing_s_answers_and_the_first_ioi_ha_stamp_their_cards(self):
        day = date(2026, 5, 1)
        self.aid(fitted_on=day, ear="both", subsidy="other")
        self.assertEqual(self.stamped(), ["fitted"])
        took_ioi_ha(self.user, day)
        self.assertEqual(self.stamped(), ["fitted", "benefit"])
        self.assertEqual(self.slugs(), WEARING)

    def test_with_a_certificate_or_applying_the_application_s_steps_are_there(self):
        for certificate in ("yes", "applying"):
            with self.subTest(certificate=certificate):
                self.aid(certificate=certificate)
                self.assertEqual(self.slugs(), APPLYING)

    def test_estimated_to_reach_the_threshold_applying_comes_first(self):
        self.make(PTA_55, PTA_55)
        for certificate in ("", "no_subsidy"):
            with self.subTest(certificate=certificate):
                self.aid(certificate=certificate)
                self.assertEqual(self.slugs(), MAY_QUALIFY)
                self.assertIn("估算達到門檻", self.card("certificate"))

    def test_estimated_short_of_the_threshold_the_certificate_comes_last(self):
        self.make(PTA_45, PTA_45)
        self.assertEqual(self.slugs(), SHORT)
        self.assertIn("估算未達門檻", self.card("certificate"))
        # Applying all the same, the application's steps.
        self.aid(certificate="applying")
        self.assertEqual(self.slugs(), APPLYING)

    def test_form_25_is_a_wearer_s_only_when_the_subsidy_asks_for_it(self):
        for level, slugs in (("mid", (*WEARING, "form-25")), ("basic", WEARING)):
            with self.subTest(level=level):
                self.aid(fitted_on=date(2026, 5, 1), subsidy="disability", level=level)
                self.assertEqual(self.slugs(), slugs)

    def test_the_bar_says_where_the_user_is_and_leads_to_my_progress(self):
        def bar():
            content = self.client.get(reverse("guide")).content.decode()
            return re.search(
                r'<a class="link-card mb-6" href="/guide/progress">.*?link-card-title">([^<]*)<',
                content,
                re.S,
            ).group(1)

        self.assertEqual(bar(), "還沒填")
        self.aid(certificate="yes", form_9_done=True)
        self.assertEqual(bar(), "九號表做好了，在等核定公文")

    def current(self):
        """The card guide.js opens the page at."""
        content = self.client.get(reverse("guide")).content.decode()
        return re.findall(r'data-card="([a-z0-9-]+)" data-current', content)

    def told(self, step, **more):
        """我的進度 saved at the step."""
        self.client.post(reverse("guide_progress"), {"step": step, **more})

    def test_not_started_goes_to_the_audiogram_then_the_estimate_then_the_certificate(self):
        # The owner, 2026-12-22, with an estimate short of the threshold too and every chapter
        # read: never at 開始配戴助聽器.
        for chapter in ("before-you-go", "types-and-prices"):
            self.client.get(reverse("guide_chapter", args=[chapter]))
        self.told("no-certificate")
        self.assertEqual(self.current(), ["audiogram"])
        self.make(PTA_45, PTA_45)
        self.assertEqual(self.current(), ["subsidy"])
        self.user.guide_views.create(chapter="subsidy-estimate")
        self.assertEqual(self.current(), ["certificate"])
        self.assertEqual(self.slugs(), MAY_QUALIFY)

    def test_each_step_of_my_progress_opens_its_own_card(self):
        # Without an audiogram or an estimate: the steps before it are behind the user.
        notice = {"approved_ears": "both", "level": "mid"}
        for step, more, card in (
            ("below", {}, "before-you-go"),
            ("applying", {}, "certificate"),
            ("certificate", {}, "form-9"),
            ("form-9", {}, "notice"),
            ("notice", notice, "before-you-go"),
            ("wearing", {"fitted_on": "2026-05-01", "subsidy": "other"}, "benefit"),
        ):
            with self.subTest(step=step):
                self.told(step, **more)
                self.assertEqual(self.current(), [card])

    def test_short_of_the_standard_is_led_to_try_hearing_aids_with_no_application(self):
        self.told("below")
        self.assertEqual(self.slugs(), SHORT)
        page = self.client.get(reverse("guide"))
        self.assertContains(page, "未達補助標準但想嘗試助聽器")

    def test_received_stamps_the_notice_and_goes_on_to_the_next(self):
        self.told("applying")
        self.assertIn(">已收到</button>", self.card("notice"))
        response = self.client.post(reverse("notice_received"), {"next": "/guide"})
        there = "/guide?done=notice#contents-title"
        self.assertRedirects(response, there, fetch_redirect_response=False)
        # The steps before it are taken as done.
        self.assertEqual(self.stamped(), ["certificate", "form-9", "notice"])
        self.assertEqual(self.current(), ["before-you-go"])
        self.assertContains(self.client.get(reverse("guide")), "收到核定公文，還沒買")
        self.assertEqual(buttons(self.card("notice")), ["/guide/progress?step=notice"])

    def test_received_is_only_the_signed_in_user_s_own_and_never_by_get(self):
        other = consented_user(username="card_other")
        AidAndSubsidy.objects.create(user=other, certificate="applying")
        self.assertEqual(self.client.get(reverse("notice_received")).status_code, 405)
        self.client.post(reverse("notice_received"))
        self.assertIsNone(AidAndSubsidy.for_user(other).notice_received)
        self.client.logout()
        response = self.client.post(reverse("notice_received"), {"next": "/guide"})
        self.assertRedirects(response, "/login?next=/guide", fetch_redirect_response=False)
