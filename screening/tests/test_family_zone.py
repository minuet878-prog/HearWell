"""Spec #426 (家人專區): the zone's home page and ways to reach it (#427), its scenarios (#428),
what to say when an elder refuses (#429)."""

import hashlib
import inspect
import re
from dataclasses import replace
from datetime import date
from itertools import pairwise
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.core.management import call_command
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from screening.family_zone import (
    COMMUNICATION_CHECKED_ON,
    COMMUNICATION_SCENARIOS,
    COMMUNICATION_SOURCES,
    RELUCTANT_CHECKED_ON,
    RELUCTANT_SITUATIONS,
    RELUCTANT_SOURCES,
)
from screening.models import Questionnaire, ReportShare, Submission, User
from screening.questionnaires import hhie_s
from screening.tests import test_pages
from screening.tests.helpers import consented_user, submission_with_answers
from screening.views import family

FAMILY_CARD = "我是家人：怎麼陪伴聽損的家人"
LEARN_CARD = "溝通與陪伴"  # #754: the 了解 row's line, under its title 家人專區
# The footer's short name since readability batch 1 (the owner's A, 2026-11-16).
FOOTER_LINK = "家人專區"
# As reviewed on 2026-10-17 (spec appendix A): over the talking tips (family_talk).
TALK_INTRO = (
    "家人有聽力困難時，日常對話常常要講好幾次，雙方都容易累、容易誤會。"
    "下面幾個小方法，可以讓溝通輕鬆一點。"
)
URGENT = (
    "出現下面任何一種情況，不要等下次回診，請盡快到耳鼻喉科就醫：",
    "突然聽不到或聽力變差（一耳或兩耳，幾小時到幾天內發生），"
    "可能伴隨耳鳴、耳悶或暈眩。這可能是突發性聽力損失，越早治療效果越好。",
    "耳朵痛、流膿或流血。",
    "嚴重暈眩、天旋地轉，或走路不穩。",
    "頭部受傷後聽力改變。",
    "如果同時出現臉歪嘴斜、單側手腳無力、說話不清楚，可能是中風，請立刻撥打 119。",
)
# 點選看說明's script, a Vite entry since #865.
PICK_EXPLAIN_SCRIPT = (
    r'<script type="module" src="[^"]*screening/frontend/pick-explain\.[^"]*js"></script>'
)
AID_NOTE = "剛開始不習慣、回診和保養時可以怎麼陪"
# (href, icon or nothing, title, the line under it or nothing) of each of the zone's entries.
ENTRY = re.compile(
    r'<a class="link-card[^"]*" href="([^"]*)">\s*'
    r'(?:<span class="action-card-icon" aria-hidden="true" data-icon="([^"]+)">.*?</span>\s*)?'
    r'<span class="link-card-body">\s*<span class="link-card-title">([^<]*)</span>\s*'
    r"(?:<span>([^<]*)</span>\s*)?</span>",
    re.S,
)
# What SignsInWithARecord's answers come to on HHIE-S, worked out by hand: 16 of 40.
RECORD_LEVEL = "輕度到中度影響"
RECORD_TOTAL = r"(?<!\d)16(?!\d)"


def _main(content):
    return content[content.index("<main") : content.index("</main>")]


class SignsInWithARecord:
    """For pages that read nobody's records: an account with a graded record to prove it on."""

    def sign_in_with_a_record(self, username):
        call_command("loaddata", "questions_fixture.json", verbosity=0)
        user = consented_user(username=username, email=f"{username}@example.com")
        record = submission_with_answers(
            user, hhie_s.CODE, [4, 4, 2, 0, 0, 0, 4, 0, 0, 2], wearing_hearing_aid=False
        )
        self.client.force_login(user)
        # The account's own result page does show these, so their absence elsewhere means something.
        own_result = self.client.get(reverse("result", args=[record.pk])).content.decode()
        self.assertIn(RECORD_LEVEL, own_result)
        self.assertRegex(own_result, RECORD_TOTAL)

    def assert_shows_no_record(self, content, username):
        self.assertNotIn(RECORD_LEVEL, content)
        main = _main(content)
        self.assertNotRegex(re.sub(r"<[^>]+>", " ", main), RECORD_TOTAL)
        self.assertNotIn(username, main)


class FamilyZoneHomeTests(SignsInWithARecord, TestCase):
    def setUp(self):
        self.url = reverse("family_guide")

    def _home(self):
        response = self.client.get(reverse("index"))
        self.assertEqual(response.status_code, 200)
        return _main(response.content.decode())

    def test_visitor_reaches_the_family_zone_by_its_door(self):
        # Spec #655 (#673, grill Q4): the door 我擔心家人的聽力 takes the place of the text link
        # 我是家人; spec #741 (#752): 擔心家人的聽力, the first door under the blue hero card.
        main = self._home()
        self.assertNotIn("我是家人", main)
        door = main.index(f'href="{self.url}" data-door="door_family"')
        self.assertLess(main.index('<section class="hero-card"'), door)

    def test_new_user_without_records_has_the_family_door(self):
        # #459 kept the 空狀態首頁's way in as a text link 我是家人 (mockup #458 A); since the
        # owner's 2026-11-27 walkthrough it is the visitor's door, first, not counted.
        self.client.force_login(consented_user(username="zone_new"))
        main = self._home()
        self.assertNotIn("我是家人", main)
        door = main.index(f'<a class="link-card home-door" href="{self.url}">')
        self.assertLess(door, main.index('href="/guide">'))
        self.assertNotIn("data-door=", main)

    def test_returning_user_home_has_no_family_card_and_the_same_tabs(self):
        user = consented_user(username="zone_returning")
        questionnaire = Questionnaire.objects.create(questionnaire_name="HHIE-S", code="hhie-s")
        Submission.objects.create(user=user, questionnaire=questionnaire)
        self.client.force_login(user)
        response = self.client.get(reverse("index"))
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn("journey-steps", content)  # really the returning user's page
        self.assertNotIn(FAMILY_CARD, content)
        self.assertNotIn(f'href="{self.url}">我是家人', content)
        # The owner's 2026-11-27 walkthrough: the family door under the 照顧旅程, not counted.
        self.assertIn(f'<a class="link-card home-door" href="{self.url}">', content)
        nav = test_pages.RedesignLayoutTests.NAV.search(content).group()
        self.assertEqual(
            re.findall(r"<span>([^<]+)</span>", nav),
            ["首頁", "問卷", "紀錄", "了解"],
        )

    # The zone's home page: picked on the comparison page, option A.
    def _zone(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def _entries(self, content):
        start = content.index('aria-label="專區內容"')
        return content[start : content.index("</nav>", start)]

    def assert_zone_home(self):
        content = self._zone()
        self.assertEqual(re.findall(r"<h1[^>]*>([^<]*)</h1>", content), ["家人專區"])
        self.assertRegex(
            content,
            r"<title>\s*家人聽力不好怎麼辦？給家屬的溝通與陪伴方法｜聽伴\s*</title>",  # noqa: RUF001
        )
        self.assertEqual(
            ENTRY.findall(self._entries(content)),
            [
                # Spec #655 (#675): first the three family pages' group.
                ("/family/signs", "help", "怎麼知道爸媽的聽力變差了", ""),
                ("/family/loud-tv", "info", "爸媽看電視開很大聲", ""),
                ("/family/huh", "question", "一直說「蛤」", ""),
                # #487 (the #485 mockup ⑤): the hearing loss simulator first in its group.
                ("/learn/simulator", "sound", "先聽聽看他聽到的聲音", ""),
                ("/family/talk", "family", "怎麼跟他說話", ""),
                ("/family/visits", "clipboard", "陪診與待辦", ""),
                ("/family/reluctant", "question", "長輩不肯去怎麼說", ""),
                ("/family/hearing-aids", "ear", "助聽器相關知識", ""),
            ],
        )
        # Readability batch 2: rows that open pages; 陪伴配戴助聽器's fold moved to the
        # hearing aids page (test_family_redesign). The urgent box is never folded, has no row.
        self.assertNotIn("<details", self._entries(content))
        self.assertNotIn(AID_NOTE, content)
        nav = test_pages.RedesignLayoutTests.NAV.search(content).group()
        self.assertEqual(
            re.findall(r'aria-current="page"[^>]*>.*?<span>([^<]+)</span>', nav, re.S),
            ["了解"],
        )

    def test_visitor_sees_the_zone_home_without_logging_in(self):
        self.assert_zone_home()

    def test_signed_in_user_sees_the_same_zone_home_without_their_data(self):
        visitor_main = _main(self._zone())
        self.sign_in_with_a_record("zone_private")
        self.assert_zone_home()
        content = self._zone()
        self.assertEqual(_main(content), visitor_main)
        self.assert_shows_no_record(content, "zone_private")

    # Old links and the reviewed words (the talk and aid tips word by word: test_family_guide).
    def test_old_anchors_land_on_their_original_sections_with_the_reviewed_words(self):
        content = self._zone()
        self.assertNotIn(TALK_INTRO, content)
        # #469: talk-title went with its tips to family_talk (test_family_redesign); readability
        # batch 2: aid-title with its tips to family_hearing_aids.
        self.assertNotIn('id="aid-title"', content)
        for anchor, heading in (("urgent-title", "什麼時候要馬上就醫"),):
            with self.subTest(anchor=anchor):
                self.assertEqual(content.count(f'id="{anchor}"'), 1)
                self.assertRegex(content, rf'<h2 id="{anchor}"[^>]*>(<svg.*?</svg>)?{heading}</h2>')
        start = content.index('id="urgent-title"')
        urgent = re.sub(r"<[^>]+>", "", content[start : content.index("</section>", start)])
        for words in URGENT:
            with self.subTest(words=words):
                self.assertIn(words, urgent)

    # Each way in, followed: the page answers, and a jump's section is on it.
    def test_entries_from_learn_footer_and_shared_report_reach_the_zone(self):
        user = consented_user(username="zone_sharer")
        share = ReportShare.objects.create(user=user)
        zone = self._zone()
        pages = {
            "了解": (reverse("learn"), LEARN_CARD),
            "頁尾": (reverse("privacy"), FOOTER_LINK),
            "分享報告": (reverse("shared_report", args=[share.token]), "陪伴配戴助聽器"),
        }
        for name, (url, words) in pages.items():
            with self.subTest(page=name):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                content = response.content.decode()
                self.assertIn(words, content)
                links = re.findall(rf'href="({self.url}(?:#[^"]*)?)"', content)
                self.assertTrue(links)
                for link in links:
                    path, _, anchor = link.partition("#")
                    self.assertEqual(self.client.get(path).status_code, 200)
                    if anchor:
                        self.assertIn(f'id="{anchor}"', zone)


class FamilyContentDefinitionTests(TestCase):
    """#428 (spec #426): the scenarios' words live in one definition, for review in one place."""

    def _words(self):
        for scenario in COMMUNICATION_SCENARIOS:
            yield scenario.prompt
            for option in scenario.options:
                yield option.label
                yield option.explanation

    def test_five_scenarios_of_three_options_each_with_an_explanation(self):
        self.assertEqual(len(COMMUNICATION_SCENARIOS), 5)
        for scenario in COMMUNICATION_SCENARIOS:
            with self.subTest(code=scenario.code):
                self.assertTrue(scenario.prompt.strip())
                self.assertEqual(len(scenario.options), 3)
                for option in scenario.options:
                    self.assertTrue(option.label.strip())
                    self.assertTrue(option.explanation.strip())

    # The code names the radio group, so two alike would become one question on the page.
    def test_codes_differ(self):
        codes = [scenario.code for scenario in COMMUNICATION_SCENARIOS]
        self.assertEqual(len(set(codes)), len(codes))

    # The talk section's two sources, spelled out here so a typo in either place shows.
    def test_sources_and_checked_date(self):
        self.assertEqual(
            [url for _, url in COMMUNICATION_SOURCES],
            [
                "https://www.asha.org/about/press-room/articles/"
                "tips-for-communicating-with-someone-who-has-hearing-loss/",
                "https://www.hearingloss.org/managing-hearing-loss/hearing-loss-101/"
                "communication-tips/",
            ],
        )
        for title, _ in COMMUNICATION_SOURCES:
            self.assertTrue(title.strip())
        self.assertEqual(COMMUNICATION_CHECKED_ON, date(2026, 11, 6))

    # No verdict and nothing beyond the reviewed tips: no numbers, and 「您」 not 「你」.
    def test_words_never_judge_or_add_numbers(self):
        for words in self._words():
            with self.subTest(words=words):
                self.assertNotRegex(words, r"對錯|答對|答錯|正確|錯誤|分數|總分|得分|幾分")
                self.assertNotRegex(words, r"\d")
                self.assertNotIn("你", words)

    # The options the scenarios use stay plain: only 長輩不肯去 has more than a paragraph.
    def test_scenarios_carry_only_their_explanation(self):
        for scenario in COMMUNICATION_SCENARIOS:
            for option in scenario.options:
                with self.subTest(option=option.label):
                    self.assertEqual(option.try_saying, ())
                    self.assertEqual(option.avoid_saying, ())
                    self.assertEqual(option.next_steps, ())

    # #429: the three situations, each with 2-3 things to try, 1-2 that backfire, and a next step.
    def test_reluctant_situations_are_complete(self):
        options = RELUCTANT_SITUATIONS.options
        self.assertEqual(len(options), 3)
        self.assertTrue(RELUCTANT_SITUATIONS.prompt.strip())
        for option in options:
            with self.subTest(option=option.label):
                self.assertTrue(option.explanation.strip())
                self.assertIn(len(option.try_saying), (2, 3))
                self.assertIn(len(option.avoid_saying), (1, 2))
                self.assertGreaterEqual(len(option.next_steps), 1)
                for words, url_name in option.next_steps:
                    self.assertTrue(words.strip())
                    self.assertTrue(reverse(url_name))

    # Reviewed sources only, each spelled out so a typo in either place shows.
    def test_reluctant_sources_and_checked_date(self):
        self.assertEqual(
            [url for _, url in RELUCTANT_SOURCES],
            [
                "https://www.ncoa.org/article/how-to-talk-about-hearing-loss/",
                "https://www.asha.org/siteassets/ais/ais-support-for-caregivers.pdf",
                "https://www.asha.org/siteassets/ais/ais-hearing-loss-helping-others-cope.pdf",
                "https://www.nidcd.nih.gov/health/hearing-aids",
            ],
        )
        for title, _ in RELUCTANT_SOURCES:
            self.assertTrue(title.strip())
        self.assertEqual(RELUCTANT_CHECKED_ON, date(2026, 11, 6))

    # 您 for the reader, no diagnosis, no promise, no fright (ADR 0013): no numbers, no dementia,
    # risk, cure or guarantee, even as an example of what not to say.
    def test_reluctant_words_never_frighten_diagnose_or_promise(self):
        for option in RELUCTANT_SITUATIONS.options:
            for words in (
                option.label,
                option.explanation,
                *option.try_saying,
                *option.avoid_saying,
                *(step for step, _ in option.next_steps),
            ):
                with self.subTest(words=words):
                    self.assertNotRegex(words, r"\d")
                    self.assertNotIn("你", words)
                    self.assertNotRegex(words, r"失智|風險|治好|治癒|保證|診斷|百分")


class FamilyScenarioTests(TestCase):
    """#428 (spec #426): the scenarios, as the server sends them; on /family/talk since #469. What
    the script does with them is in pick-explain.test.js and e2e.main_flow.FamilyScenarioTest."""

    def setUp(self):
        self.url = reverse("family_talk")
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.content = response.content.decode()
        start = self.content.index('<section class="mb-6" aria-labelledby="scenarios-title"')
        self.section = self.content[start : self.content.index("</section>", start)]

    def _sources(self):
        start = self.content.index('<details class="result-details family-sources">')
        return self.content[start : self.content.index("</details>", start)]

    def _fieldsets(self):
        return re.findall(r"<fieldset.*?</fieldset>", self.section, re.S)

    def test_section_sits_between_the_talk_tips_and_the_disclaimer(self):
        self.assertRegex(
            self.section,
            r'<h2 id="scenarios-title"[^>]*>(<svg.*?</svg>)?遇到這些情況，您會怎麼做？</h2>',
        )
        positions = [
            self.content.index(marker)
            for marker in ("保持耐心並鼓勵他參與對話", 'id="scenarios-title"', "這些是一般性的建議")
        ]
        self.assertEqual(positions, sorted(positions))

    # Fieldset, legend and native radios: the keyboard and screen readers get a radio group.
    def test_each_scenario_is_a_group_of_radios_named_by_its_code(self):
        fieldsets = self._fieldsets()
        self.assertEqual(len(fieldsets), len(COMMUNICATION_SCENARIOS))
        for fieldset, scenario in zip(fieldsets, COMMUNICATION_SCENARIOS, strict=True):
            with self.subTest(code=scenario.code):
                self.assertIn(f">{scenario.prompt}</legend>", fieldset)
                labels = re.findall(
                    rf'<label><input type="radio" name="{scenario.code}" autocomplete="off">'
                    r"<span>([^<]+)</span></label>",
                    fieldset,
                )
                self.assertEqual(labels, [option.label for option in scenario.options])

    # JavaScript off: all of it is already there and nothing hides it. Each explanation sits under
    # its own option's words.
    def test_server_sends_every_explanation_with_its_option_and_hides_none(self):
        for fieldset, scenario in zip(self._fieldsets(), COMMUNICATION_SCENARIOS, strict=True):
            with self.subTest(code=scenario.code):
                found = re.findall(
                    r"<li><strong[^>]*>([^<]+)</strong><p[^>]*>([^<]+)</p></li>", fieldset
                )
                self.assertEqual(
                    found, [(option.label, option.explanation) for option in scenario.options]
                )
                self.assertNotRegex(fieldset, r"\shidden[\s>]")

    # One live region a question, empty at first, to read the new explanation out.
    def test_each_scenario_has_one_polite_live_region(self):
        for fieldset in self._fieldsets():
            self.assertRegex(fieldset, r'<div [^>]*aria-live="polite"[^>]*></div>')
            self.assertEqual(fieldset.count("aria-live"), 1)

    def test_script_loads_as_a_module(self):
        self.assertRegex(self.content, PICK_EXPLAIN_SCRIPT)

    # Today's scenarios have no subheads; one that did would be a bold label, not a section title
    # (#469, the #468 mockup).
    def test_a_scenario_subhead_would_be_a_label(self):
        scenario = COMMUNICATION_SCENARIOS[0]
        option = replace(scenario.options[0], try_saying=("一句話",))
        with patch(
            "screening.views.family.COMMUNICATION_SCENARIOS",
            (replace(scenario, options=(option,)),),
        ):
            content = self.client.get(self.url).content.decode()
        self.assertIn('<p class="part-label">可以試看看的說法</p>', content)

    # Nothing is scored and nothing is sent: no form to submit, no verdict on the page.
    def test_no_form_score_or_verdict(self):
        self.assertNotIn("<form", self.section)
        self.assertNotIn("<button", self.section)
        text = re.sub(r"<[^>]+>", "", self.section)
        self.assertNotRegex(text, r"答對|答錯|正確|錯誤|分數|總分|得分")

    def test_sources_and_checked_date_under_the_page_sources(self):
        sources = self._sources()
        start = sources.index("<h3>遇到這些情況，您會怎麼做？</h3>")
        group = sources[start:]
        self.assertIn(
            '<a href="https://www.asha.org/about/press-room/articles/'
            'tips-for-communicating-with-someone-who-has-hearing-loss/">'
            "美國聽語學會（ASHA）〈Tips for Communicating With Someone Who Has Hearing Loss〉</a>",
            group,
        )
        self.assertIn(
            '<a href="https://www.hearingloss.org/managing-hearing-loss/hearing-loss-101/'
            'communication-tips/">美國聽損協會（HLAA）〈Communication Tips〉</a>',
            group,
        )
        # #469: the check date stays outside the 出處 fold.
        self.assertIn("情境題內容查核於 2026/11/06。", self.content[self.content.index(sources) :])
        self.assertNotIn("情境題內容查核於", sources)

    def test_visitor_and_signed_in_user_get_the_same_section(self):
        self.client.force_login(consented_user(username="scenario_user"))
        content = self.client.get(self.url).content.decode()
        self.assertIn(self.section, content)


class FamilyReluctantTests(SignsInWithARecord, TestCase):
    """#429 (spec #426): 長輩不肯去怎麼說, as the server sends it. What the script does with it is
    in pick-explain.test.js and e2e.main_flow.FamilyReluctantTest."""

    # Written out: each situation's next steps, independent of the definition.
    NEXT_STEPS = (
        ["/questionnaire_list"],
        ["/questionnaire_list", "/audiograms/new"],
        ["/guide"],
    )

    def setUp(self):
        self.url = reverse("family_reluctant")
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.content = response.content.decode()
        self.main = _main(self.content)

    def _items(self):
        start = self.main.index("<ul", self.main.index("<fieldset"))
        return re.findall(
            r"<li><strong.*?</li>\s*(?=<li><strong|</ul>\s*<div)", self.main[start:], re.S
        )

    def test_address_is_family_reluctant(self):
        self.assertEqual(self.url, "/family/reluctant")

    def test_page_has_one_heading_its_title_and_the_learn_tab(self):
        self.assertEqual(re.findall(r"<h1[^>]*>([^<]*)</h1>", self.content), ["長輩不肯去怎麼說"])
        self.assertRegex(
            self.content,
            r"<title>\s*長輩不肯檢查聽力、不肯戴助聽器，怎麼開口？｜聽伴\s*</title>",  # noqa: RUF001
        )
        nav = test_pages.RedesignLayoutTests.NAV.search(self.content).group()
        self.assertEqual(
            re.findall(r'aria-current="page"[^>]*>.*?<span>([^<]+)</span>', nav, re.S),
            ["了解"],
        )

    # Radios to pick a situation, with its words all there and nothing hiding them: without
    # JavaScript they all show. One live region to read the picked one out.
    def test_server_sends_every_situation_in_full_with_a_live_region(self):
        self.assertEqual(
            re.findall(
                r'<label><input type="radio" name="[^"]+" autocomplete="off">'
                r"<span>([^<]+)</span></label>",
                self.main,
            ),
            ["不承認聽不到", "不想去檢查", "不想戴助聽器"],
        )
        # The situations, before 傳給他 (spec #655, #674), whose hidden buttons and copy status
        # are its own (test_send_to_him).
        situations = self.main[: self.main.index('<section class="send-to-him mt-8"')]
        self.assertNotRegex(situations, r"\shidden[\s>]")
        self.assertEqual(situations.count('aria-live="polite"'), 1)
        self.assertRegex(self.content, PICK_EXPLAIN_SCRIPT)
        items = self._items()
        self.assertEqual(len(items), 3)
        for item, option in zip(items, RELUCTANT_SITUATIONS.options, strict=True):
            with self.subTest(option=option.label):
                self.assertIn(f">{option.label}</strong>", item)
                self.assertIn(option.explanation, item)
                self.assertIn(">可以試看看的說法</p>", item)
                self.assertIn(">容易有反效果的說法</p>", item)
                self.assertIn(">下一步</p>", item)
                for words in option.try_saying:
                    self.assertIn(f"<li>{words}</li>", item)
                # What is said, then why it backfires on a line of its own.
                for words in option.avoid_saying:
                    said, mark, why = words.partition("」")
                    self.assertRegex(item, f"<li>{said}{mark}<span [^>]*>{why}</span></li>")

    # Screen readers walk a page by its headings, so none may skip a level under the h1.
    def test_headings_never_skip_a_level(self):
        levels = [int(level) for level in re.findall(r"<h([1-6])[\s>]", self.main)]
        self.assertEqual(levels[0], 1)
        for previous, level in pairwise(levels):
            self.assertLessEqual(level, previous + 1)

    # Each next step goes to a page that exists: open, or asking a visitor to log in first.
    def test_next_steps_link_to_pages_that_exist(self):
        items = self._items()
        for item, expected in zip(items, self.NEXT_STEPS, strict=True):
            hrefs = re.findall(r'<a class="link-card[^"]*" href="([^"]*)"', item)
            self.assertEqual(hrefs, expected)
        self.assertEqual(self.client.get("/guide").status_code, 200)
        # The list is a guest's wizard since spec #492 (test_guest).
        self.assertEqual(self.client.get("/questionnaire_list").status_code, 200)
        response = self.client.get("/audiograms/new")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login", response["Location"])

    def test_foot_has_sources_checked_date_and_the_way_back(self):
        foot = self.main[self.main.index("</fieldset>") :]
        self.assertIn('<details class="result-details family-sources">', foot)
        for title, url in RELUCTANT_SOURCES:
            with self.subTest(url=url):
                self.assertIn(f'<a href="{url}">{title}</a>', foot)
        self.assertIn("內容查核於 2026/11/06。", foot)
        self.assertRegex(foot, r'<a [^>]*href="/family"[^>]*>回到家人專區</a>')

    def test_signed_in_user_gets_the_same_page_without_their_data(self):
        self.sign_in_with_a_record("reluctant_private")
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertEqual(_main(content), self.main)
        self.assert_shows_no_record(content, "reluctant_private")

    def test_user_without_consent_can_read_it(self):
        self.client.force_login(User.objects.create_user(username="reluctant_old"))
        self.assertEqual(self.client.get(self.url).status_code, 200)

    # Reads no one's data, so it can stay public: nothing in the view touches request.user.
    def test_view_never_reads_the_user(self):
        source = inspect.getsource(family.family_reluctant)
        self.assertNotIn("request.user", source)
        self.assertNotIn("login_required", source)
        self.assertEqual(self.client.get(self.url).status_code, 200)


class ReviewedPagesTests(SimpleTestCase):
    """Spec #426's second batch may add a line to the form 9 and form 25 chapters and change one
    sentence of the privacy notice; every other line stays as the owner reviewed it. Each digest
    is of that page on main before the batch, without those lines (updated by #456, which only
    took the 段落框 classes off its tags; by #467, which moved the reviewed words into the
    H1 + H2 layout and added draft key cards and question titles for the owner to review; and by
    #471, which only folded the privacy notice's sections into rows and took off its folded list
    of them, mockup #470 privacy B; and by readability batch 2, which put form 9's six steps in
    sight with their words behind 看每一步的說明, moved the warning into step 4 and shortened it and
    the first key card's line, as the owner picked in mockup-readability-batch2.html on
    2026-11-16; and by #578, which made the county centres' numbers dial links and moved their
    rows out of form 9's template into device_centres.py, in the wording the owner accepted in
    mockup-577-content-contact.html on 2026-11-16: test_guide_form_9's CentrePhoneLinksTests
    holds those rows now; and by spec #846, which renamed the heading 沒有身障證明怎麼辦？ to
    沒有身障證明，長輩還有什麼補助？ in the words the owner picked on 2026-12-18; and by
    the owner's canvas and notes of 2026-12-22, which rewrote form 25's page and form 9's).
    Failing here means reviewed words changed: have the owner review them before updating the
    digest."""

    # (page, the lines the batch may add or change, the digest without them)
    PAGES = (
        (
            "guide/form_9.html",
            (),
            "ed359a1bf8859892a06fbf784b0efa36276ade9df8dbc4a64db6e634ea763b12",
        ),
        (
            "guide/form_25.html",
            (
                '<li><span class="guide-card-art">{% include "screening/guide/icon.html" with '
                'icon="calendar" %}</span><p class="mb-0">想算出可以做的日期？',
            ),
            "6dedda3b62e754ead024afc8919e246da8fad175ac9cd2fa9bb9bc42a3576ef8",
        ),
        # #452 (spec #450) rewrote where the data is kept and who keeps it; without those lines
        # the page hashes the same before and after #452, and the owner reviews them at acceptance.
        (
            "privacy.html",
            (
                '<p class="tip-box">本站只用登入',
                "<li>網站主機和資料庫：Vultr",
                "<li>所以您的資料會傳到日本存放",
                "<li>另一份加密的備份",
                "<li>網站主機會留下連線紀錄",
                "<li>您的資料會保存到您刪除",
                "<li>刪除的資料（包括刪除的",
                "<li>Vultr（網站主機與資料庫）",
                # Spec #492's sentence on a guest's answers, which the owner reviews at acceptance.
                "{# Spec #492 (ADR 0055): a guest's answers",
                "<p>未註冊時只計算、不儲存",
                # #526's 忘記密碼時 and its lines under 為什麼蒐集, 存放在哪裡 and 會交給誰
                # (consent version 6); on 2026-11-13 the owner approved the Resend line, the 30
                # days after deleting the account, and the new highlight, and reviews the rest at
                # acceptance. The row's tags are in the digest.
                "{# #526 (spec #355): the 重設密碼信",
                '<summary><h2 id="password-reset-title"',
                "<p>您在「忘記密碼」頁輸入電子郵件後",
                "<li>寄信服務：Resend",
                "<li>為了防止有人大量試信箱",
                "<li>您忘記密碼時，寄重設密碼信給您",
                # #664 (spec #656) added the 重測提醒信 to this line.
                "<li>重設密碼信和提醒信會傳到美國",
                "<li>Resend（寄信服務",
                # Spec #505's 用 Google 登入時 (consent version 7); the owner reviews it at
                # acceptance. Its row's tags (details, summary's body, ul) are in the digest.
                "{# Spec #505 acceptance 38",
                '<summary><h2 id="google-title"',
                "<p>只拿 Google 給您的代號",
                "<li>代號：Google",
                "<li>email：第一次用 Google",
                "<p>我們不保留 Google",
                "<p>您按「使用 Google 帳戶登入」",
                # Spec #506's 用 LINE 登入時 (consent version 8), and LINE in the 登入方式 line;
                # the owner reviews them at acceptance. Its row's tags are in the digest.
                "{# Spec #506 acceptance 27",
                '<summary><h2 id="line-title"',
                "<p>只拿 LINE 給您的代號",
                "<li>代號：LINE",
                "<li>email：LINE 不給",
                "<p>我們拿到代號後",
                "<p>您按「使用 LINE 帳號登入」",
                "<li>登入方式：用 LINE 或 Google 登入時",
                # Spec #633's 意見回饋 and its lines under 為什麼蒐集 and 存放在哪裡 (the version
                # stays 8, ADR 0064); the owner approved the draft on 2026-11-16. Its row's tags
                # are in the digest.
                "{# Spec #633 (#641, ADR 0064)",
                '<summary><h2 id="feedback-title"',
                "<p>在頁尾按「意見回饋」送出時",
                "<li>您寫的內容",
                "<li>您填的 email",
                "<li>您是從哪一種頁面過來的",
                "<li>送出的時間",
                "<p>意見回饋是匿名的",
                "<p>意見回饋保存 90 天",
                "<p>為了防止有人大量送出",
                "<p>有新的意見回饋時",
                "<li>看大家在意見回饋寫了什麼",
                "<li>意見回饋保存 90 天",
                # #664 (spec #656)'s email 重測提醒 and its lines under 為什麼蒐集 and 蒐集哪些資料
                # (the version stays 8, ADR 0065); the owner approved them on 2026-11-17. Its
                # row's tags are in the digest.
                "{# Spec #656 (#664, ADR 0065)",
                '<summary><h2 id="retest-reminder-title"',
                "<p>您在「帳號設定」、首頁或結果頁打開",
                "<li>預設不寄",
                "<li>信裡有您的使用者名稱",
                "<li>可以隨時取消",
                "<li>帳號沒有 email 的",
                "<li>寄信服務和重設密碼信一樣",
                "<li>您打開 email 聽覺困擾重測提醒時",
                "<li>您有沒有打開 email 聽覺困擾重測提醒",
                # #855's email 助聽器效益重測提醒, and the 重測提醒's new name in the lines above
                # (the version stays 9, ADR 0065); the owner settled the names, and 首頁
                # in the 重測提醒's own line, on 2026-12-23.
                "<li>您打開 email 助聽器效益重測提醒時",
                "<p>您在「帳號設定」或首頁打開 email 助聽器效益重測提醒後",
                "<p>兩種提醒分開打開",
                # Spec #702's 從 iPhone 匯入 in the health data line (the version stays 8); the
                # owner picked the words on 2026-11-17.
                "<li>健康資料：每一次篩檢問卷的作答和分數",
                # Spec #733's 整體統計 and its line under 為什麼蒐集 (consent version 9, ADR 0069);
                # the owner picked the words on 2026-11-19. Its row's tags are in the digest.
                "{# Spec #733 (ADR 0069)",
                '<summary><h2 id="statistics-title"',
                "<p>我們會把大家的問卷作答",
                "<li>不會用到您的 email",
                "<li>對外只公布整體數字",
                "<li>一個數字背後少於 10 人",
                "<li>只統計同意這一版說明的人",
                "<li>刪除帳號後，您的資料不會再算進",
                "<li>以後如果要拿資料做學術研究",
                "<li>把大家的篩檢結果和聽力紀錄",
                # #749 (ADR 0076): the title in the bird's bubble, the same words.
                '{% include "screening/bird_dialogue.html" with title="隱私權說明"',
                # Spec #741's 實作中本人補充: 看過哪些選配指引頁面, my guide's page and step 2's
                # 查詢醫療院所 kept as views too (the version stays 9); the owner reviews it at
                # acceptance.
                "以及您看過哪些選配指引頁面、是否查過醫療院所、是否算過補助。",
                # Spec #794 (#796): deleting one record yourself, in 您可以要求什麼 (the version
                # stays 9, ADR 0086); the owner picked the words on 2026-12-01. Its two changed
                # lines under 存放在哪裡 are #452's above, their prefixes shortened.
                "<p>您可以自己刪除單筆紀錄",
            ),
            # #471 (the #470 mockup B) folded each part into a row and dropped the 這一頁的段落
            # list; the visible words are the same as main's apart from that list's title.
            # #526 and spec #505, #506, #633, #656 added the tags of the 忘記密碼時,
            # 用 Google 登入時, 用 LINE 登入時, 意見回饋 and email 重測提醒 rows. Spec #702 let
            # the health data line change: the page hashes the same on main and after it
            # without that line.
            # Spec #733 added the tags of the 整體統計 row. #749 took the title's line out (it is
            # in the allowed lines, the bird's). Spec #741's 實作中本人補充 took the 看過 line out:
            # without it the page hashes the same before and after the new words.
            "eb5bb9b7695a206657aea29c276f626e81461a5ab758d0178e21ab91cd06b6ca",
        ),
    )

    def test_only_the_allowed_lines_changed(self):
        templates = Path(settings.BASE_DIR) / "screening/templates/screening"
        for page, allowed, digest in self.PAGES:
            with self.subTest(page=page):
                lines = (templates / page).read_text(encoding="utf-8").splitlines(keepends=True)
                kept = [line for line in lines if not line.strip().startswith(allowed)]
                self.assertEqual(len(lines) - len(kept), len(allowed))
                self.assertEqual(hashlib.sha256("".join(kept).encode()).hexdigest(), digest)
