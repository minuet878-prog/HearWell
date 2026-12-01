"""End-to-end: a real browser walks the main flow against a live test server (spec phase6_e2e.md).

Not named test_*.py, so the normal test run skips it; run it by name after building the frontend:
    python manage.py test --settings=config.test_settings e2e.main_flow --parallel 4
"""

import base64
import calendar
import json
import os
import re
import time
from contextlib import contextmanager, nullcontext
from datetime import date, datetime, timedelta
from itertools import combinations, pairwise
from math import log2
from statistics import median
from typing import ClassVar
from unittest.mock import patch
from urllib.parse import parse_qsl, urlparse
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.management import call_command
from django.test import Client, override_settings
from django.utils import timezone
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import expect, sync_playwright

from screening.audiogram import DB_MAX
from screening.family_zone import (
    COMMUNICATION_SCENARIOS,
    HEARING_AID_CARE,
    HEARING_AID_CARE_REMINDERS,
    HEARING_AID_PROBLEMS,
    HEARING_AID_STAGES,
    HEARING_AID_WEAR,
    RELUCTANT_SITUATIONS,
    VISIT_BRING,
    VISIT_QUESTIONS,
)
from screening.fitting_route import add_months
from screening.models import (
    AidAndSubsidy,
    Answer,
    Audiogram,
    AudiogramPoint,
    Category,
    GuestMonth,
    GuideChapterView,
    NormGroup,
    Question,
    Questionnaire,
    ReportComparison,
    ReportShare,
    RetestReminder,
    Submission,
    User,
)
from screening.questionnaires.thi import SUPPORT_MESSAGE as THI_SUPPORT_MESSAGE
from screening.tests import test_line_in_app_browser
from screening.tests.apple_pdf import apple_pdf
from screening.tests.helpers import (
    GOOGLE_AUTHORIZE,
    GOOGLE_CLIENT_ID,
    LINE_AUTHORIZE,
    LINE_CHANNEL_ID,
    LINE_ENDPOINTS,
    FakeGoogle,
    FakeLine,
    consented_user,
    fake_definition,
    google_on,
    id_token,
    line_on,
    register,
    submission_with_answers,
    took_ioi_ha,
)
from screening.views.common import JUST_SAVED

# Playwright runs an event loop in this thread, which makes Django refuse database calls.
# The Django docs' fix for Playwright; this module is only imported by the e2e run.
os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"] = "true"

ARTIFACTS = settings.BASE_DIR / "e2e-artifacts"
QUESTION_COUNT = 10
# A class longer than this on CI has its tests dealt out across the machines: one process runs a
# class from start to end, so WhiteCardRuleTest (273 s on CI) alone held up its machine.
SPLIT_SECONDS = 100


def load_tests(loader, tests, pattern):
    """CI's e2e machines: E2E_SHARD=1/3 runs the first machine's share of the tests.

    Without it (a local run) every test runs. unittest calls this when loading the module.
    Each class counts as its seconds in e2e/durations.json (a class missing there counts as the
    median one; e2e/update_durations.py rewrites it); one over SPLIT_SECONDS becomes a piece per
    machine. Longest first, each goes to the machine with the fewest seconds so far, so each
    machine also starts its longest first and none is left to run alone at the end.
    """
    if not (shard := os.environ.get("E2E_SHARD")):
        return tests
    number, total = map(int, shard.split("/"))
    seconds = json.loads((settings.BASE_DIR / "e2e" / "durations.json").read_text())
    usual = median(seconds.values())
    pieces = []
    for suite in tests:
        if not (cases := list(suite)):
            continue
        time = seconds.get(type(cases[0]).__name__, usual)
        if time > SPLIT_SECONDS:
            pieces += [(time / total, cases[k::total]) for k in range(total)]
        else:
            pieces.append((time, cases))
    machines = [[0, []] for _ in range(total)]
    for time, cases in sorted(pieces, key=lambda piece: piece[0], reverse=True):
        machine = min(machines, key=lambda m: m[0])
        machine[0] += time
        machine[1] += cases
    return loader.suiteClass(machines[number - 1][1])


def type_audiogram_date(main, year, month, day):
    """The first step as an exam (spec #702, #703 mockup 5A), its date typed as on a report (the
    2026-11-14 walkthrough, mockup 12A)."""
    main.get_by_label("聽力檢查（醫院、診所、聽力所）").check()
    main.get_by_label("民國年").fill(year)
    main.get_by_label("月", exact=True).fill(month)
    main.get_by_label("日", exact=True).fill(day)


# The page's timed animations: not scroll-linked ones (ADR 0091: the glow's fade, #813, and the
# reading progress line, #814), which follow the scroll rather than the clock and never end; the
# line stays with reduced motion.
TIMED_ANIMATIONS = "document.getAnimations().filter(a => !(a.timeline instanceof ScrollTimeline))"


def wait_until(page, expression, arg=None, timeout=30_000, polling=None):
    """page.wait_for_function, polled from here: Playwright polls it in the page with eval, which
    the site's Content-Security-Policy refuses (security check 2026-11-19), so any wait not true
    at once failed. page.evaluate goes through the browser's debugging protocol, which the policy
    does not cover. polling: milliseconds between checks, else about a frame."""
    interval = polling if isinstance(polling, int | float) else 16
    deadline = time.monotonic() + timeout / 1000
    while not page.evaluate(expression, arg):
        if time.monotonic() > deadline:
            raise PlaywrightTimeoutError(f"still false after {timeout} ms: {expression}")
        page.wait_for_timeout(interval)


class SavesFailureArtifacts:
    """On failure, keep the screenshot and trace of that moment for debugging (CI uploads them)."""

    saved_context = None
    saved_count = 0

    @contextmanager
    def saving_artifacts(self):
        try:
            yield
        except BaseException:
            # Nested blocks see the same failure again; a context's trace can only stop once.
            if self.saved_context is not self.context:
                self.saved_context = self.context
                self.saved_count += 1
                # Named per test and browser context, so one failure never overwrites another.
                name = f"{'.'.join(self.id().split('.')[-2:])}-{self.saved_count}"
                ARTIFACTS.mkdir(exist_ok=True)
                self.page.screenshot(path=ARTIFACTS / f"{name}.png", full_page=True)
                self.context.tracing.stop(path=ARTIFACTS / f"{name}.zip")
            raise

    @contextmanager
    def subTest(self, *args, **params):
        # unittest records a failing subtest and carries on, so no outer block ever sees it.
        with super().subTest(*args, **params), self.saving_artifacts():
            yield

    def __getstate__(self):
        # --parallel pickles a failed subtest's test case to send it back, after the test has
        # ended, when Django no longer leaves out what cannot be pickled: the browser objects.
        state = super().__getstate__()
        browser = ("page", "context", "saved_context")
        return {key: value for key, value in state.items() if key not in browser}


AUDIOGRAM_FORWARD = re.compile("^下一步：標右耳$|換左耳$|確認存檔$")


def audiogram_step(page, live_server_url, step):
    """#199: the new-audiogram page opens on the date; walk on to step (2: 標右耳, 4: 確認存檔)."""
    page.goto(f"{live_server_url}/audiograms/new")
    if step > 1:
        type_audiogram_date(page.get_by_role("main"), "115", "9", "1")
    for _ in range(step - 1):
        page.get_by_role("main").get_by_role("button", name=AUDIOGRAM_FORWARD).click()


def signed_in_without_records(test, username):
    """Spec #655 (#673): the session cookie of a new account with no records, whose home is the
    空狀態首頁 a visitor saw before the two doors took its place."""
    client = Client()
    client.force_login(consented_user(username=username))
    return {
        "name": settings.SESSION_COOKIE_NAME,
        "value": client.cookies[settings.SESSION_COOKIE_NAME].value,
        "url": test.live_server_url,
    }


# #314: each questionnaire's summary row on the report (#471: each part's, the audiogram's too).
REPORT_FOLDS = "details.report-fold > summary"


def open_report_folds(page):
    """#314: opens every questionnaire's fold on the report."""
    for fold in page.get_by_role("main").locator(REPORT_FOLDS).all():
        fold.click()


def open_guide_folds(page):
    """#467 (H2): opens every 看更多 fold of a guide chapter, folded on arrival."""
    page.evaluate("document.querySelectorAll('[data-guide-fold]').forEach(d => d.open = true)")


# #780 (spec #774): my guide's audiogram numbers fold, shut on arrival.
AUDIOGRAM_NUMBERS = "details[data-audiogram-numbers]"


def open_audiogram_numbers(page):
    """#780: opens my guide's 看聽力圖數值與計算公式 fold where it is, without scrolling to it."""
    page.locator(AUDIOGRAM_NUMBERS).evaluate("fold => { fold.open = true; }")


class OnAPhone:
    """Finding things on a page and answering questions, shared by the main-flow routes."""

    # Text at 200%: 2 x the site's 112.5% base, as in SharedLayoutTest.
    DOUBLE_TEXT_SIZE = "225%"

    def main(self):
        return self.page.get_by_role("main")

    def click_mid_screen(self, locator, **options):
        """Clicks locator in the screen's middle. A plain click scrolls it only as far as the
        screen's foot, and that scroll brings up 回到頂端 or the tab bar there a frame later: on
        a slow CI they come between the press and the release, which lands on them, and the click
        is lost without an error (CI run 43984356597)."""
        locator.evaluate("el => el.scrollIntoView({ block: 'center', behavior: 'instant' })")
        locator.click(**options)

    def double_text(self, on=True):
        """Sets the page's text to 200%, or (on=False) back to its usual size. Not add_style_tag:
        it waits for the style's load event, which never fires without JavaScript."""
        self.page.locator("html").evaluate(
            "(html, [on, size]) => on ? html.style.setProperty('font-size', size, 'important')"
            " : html.style.removeProperty('font-size')",
            [on, self.DOUBLE_TEXT_SIZE],
        )

    def assert_fits_a_phone_at_double_text_size(self, where, width=320):
        # The page is width px wide. Wait for the stylesheet first: a click only waits until the
        # new page starts, and an unstyled page is wider than 320px (unsized SVG icons), which
        # failed CI at random.
        self.page.wait_for_load_state("load")
        self.double_text()
        scroll_width = self.page.evaluate("document.documentElement.scrollWidth")
        self.assertLessEqual(scroll_width, width, where)

    def question(self, number):
        """The one question on screen, checked to be the expected one."""
        group = self.page.get_by_role("group")
        expect(group).to_have_count(1)
        if number is not None:
            expect(group).to_contain_text(f"第 {number} 題，共 {QUESTION_COUNT} 題")
        return group

    def answer(self, label, number=None):
        self.question(number).get_by_label(label).check()

    def next(self):
        self.main().get_by_role("button", name="下一題").click()

    def answer_ioi_ha(self):
        """On IOI-HA's React page: no wearing step, and since ADR 0085 no norm basis box over
        item 1 (its fold says it)."""
        app = self.main().locator(".answer-app")
        expect(app.get_by_role("group")).to_contain_text("第 1 題，共 7 題")
        expect(app.locator(".answer-norm")).to_have_count(0)
        expect(app).not_to_contain_text("有沒有戴助聽器")
        for number in range(1, 8):
            group = app.get_by_role("group")
            expect(group).to_contain_text(f"第 {number} 題，共 7 題")
            group.get_by_role("radio").first.check()
            if number < 7:
                self.next()
        self.main().get_by_role("button", name="送出").click()
        expect(self.page).to_have_url(re.compile(r"/submission/\d+$"))


class NewUserScreeningTest(SavesFailureArtifacts, OnAPhone, StaticLiveServerTestCase):
    """Spec 4.1: one method per step, so a failure's traceback names the step."""

    fixtures = ("questions_fixture.json",)

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def setUp(self):
        self.context = self.browser.new_context(**self.playwright.devices["Pixel 7"])
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.page = self.context.new_page()
        self.addCleanup(self.context.close)

    def test_new_user_completes_hhie_s(self):
        with self.saving_artifacts():
            self.step1_open_register()
            self.step2_register()
            self.step3_choose_hhie_s()
            self.step4_answer_and_change_one()
            self.step5_submit()
            self.step6_history()
            self.step7_report_prints_without_site_chrome()

    def test_new_user_answers_ioi_ha_on_react_after_an_unaided_hhie_s(self):
        """#245: the unaided HHIE-S just answered is IOI-HA's norm basis, told on item 1."""
        with self.saving_artifacts():
            self.step1_open_register()
            self.step2_register()
            self.step3_choose_hhie_s()
            self.step4_answer_and_change_one()
            self.step5_submit()
            ioi_ha = Questionnaire.objects.get(code="ioi-ha")
            self.page.goto(f"{self.live_server_url}/questionnaire/{ioi_ha.pk}")
            self.answer_ioi_ha()
            basis = self.page.get_by_text("分組依據：", exact=False)
            expect(basis).to_contain_text("HHIE-S")
            expect(basis).to_contain_text("20 分")
            expect(self.main()).to_contain_text("低於常模")

    def test_show_password_with_javascript(self):
        """#155 (ticket #151): the 顯示 button shows the password, and hides it again."""
        with self.saving_artifacts():
            self.step1_open_register()
            password = self.page.get_by_label("密碼", exact=True)
            password.fill("Fake-pass-2468")
            toggle = self.main().locator('button.password-toggle[aria-controls="id_password1"]')
            expect(toggle).to_have_accessible_name("顯示密碼")
            toggle.click()
            expect(password).to_have_attribute("type", "text")
            expect(toggle).to_have_accessible_name("隱藏密碼")
            expect(toggle).to_have_text("隱藏")
            toggle.click()
            expect(password).to_have_attribute("type", "password")
            expect(toggle).to_have_accessible_name("顯示密碼")

    def test_first_visit_pages_fit_a_phone_at_double_text_size(self):
        """#155: home, register, consent, every wizard step and the answer page, 320px at 200%.

        The login page too, since its form moved onto a brand banner (2026-10-23).
        """
        self.context.close()
        self.context = self.browser.new_context(
            **{**self.playwright.devices["Pixel 7"], "viewport": {"width": 320, "height": 640}}
        )
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/login")
            self.assert_fits_a_phone_at_double_text_size("login")
            self.page.goto(self.live_server_url)
            self.assert_fits_a_phone_at_double_text_size("home")
            self.step1_open_register()
            self.assert_fits_a_phone_at_double_text_size("register")
            self.fill_register_form()
            self.main().get_by_role("button", name="註冊").click()
            self.assert_fits_a_phone_at_double_text_size("consent")
            self.main().get_by_role("button", name="我同意，開始篩檢", exact=True).click()
            expect(self.main().locator(".questionnaire-guide")).to_be_visible()
            self.assert_fits_a_phone_at_double_text_size("wizard concern")
            self.main().get_by_role("group", name="您最想了解什麼？").get_by_label(
                "聽不清楚對生活、心情的影響", exact=True
            ).check()
            self.main().get_by_role("button", name="下一步").click()
            self.assert_fits_a_phone_at_double_text_size("wizard age")
            self.main().get_by_role("group", name="您目前的實際年齡？").get_by_label(
                "65 歲以上", exact=True
            ).check()
            self.main().get_by_role("button", name="下一步").click()
            self.main().get_by_text("看其他問卷", exact=True).click()
            expect(self.main().locator("details a.link-card").first).to_be_visible()
            self.assert_fits_a_phone_at_double_text_size("wizard recommendation")
            self.main().get_by_role("link", name="開始作答").click()
            expect(self.page.get_by_role("group")).to_have_count(1)
            self.assert_fits_a_phone_at_double_text_size("answer hearing aid step")
            self.answer("沒戴")
            self.next()
            self.question(1)
            self.main().get_by_role("button", name="這份問卷在問什麼？").click()
            expect(self.page.locator("#answer-intro-text")).to_contain_text("本問卷的目的")
            self.assert_fits_a_phone_at_double_text_size("answer question 1, intro open")

    def test_adult_completes_hhia_s_with_keyboard(self):
        """Issue #78: real React flow, original labels, focus and saved results."""
        call_command("seed_questionnaires", verbosity=0)
        with self.saving_artifacts():
            self.step1_open_register()
            self.step2_register()
            self.choose_self()
            self.main().get_by_role("link", name=re.compile("HHIA-S")).click()
            self.answer("沒戴")
            self.next()
            for number in range(1, 11):
                group = self.question(number)
                expect(group.locator("legend")).to_be_focused()
                radio = group.get_by_role("radio", name="有時", exact=True)
                radio.focus()
                radio.press("Space")
                expect(radio).to_be_checked()
                if number < 10:
                    self.next()
            self.main().get_by_role("button", name="送出").click()
            expect(self.page.get_by_text("總分 20 分")).to_be_visible()
            expect(
                self.page.locator(".result-banner").get_by_text("輕度到中度影響", exact=True)
            ).to_be_visible()
            # Text-heavy pages tidy-up: said under the steps, outside the folded full advice.
            expect(self.main().locator(".source-note")).to_contain_text("不能判定聽損程度")
            expect(self.main().locator(".source-note")).to_be_visible()
            self.page.get_by_role("navigation", name="主要導覽").get_by_role(
                "link", name="紀錄"
            ).click()
            expect(self.main().locator("a.link-card:not(.action-card)")).to_contain_text("總分：20")

    def test_adult_completes_hhia_s_without_javascript(self):
        """Issue #78: the actual HTML fallback works when scripts never run."""
        call_command("seed_questionnaires", verbosity=0)
        self.context.close()
        self.context = self.browser.new_context(java_script_enabled=False)
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        self.step1_open_register()
        self.step2_register()
        self.choose_self()
        self.main().get_by_role("link", name=re.compile("HHIA-S")).click()
        self.page.get_by_role("group", name="這次填答時，您有沒有戴助聽器？").get_by_label(
            "沒戴", exact=True
        ).check()
        for number in range(1, 11):
            self.page.locator(f"#question-{number}").get_by_role(
                "radio", name="有時", exact=True
            ).check()
        self.main().get_by_role("button", name="送出").click()
        expect(self.page.get_by_text("總分 20 分")).to_be_visible()
        expect(
            self.page.locator(".result-banner").get_by_text("輕度到中度影響", exact=True)
        ).to_be_visible()

    def test_ssq12_scale_draft_and_average(self):
        """#79: range input, N/A, zero and draft restoration in a real browser."""
        call_command("seed_questionnaires", verbosity=0)
        with self.saving_artifacts():
            self.step1_open_register()
            self.step2_register()
            self.choose_self()
            self.main().get_by_role("link", name=re.compile("SSQ12-TW")).click()
            self.answer("沒戴")
            self.next()
            expect(self.main().get_by_text("未作答", exact=True)).to_be_visible()
            # #326 C5: nothing chosen on the scale, so 下一題 asks for a choice and stays.
            self.next()
            expect(self.main().get_by_role("alert")).to_have_text("請先選一個答案")
            expect(self.main().get_by_role("group").locator("legend")).to_be_focused()
            expect(self.main().get_by_role("group")).to_contain_text("第 1 題，共 12 題")
            self.main().get_by_role("group").get_by_label("不適用", exact=True).check()
            expect(self.main().get_by_role("alert")).to_have_count(0)
            self.next()
            slider = self.main().get_by_role("slider")
            slider.press("Home")
            expect(self.main().get_by_text("0 分", exact=True)).to_be_visible()
            self.page.reload()
            self.main().get_by_role("button", name="接著答").click()
            expect(self.main().get_by_text("0 分", exact=True)).to_be_visible()
            self.main().get_by_role("button", name="上一題").click()
            expect(
                self.main().get_by_role("group").get_by_label("不適用", exact=True)
            ).to_be_checked()
            # Replace the explicit N/A with 6, then all items 6 except the last (9).
            for number in range(1, 13):
                if number in (9, 11, 12):
                    label = {9: "0：混亂", 11: "0：不清晰", 12: "0：非常專心"}[number]
                    expect(self.main().get_by_text(label, exact=True)).to_be_visible()
                slider = self.main().get_by_role("slider")
                slider.press("Home")
                for _ in range(9 if number == 12 else 6):
                    slider.press("ArrowRight")
                if number < 12:
                    self.next()
            self.main().get_by_role("button", name="送出").click()
            expect(
                self.main().get_by_text("整體平均 6.3 分（滿分 10）", exact=True)
            ).to_be_visible()
            expect(self.main().get_by_text("聽力問題影響在哪裡", exact=False)).to_have_count(0)
            self.page.screenshot(path="/tmp/hearwell-ssq12-result.png", full_page=True)
            self.main().locator(".result-list").get_by_role("link", name="看紀錄").click()
            expect(self.main().locator("a.link-card:not(.action-card)")).to_contain_text(
                "整體平均：6.3"
            )
            expect(self.main().locator("#trend-chart")).to_have_count(0)
            # #83/#84: keep a comparison and follow it through owner/family/print.
            unaided = Submission.objects.get(questionnaire__code="ssq12-tw")
            aided = Submission.objects.create(
                user=unaided.user, questionnaire=unaided.questionnaire, wearing_hearing_aid=True
            )
            Answer.objects.bulk_create(
                Answer(submission=aided, question=q, score=8)
                for q in unaided.questionnaire.questions.all()
            )
            # #161: the comparison link only shows once both statuses exist; the page was
            # rendered before the aided record above, so reload to see it.
            self.page.reload()
            # #465 (the #464 mockup 1A): the entry waits in the 配戴狀態比較 fold.
            self.main().locator("summary", has_text="配戴狀態比較").click()
            self.main().get_by_role("link", name="比較戴與不戴助聽器", exact=True).click()
            self.page.locator(f'input[name="unaided"][value="{unaided.pk}"]').check()
            self.page.locator(f'input[name="aided"][value="{aided.pk}"]').check()
            self.main().get_by_role("button", name="查看比較", exact=True).focus()
            self.page.keyboard.press("Enter")
            expect(
                self.main().get_by_text("有戴比沒戴多 1.8 分（分數越高越好）", exact=True)
            ).to_be_visible()
            self.main().get_by_role("button", name="放進聽力報告", exact=True).focus()
            self.page.keyboard.press("Enter")
            expect(self.main().get_by_text("這一組已經在聽力報告裡", exact=True)).to_be_visible()
            call_command("seed_questionnaires", verbosity=0)
            for hhi in Questionnaire.objects.filter(code__in=("hhie-s", "hhia-s")):
                pair = []
                for wearing in (False, True):
                    record = Submission.objects.create(
                        user=unaided.user, questionnaire=hhi, wearing_hearing_aid=wearing
                    )
                    Answer.objects.bulk_create(
                        Answer(submission=record, question=q, score=2) for q in hhi.questions.all()
                    )
                    pair.append(record)
                self.page.goto(f"{self.live_server_url}/comparisons/{hhi.pk}")
                self.page.locator(f'input[name="unaided"][value="{pair[0].pk}"]').check()
                self.page.locator(f'input[name="aided"][value="{pair[1].pk}"]').check()
                self.main().get_by_role("button", name="查看比較", exact=True).click()
                self.main().get_by_role("button", name="放進聽力報告", exact=True).click()
                expect(
                    self.main().get_by_text("這一組已經在聽力報告裡", exact=True)
                ).to_be_visible()
            self.page.goto(f"{self.live_server_url}/report")
            expect(self.page.locator("#report-ssq12")).to_contain_text("整體平均：8.0")
            # #314: every questionnaire folded; open them all, so their contents must fit too.
            open_report_folds(self.page)
            self.page.set_viewport_size({"width": 320, "height": 800})
            self.page.locator("html").evaluate("el => el.style.fontSize = '24px'")
            self.page.locator("body").evaluate("el => el.style.fontFamily = 'monospace'")
            self.assertFalse(
                self.page.evaluate("document.documentElement.scrollWidth > window.innerWidth")
            )
            self.page.screenshot(path="/tmp/hearwell-adult-report-320.png", full_page=True)
            self.page.evaluate("window.dispatchEvent(new Event('beforeprint'))")
            self.page.emulate_media(media="print")
            for section in ("report-hhia-s", "report-hhie-s", "report-ssq12"):
                expect(self.page.locator(f"#{section} .report-answers ol")).to_be_visible()
            for section in (
                "report-difference",
                "report-comparison-hhia-s",
                "report-comparison-ssq12-tw",
            ):
                expect(self.page.locator(f"#{section}")).to_be_visible()
            self.page.emulate_media(media="screen")
            self.page.evaluate("window.dispatchEvent(new Event('afterprint'))")
            self.main().get_by_role("link", name="分享報告給家人", exact=True).click()
            self.main().get_by_role("button", name="產生分享連結", exact=True).click()
            expect(self.main().get_by_role("button", name="取消分享", exact=True)).to_be_visible()
            share = unaided.user.report_shares.get()
            with self.browser.new_context() as family_context:
                family_page = family_context.new_page()
                family_page.goto(f"{self.live_server_url}/shared/{share.token}/report")
                expect(family_page.locator("#report-comparison-ssq12-tw")).to_contain_text(
                    "+1.8 分"
                )
                expect(
                    family_page.get_by_role("link", name="更換或移除", exact=False)
                ).to_have_count(0)
                open_report_folds(family_page)
                family_page.set_viewport_size({"width": 320, "height": 800})
                family_page.locator("html").evaluate("el => el.style.fontSize = '24px'")
                # Wider glyphs reproduce the table's minimum-width overflow across platforms.
                family_page.locator("body").evaluate("el => el.style.fontFamily = 'monospace'")
                self.assertFalse(
                    family_page.evaluate("document.documentElement.scrollWidth > window.innerWidth")
                )
                for section in (
                    "report-difference",
                    "report-comparison-hhia-s",
                    "report-comparison-ssq12-tw",
                ):
                    expect(family_page.locator(f"#{section}")).to_be_visible()
                family_page.evaluate("window.dispatchEvent(new Event('beforeprint'))")
                family_page.emulate_media(media="print")
                for section in ("report-hhia-s", "report-hhie-s", "report-ssq12"):
                    expect(family_page.locator(f"#{section} .report-answers ol")).to_be_visible()

    def test_ssq12_without_javascript_keeps_explicit_na(self):
        call_command("seed_questionnaires", verbosity=0)
        self.context.close()
        self.context = self.browser.new_context(java_script_enabled=False)
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        self.step1_open_register()
        self.step2_register()
        self.choose_self()
        self.main().get_by_role("link", name=re.compile("SSQ12-TW")).click()
        self.page.get_by_role("group", name="這次填答時，您有沒有戴助聽器？").get_by_label(
            "沒戴", exact=True
        ).check()
        for number in range(1, 13):
            self.page.locator(f"#question-{number}").get_by_role(
                "radio", name="不適用" if number == 1 else "0", exact=True
            ).check()
        self.main().get_by_role("button", name="送出").click()
        expect(self.main().get_by_text("未計算：包含不適用題目", exact=True)).to_be_visible()

    def test_age_step_and_recommendation_without_javascript(self):
        """#80, #152: server-rendered selection preserves browser back and scales at 320px."""
        call_command("seed_questionnaires", verbosity=0)
        self.context.close()
        self.context = self.browser.new_context(
            java_script_enabled=False, viewport={"width": 320, "height": 800}
        )
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        self.step1_open_register()
        # #151: without JavaScript the 顯示 button could not work, so none shows.
        expect(self.main().get_by_role("button", name=re.compile("顯示"))).to_have_count(0)
        self.step2_register()
        # #345: the five answers are one named group (#339 acceptance 21).
        concern = self.main().get_by_role("group", name="您最想了解什麼？")
        expect(concern.get_by_role("radio")).to_have_count(5)
        hearing_aid_answer = concern.get_by_role("radio", name="助聽器戴得好不好", exact=True)
        hearing_aid_answer.check()
        self.main().get_by_role("button", name="下一步").click()
        # No birth year, and a life-impact questionnaire to catch up: the age comes second. Back
        # on step 1 the answer is still chosen (#339 acceptance 19).
        self.main().get_by_role("link", name="上一步").click()
        expect(hearing_aid_answer).to_be_checked()
        self.main().get_by_role("button", name="下一步").click()
        age_group = self.main().get_by_role("group", name="您目前的實際年齡？")
        age_group.get_by_role("radio", name="18–64 歲", exact=True).focus()
        self.page.keyboard.press("Space")
        self.main().get_by_role("button", name="下一步").click()
        # Wearing one with no unaided record: HHIA-S first, IOI-HA listed as also worth doing.
        recommended = self.main().locator("#recommended-title")
        expect(recommended).to_contain_text("HHIA-S")
        self.main().get_by_role("link", name=re.compile("IOI-HA")).click()
        # Answer page tidy-up: the topic is the title, the code is on the line under it.
        expect(self.page.get_by_role("heading", name="助聽器使用成效", exact=True)).to_be_visible()
        self.page.go_back()
        expect(recommended).to_contain_text("HHIA-S")
        self.page.locator("html").evaluate("element => element.style.fontSize = '200%'")
        self.assertLessEqual(self.page.evaluate("document.documentElement.scrollWidth"), 320)
        self.page.screenshot(path="/tmp/hearwell-recommendations-200.png", full_page=True)
        # #155: the wizard ends on the answer page, the server's form starting on 沒戴 (#154).
        self.main().get_by_role("link", name="開始作答").click()
        expect(self.page).to_have_url(re.compile(r"/questionnaire/\d+\?preselect=unaided$"))
        # The topic is the title; HHIA-S shares it with HHIE-S, so the code line tells them apart.
        title = self.page.get_by_role("heading", name="聽力對生活的影響", exact=True)
        expect(title).to_be_visible()
        expect(self.main().get_by_text(re.compile(r"^HHIA-S・共 \d+ 題"))).to_be_visible()
        hearing_aid = self.page.get_by_role("group", name="這次填答時，您有沒有戴助聽器？")
        expect(hearing_aid.get_by_label("沒戴", exact=True)).to_be_checked()
        expect(self.page.locator("#hearing-aid-hint")).to_have_text("請想沒戴助聽器時的情況來回答")
        self.assert_fits_a_phone_at_double_text_size("answer page without javascript")

    def test_family_guide_without_share_sheet(self):
        """Spec phase8_c1_family_guide.md acceptance 5: no share sheet, no 傳給家人; since spec
        #741 (the owner at acceptance) 複製網址 is the way, no address line to copy by hand."""
        with self.saving_artifacts():
            self.page.add_init_script("delete Navigator.prototype.share;")
            self.page.goto(f"{self.live_server_url}/family")
            expect(self.page.get_by_role("button", name="傳給家人")).to_be_hidden()
            expect(self.page.get_by_role("button", name="複製網址")).to_be_visible()
            expect(self.main().get_by_text("可以複製這個網址")).to_have_count(0)

    def test_family_guide_share_sheet(self):
        """Acceptance 6: the button hands this page's address and title to a stubbed share sheet."""
        with self.saving_artifacts():
            self.page.add_init_script(
                "navigator.share = (data) => { window.shared = data; return Promise.resolve(); };"
            )
            url = f"{self.live_server_url}/family"
            self.page.goto(url)
            self.page.get_by_role("button", name="傳給家人").click()
            shared = self.page.evaluate("window.shared")
            self.assertEqual(shared["url"], url)
            # The page's title, in family's words since spec #583 (#589).
            self.assertEqual(shared["title"], "家人聽力不好怎麼辦？給家屬的溝通與陪伴方法｜聽伴")  # noqa: RUF001

    def step1_open_register(self):
        # Spec #148 (ticket #150) had 開始篩檢 register first; since #499 (spec #492) a visitor
        # answers without an account (GuestHomeTest), so the register page with the list next.
        self.page.goto(f"{self.live_server_url}/register?next=/questionnaire_list")

    def assert_step_bar(self, done, total):
        segments = self.main().locator(".step-progress-bar > .step-progress-segment")
        expect(segments).to_have_count(total)
        expect(segments.and_(self.page.locator(".is-done"))).to_have_count(done)

    def step2_register(self):
        # #151: two numbered steps, register then consent.
        expect(self.main().locator(".step-progress-text")).to_have_text(
            "第 1 步／共 2 步：建立帳號"
        )
        self.assert_step_bar(1, 2)
        self.fill_register_form()
        self.main().get_by_role("button", name="註冊").click()
        # New accounts agree to the privacy notice first (spec phase7_consent_privacy.md).
        expect(self.main().locator(".step-progress-text")).to_have_text(
            "第 2 步／共 2 步：同意隱私權"
        )
        self.assert_step_bar(2, 2)
        self.main().get_by_role("button", name="我同意，開始篩檢", exact=True).click()
        # The avatar: a menu button, or without JavaScript a link to account settings.
        avatar = self.page.get_by_label(re.compile(r"^帳號(?:選單|設定)：e2e_user$")).filter(
            visible=True
        )
        expect(avatar).to_be_visible()
        expect(self.page).to_have_url(re.compile(r"/questionnaire_list\?from=consent$"))

    def fill_register_form(self):
        self.page.get_by_label("使用者名稱").fill("e2e_user")
        self.page.get_by_label("電子郵件").fill("e2e_user@example.com")
        self.page.get_by_label("密碼", exact=True).fill("Fake-pass-2468")
        # Exact: the "顯示密碼確認" toggle button (#151) also has 密碼確認 in its label.
        self.page.get_by_label("密碼確認", exact=True).fill("Fake-pass-2468")

    def choose_self(self):
        # #152: the wizard's way out to every questionnaire's card.
        self.main().get_by_role("link", name="自己選問卷").click()

    def step3_choose_hhie_s(self):
        # #345 wizard: what the user most wants to know, then the age (no birth year), then the
        # recommendation.
        guide = self.main().locator(".questionnaire-guide")
        steps = self.main().locator(".step-progress-text")
        # Coming from consent: the first screen says the account is done, so 第 1 步 is new.
        expect(guide).to_have_text("帳號建好了\N{FULLWIDTH EXCLAMATION MARK}接下來幫您找適合的問卷")
        expect(steps).to_have_text("第 1 步／共 3 步")
        self.assert_step_bar(1, 3)
        self.main().get_by_role("group", name="您最想了解什麼？").get_by_label(
            "聽不清楚對生活、心情的影響", exact=True
        ).check()
        self.main().get_by_role("button", name="下一步").click()
        expect(guide).to_have_count(0)
        expect(steps).to_have_text("第 2 步／共 3 步")
        self.assert_step_bar(2, 3)
        self.main().get_by_role("group", name="您目前的實際年齡？").get_by_label(
            "65 歲以上", exact=True
        ).check()
        self.main().get_by_role("button", name="下一步").click()
        expect(steps).to_have_text("第 3 步／共 3 步")
        self.assert_step_bar(3, 3)
        expect(self.main().get_by_role("heading", name="推薦您做這一份")).to_be_visible()
        expect(self.main().locator("#recommended-title")).to_contain_text("HHIE-S")
        # The card says no 為什麼推薦 since the owner's 2026-11-27 walkthrough.
        expect(self.main()).not_to_contain_text("為什麼推薦")
        # Only the hearing-aid answer has more worth doing.
        expect(self.main().get_by_role("heading", name="也可以做")).to_have_count(0)
        self.main().get_by_role("link", name="開始作答").click()
        # Unaided: no 沒戴 preselection (#154).
        expect(self.page).to_have_url(re.compile(r"/questionnaire/\d+$"))
        # React took over: only its hearing aid question shows, the Django form is hidden.
        hearing_aid = self.page.get_by_role("group", name="這次填答時，您有沒有戴助聽器？")
        expect(hearing_aid).to_be_visible()
        expect(self.page.get_by_role("group")).to_have_count(1)

    def step4_answer_and_change_one(self):
        app = self.main().locator(".answer-app")
        about = self.main().get_by_role("button", name="這份問卷在問什麼？")
        progress = self.main().locator(".answer-app .question-progress")
        # #463: the intro folds away from the hearing aid step on, until asked for; that step
        # has no question count.
        expect(app.get_by_text("本問卷的目的", exact=False)).to_have_count(0)
        # The autosave note went in the owner's 2026-11-27 walkthrough.
        expect(app).not_to_contain_text("答案會自動存在這支手機，中途離開也沒關係")
        expect(about).to_have_attribute("aria-expanded", "false")
        self.assert_step_bar(0, 0)
        self.answer("沒戴")
        self.next()
        expect(app.get_by_text("本問卷的目的", exact=False)).to_have_count(0)
        expect(about).to_have_attribute("aria-expanded", "false")
        self.assert_step_bar(0, QUESTION_COUNT)
        expect(progress).to_have_text("第 1 題，共 10 題")
        about.click()
        expect(about).to_have_attribute("aria-expanded", "true")
        expect(self.page.locator("#answer-intro-text")).to_contain_text("本問卷的目的")
        self.answer("常常", number=1)
        self.next()
        self.answer("有時", number=2)
        # Back to question 1: its first answer is still there; change it.
        self.main().get_by_role("button", name="上一題").click()
        expect(self.question(1).get_by_label("常常")).to_be_checked()
        self.answer("有時", number=1)
        self.next()
        expect(self.question(2).get_by_label("有時")).to_be_checked()
        for number in range(3, QUESTION_COUNT + 1):
            self.next()
            self.answer("有時", number=number)
            if number == 3:
                # #153 acceptance 1: 3 of 10 segments answered.
                self.assert_step_bar(3, QUESTION_COUNT)
                expect(progress).to_have_text("第 3 題，共 10 題")
        expect(progress).to_have_text("第 10 題，共 10 題")

    def step5_submit(self):
        self.main().get_by_role("button", name="送出").click()
        expect(self.page).to_have_url(re.compile(r"/submission/\d+$"))
        # Every answer 有時 (2 points) x 10, question 1 counted with its changed answer.
        expect(self.page.get_by_text("總分 20 分")).to_be_visible()
        # The banner only: the score bar below it repeats the level name (ticket #158).
        expect(
            self.page.locator(".result-banner").get_by_text("輕度到中度影響", exact=True)
        ).to_be_visible()
        # Spec #741's 實作中本人補充: just sent, the green line and 做完了; opened again, neither.
        saved = self.main().locator(".result-saved")
        expect(saved).to_have_text("做完了，已存到我的紀錄。")
        expect(self.main().locator(".bird-dialogue")).to_contain_text("辛苦了，看看結果")
        self.page.reload()
        expect(saved).to_have_count(0)
        expect(self.main().locator(".bird-dialogue")).to_contain_text("這是您這一次的結果")

    def step6_history(self):
        nav = self.page.get_by_role("navigation", name="主要導覽")
        nav.get_by_role("link", name="紀錄").click()
        # Each record is one card link (spec phase9_ui_refresh_1_shared.md 4.5).
        card = self.main().locator("a.link-card:not(.action-card)")
        expect(card).to_have_count(1)
        expect(card).to_contain_text("總分：20")
        # The record card only: the trend summary above it repeats the level text.
        expect(card.get_by_text("輕度到中度影響")).to_be_visible()
        # Opened from 我的紀錄, it is a result seen later.
        card.click()
        expect(self.main().locator(".bird-dialogue")).to_contain_text("這是您這一次的結果")
        expect(self.main().locator(".result-saved")).to_have_count(0)
        nav.get_by_role("link", name="紀錄").click()

    def step7_report_prints_without_site_chrome(self):
        # Spec phase8_c3_report.md acceptance 8: only a real browser applies the print styles.
        self.main().get_by_role("link", name="聽力報告").click()
        expect(self.page.get_by_role("heading", name="聽伴聽力報告")).to_be_visible()
        nav = self.page.get_by_role("navigation", name="主要導覽")
        print_button = self.page.get_by_role("button", name="列印或存成 PDF")
        header = self.page.locator(".site-header")
        footer = self.page.get_by_role("link", name="隱私權說明")
        for part in (nav, print_button, header, footer):
            expect(part).to_be_visible()
        self.page.emulate_media(media="print")
        for part in (nav, print_button, header, footer):
            expect(part).to_be_hidden()
        expect(self.page.get_by_role("heading", name="重點摘要")).to_be_visible()
        self.page.emulate_media(media="screen")


class AnswerIconsHintTest(SavesFailureArtifacts, OnAPhone, StaticLiveServerTestCase):
    """#329 (spec #326 A6, C5): the answer page's direction icons, and the hint when 下一題 or
    送出 is pressed with nothing chosen."""

    fixtures = ("questions_fixture.json",)

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def setUp(self):
        hhie_s = Questionnaire.objects.get(code="hhie-s")
        self.client.force_login(consented_user(username="answer_hint_e2e"))
        self.context = self.browser.new_context(**self.playwright.devices["Pixel 7"])
        self.context.add_cookies(
            [
                {
                    "name": settings.SESSION_COOKIE_NAME,
                    "value": self.client.cookies[settings.SESSION_COOKIE_NAME].value,
                    "url": self.live_server_url,
                }
            ]
        )
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.page = self.context.new_page()
        self.addCleanup(self.context.close)
        self.page.goto(f"{self.live_server_url}/questionnaire/{hhie_s.pk}")

    def assert_icon(self, name, side):
        """The button keeps its name; a drawn icon sits on that side of the words."""
        button = self.main().get_by_role("button", name=name, exact=True)
        icon = button.locator(f"svg:{side}-child")
        expect(icon).to_be_visible()
        expect(icon).to_have_attribute("aria-hidden", "true")
        self.assertGreater(icon.bounding_box()["width"], 10, name)
        return icon

    def arrow_points(self, icon):
        """Which way a drawn arrow points: the side its head's two wings sit on."""
        return icon.locator("path").evaluate(
            """path => {
                const length = path.getTotalLength();
                const box = path.getBBox();
                const middle = box.y + box.height / 2;
                const wings = [];
                for (let at = 0; at <= length; at += length / 200) {
                    const point = path.getPointAtLength(at);
                    // Only the head reaches far above and below the shaft.
                    if (Math.abs(point.y - middle) > box.height / 3) wings.push(point.x);
                }
                const x = wings.reduce((sum, value) => sum + value, 0) / wings.length;
                return x < box.x + box.width / 2 ? "left" : "right";
            }"""
        )

    def assert_asks_for_a_choice(self, number):
        expect(self.main().get_by_role("alert")).to_have_text("請先選一個答案")
        expect(self.question(number).locator("legend")).to_be_focused()

    def test_icons_and_the_choose_first_hint(self):
        with self.saving_artifacts():
            # Nothing chosen: 下一題 is not greyed out; pressing it says what is missing.
            expect(self.main().get_by_role("button", name="下一題")).to_be_enabled()
            self.assertEqual(self.arrow_points(self.assert_icon("下一題", "last")), "right")
            self.next()
            self.assert_asks_for_a_choice(None)
            expect(self.main().get_by_role("group")).to_contain_text("有沒有戴助聽器")
            self.answer("沒戴")
            expect(self.main().get_by_role("alert")).to_have_count(0)
            self.next()
            self.assertEqual(self.arrow_points(self.assert_icon("上一題", "first")), "left")
            for number in range(1, QUESTION_COUNT):
                self.answer("有時", number)
                self.next()
            self.assert_icon("送出", "first")
            self.main().get_by_role("button", name="送出").click()
            self.assert_asks_for_a_choice(QUESTION_COUNT)
            self.assert_fits_a_phone_at_double_text_size("answer page hint", width=412)
            self.answer("有時", QUESTION_COUNT)
            expect(self.main().get_by_role("alert")).to_have_count(0)
            self.main().get_by_role("button", name="送出").click()
            expect(self.page).to_have_url(re.compile(r"/submission/\d+$"))


class SentMomentTest(SavesFailureArtifacts, OnAPhone, StaticLiveServerTestCase):
    """#330 (spec #326 B1): sending the answers shows a green ✓ 已送出, says 已送出, and only
    then opens the result page."""

    fixtures = ("questions_fixture.json",)

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def setUp(self):
        self.hhie_s = Questionnaire.objects.get(code="hhie-s")
        self.client.force_login(consented_user(username="sent_moment_e2e"))
        self.context = self.browser.new_context(**self.playwright.devices["Pixel 7"])
        self.context.add_cookies(
            [
                {
                    "name": settings.SESSION_COOKIE_NAME,
                    "value": self.client.cookies[settings.SESSION_COOKIE_NAME].value,
                    "url": self.live_server_url,
                }
            ]
        )
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.page = self.context.new_page()
        self.addCleanup(self.context.close)

    def test_answering_shows_sent_then_opens_the_result(self):
        with self.saving_artifacts():
            answer_page = f"{self.live_server_url}/questionnaire/{self.hhie_s.pk}"
            self.page.goto(answer_page)
            self.answer("沒戴")
            self.next()
            for number in range(1, QUESTION_COUNT + 1):
                self.answer("有時", number)
                if number < QUESTION_COUNT:
                    self.next()
            self.main().get_by_role("button", name="送出").click()
            sent = self.main().get_by_role("button", name="已送出")
            expect(sent).to_be_visible()
            # The success green (--color-normal, ADR 0007), white words.
            expect(sent).to_have_css("background-color", "rgb(20, 87, 60)")
            expect(sent).to_have_css("color", "rgb(255, 255, 255)")
            expect(self.main().locator(".answer-app").get_by_role("status")).to_have_text("已送出")
            self.assertEqual(self.page.url, answer_page)
            expect(self.page).to_have_url(re.compile(r"/submission/\d+$"))
            submission = Submission.objects.get(user__username="sent_moment_e2e")
            self.assertEqual(self.page.url, f"{self.live_server_url}/submission/{submission.pk}")


class ProgressSavedTest(SavesFailureArtifacts, OnAPhone, StaticLiveServerTestCase):
    """#331 (spec #326 B4, C3, C4, ADR 0028): on the answer page the segment a choice just answered
    fills, another question's text fades in, and ✓ 已儲存 shows when the draft was kept."""

    fixtures = ("questions_fixture.json",)
    BLUE = "rgb(0, 102, 204)"  # --color-primary
    SAVED = "✓ 已儲存"
    ANIMATIONS = """el => el.getAnimations({subtree: true})
        .map(a => [a.animationName, a.effect.getTiming().duration])"""
    # The progress line's size and where the choices start below it, whatever the scroll.
    LAYOUT = """line => {
        const box = line.getBoundingClientRect();
        const choices = line.closest("fieldset").querySelector(".choice-group");
        return [box.width, box.height, choices.getBoundingClientRect().top - box.top];
    }"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def setUp(self):
        self.client.force_login(consented_user(username="progress_saved_e2e"))
        self.cookie = {
            "name": settings.SESSION_COOKIE_NAME,
            "value": self.client.cookies[settings.SESSION_COOKIE_NAME].value,
            "url": self.live_server_url,
        }

    def open(self, reduced_motion="no-preference", refuse_storage=False):
        """Question 1 of HHIE-S, reached from the hearing aid question."""
        self.context = self.browser.new_context(
            **self.playwright.devices["Pixel 7"], reduced_motion=reduced_motion
        )
        self.context.add_cookies([self.cookie])
        if refuse_storage:
            self.context.add_init_script(
                "Storage.prototype.setItem = () => {"
                " throw new DOMException('denied', 'SecurityError'); };"
            )
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.page = self.context.new_page()
        self.addCleanup(self.context.close)
        hhie_s = Questionnaire.objects.get(code="hhie-s")
        self.page.goto(f"{self.live_server_url}/questionnaire/{hhie_s.pk}")
        self.answer("沒戴")
        self.next()
        self.question(1)

    def bar(self):
        return self.main().locator(".step-progress-bar")

    def segment(self, number):
        return self.bar().locator(".step-progress-segment").nth(number - 1)

    def question_text(self):
        return self.main().get_by_role("group").locator("legend > span:last-child")

    def back(self, number):
        self.main().get_by_role("button", name="上一題").click()
        self.question(number)

    def assert_on_question(self, number, faded):
        """Focus on the question as before; its text faded in (0.35 s) or is simply there."""
        expect(self.question(number).locator("legend")).to_be_focused()
        expect(self.question_text()).to_have_text(re.compile(r"\S"))
        animations = [["question-fade", 350]] if faded else []
        self.assertEqual(self.question_text().evaluate(self.ANIMATIONS), animations)

    def assert_fills(self, number):
        """Only that segment fills, over 0.35 s; with number None, nothing on the bar moves."""
        fill = [["progress-fill", 350]]
        self.assertEqual(self.bar().evaluate(self.ANIMATIONS), fill if number else [])
        if number:
            self.assertEqual(self.segment(number).evaluate(self.ANIMATIONS), fill)

    # #326 acceptance 12 and 13: answering fills only the new segment, going back fills nothing;
    # each question shown after moving fades in, with focus on it.
    def test_new_segment_fills_and_another_question_fades_in(self):
        self.open()
        with self.saving_artifacts():
            self.assert_on_question(1, faded=True)
            self.assert_fills(None)
            self.answer("有時", 1)
            self.assert_fills(1)
            self.next()
            self.assert_on_question(2, faded=True)
            self.assert_fills(None)
            expect(self.segment(1)).to_have_css("background-color", self.BLUE)
            self.answer("有時", 2)
            self.assert_fills(2)
            self.back(1)
            self.assert_on_question(1, faded=True)
            self.assert_fills(None)
            # Changing an answer fills nothing: the segment already was answered.
            self.answer("常常", 1)
            self.assert_fills(None)

    # #326 acceptance 23: with reduced motion nothing fills or fades; it is simply there.
    def test_reduced_motion_neither_fills_nor_fades(self):
        self.open(reduced_motion="reduce")
        with self.saving_artifacts():
            self.assert_on_question(1, faded=False)
            expect(self.question_text()).to_have_css("opacity", "1")
            self.answer("有時", 1)
            self.assert_fills(None)
            expect(self.segment(1)).to_have_css("background-color", self.BLUE)
            self.next()
            self.assert_on_question(2, faded=False)

    # #326 acceptance 9: ✓ 已儲存 shows beside the progress for about 1.5 s once the draft was
    # kept, without moving anything, at the usual and at double text size; not read aloud; the
    # footer's autosave note stays.
    def test_saved_shows_beside_the_progress_for_a_moment(self):
        self.open()
        with self.saving_artifacts():
            for number, double in ((1, False), (2, True)):
                with self.subTest(double_text_size=double):
                    if double:
                        self.page.locator("html").evaluate(
                            "html => html.style.setProperty('font-size', '225%', 'important')"
                        )
                    line = self.main().locator(".question-progress-line")
                    before = line.evaluate(self.LAYOUT)
                    self.answer("有時", number)
                    saved = line.get_by_text(self.SAVED)
                    expect(saved).to_be_visible()
                    self.assertEqual(line.evaluate(self.LAYOUT), before)
                    expect(self.question(number)).not_to_have_accessible_name(re.compile("已儲存"))
                    expect(saved).to_have_count(0, timeout=2500)
                    self.assertEqual(line.evaluate(self.LAYOUT), before)
                    # The autosave note went in the owner's 2026-11-27 walkthrough.
                    expect(self.main()).not_to_contain_text(
                        "答案會自動存在這支手機，中途離開也沒關係。"
                    )
                    self.next()

    # #326 acceptance 9: storage refused (private mode, blocked): the answer counts, no 已儲存.
    def test_no_saved_when_the_draft_cannot_be_kept(self):
        self.open(refuse_storage=True)
        with self.saving_artifacts():
            self.answer("有時", 1)
            self.assert_fills(1)
            self.page.wait_for_timeout(500)
            expect(self.main().get_by_text(self.SAVED)).to_have_count(0)


class CopyPasswordRegisterFeedbackTest(SavesFailureArtifacts, OnAPhone, StaticLiveServerTestCase):
    """#332 (spec #326 B3, D5, D6): copy, show-password and register field feedback."""

    GREEN = "rgb(20, 87, 60)"  # --color-normal, the site's success green
    SLASH = "M3 3l18 18"  # the line across the 隱藏 eye

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def open(self, width=412, height=900, signed_in=False):
        self.context = self.browser.new_context(viewport={"width": width, "height": height})
        if signed_in:
            user = consented_user(username="feedback_e2e")
            ReportShare.objects.create(user=user)
            self.client.force_login(user)
            self.context.add_cookies(
                [
                    {
                        "name": settings.SESSION_COOKIE_NAME,
                        "value": self.client.cookies[settings.SESSION_COOKIE_NAME].value,
                        "url": self.live_server_url,
                    }
                ]
            )
            self.context.grant_permissions(
                ["clipboard-read", "clipboard-write"], origin=self.live_server_url
            )
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.page = self.context.new_page()
        self.addCleanup(self.context.close)

    # Spec #326 acceptance 8 (B3); every press saying it again is in copy-link.test.js.
    def test_copy_button_turns_green_with_a_tick_then_back(self):
        self.open(signed_in=True)
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/share")
            button = self.main().locator("#copy-link")
            expect(button).to_have_accessible_name("複製連結")
            expect(button).not_to_have_css("background-color", self.GREEN)
            button.click()
            expect(button).to_have_accessible_name("已複製")
            expect(button).to_have_text("已複製")
            expect(button.locator("svg")).to_be_visible()
            expect(button).to_have_css("background-color", self.GREEN)
            expect(button).to_have_css("color", "rgb(255, 255, 255)")
            # The words under the button are for screen readers only now.
            status = self.page.locator("#copy-status")
            expect(status).to_have_text("已複製")
            self.assertLessEqual(status.bounding_box()["width"], 1)
            expect(button).to_have_accessible_name("複製連結", timeout=3000)
            expect(button.locator("svg")).to_have_count(0)
            expect(button).not_to_have_css("background-color", self.GREEN)

    # Spec #326 acceptance 18 (D5).
    def test_show_password_has_an_open_then_a_slashed_eye(self):
        for page in ("login", "register"):
            with self.subTest(page=page):
                self.open()
                self.page.goto(f"{self.live_server_url}/{page}")
                toggle = self.main().locator("button.password-toggle").first
                eye = toggle.locator("svg")
                expect(eye).to_be_visible()
                name = toggle.get_attribute("aria-label")
                self.assertTrue(name.startswith("顯示"), name)
                self.assertNotIn(self.SLASH, eye.inner_html())
                # The eye sits on the words' line, about the words' size.
                size = float(toggle.evaluate("b => getComputedStyle(b).fontSize")[:-2])
                self.assertLessEqual(eye.bounding_box()["height"], 1.5 * size)
                toggle.click()
                expect(toggle).to_have_text("隱藏")
                expect(toggle).to_have_accessible_name(name.replace("顯示", "隱藏", 1))
                self.assertIn(self.SLASH, eye.inner_html())
                toggle.click()
                expect(toggle).to_have_text("顯示")
                expect(toggle).to_have_accessible_name(name)
                self.assertNotIn(self.SLASH, eye.inner_html())

    # #741 acceptance bug (2026-11-21): 顯示 sat by the 密碼 label, so Tab from 使用者名稱 went to
    # it before the password box.
    def test_tab_goes_to_the_password_then_its_show_button(self):
        self.open(width=390)
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/login")
            password = self.main().get_by_label("密碼", exact=True)
            toggle = self.main().get_by_role("button", name="顯示密碼")
            self.main().get_by_label("使用者名稱").focus()
            self.page.keyboard.press("Tab")
            expect(password).to_be_focused()
            self.page.keyboard.press("Tab")
            expect(toggle).to_be_focused()
            # Where it fits, at the right end of the box's row; seen where it is in the order.
            box, button = password.bounding_box(), toggle.bounding_box()
            self.assertGreaterEqual(button["x"], box["x"] + box["width"])
            self.assertLess(abs(button["y"] - box["y"]), box["height"])
            self.assertGreaterEqual(button["height"], 44)
            # At 200% text on a 320px phone it wraps under the box, never ahead of it.
            self.page.set_viewport_size({"width": 320, "height": 640})
            self.double_text()
            box, button = password.bounding_box(), toggle.bounding_box()
            self.assertGreaterEqual(button["y"], box["y"] + box["height"])
            self.assertGreaterEqual(button["height"], 44)

    TICK = "M5 12.5l4.5 4.5L19 7.5"  # the tick's path, drawn in the field

    def tick(self, field):
        """The tick drawn in the field, or None: its picture, size and room, in px."""
        drawn = field.evaluate(
            """input => {
                const style = getComputedStyle(input);
                return {
                    image: style.backgroundImage,
                    size: parseFloat(style.backgroundSize),
                    position: style.backgroundPosition,
                    room: parseFloat(style.paddingRight),
                    height: input.clientHeight,
                };
            }"""
        )
        return drawn if self.TICK in drawn["image"] else None

    def assert_tick_inside(self, field, label):
        """The field shows the green tick at its right end, in room the typing never reaches."""
        tick = self.tick(field)
        self.assertIsNotNone(tick, label)
        self.assertIn("%2314573c", tick["image"], label)  # --color-normal, the success green
        # Centred down the field, its right side this far in from the field's right edge.
        gap = re.fullmatch(r"calc\(100% - ([\d.]+)px\) 50%", tick["position"])
        self.assertIsNotNone(gap, tick["position"])
        self.assertLessEqual(tick["size"] + float(gap.group(1)), tick["room"], label)
        self.assertLessEqual(tick["size"], tick["height"], label)

    # Spec #326 acceptance 19 (D6); the year rule's edges are in register-checks.test.js.
    def test_register_ticks_birth_year_and_confirmation_but_not_password(self):
        for width, size in ((412, None), (320, "225%")):
            with self.subTest(width=width, text_size=size):
                self.open(width=width, height=640)
                self.page.goto(f"{self.live_server_url}/register")
                self.page.wait_for_load_state("load")
                if size:
                    self.page.locator("html").evaluate(
                        f"html => html.style.setProperty('font-size', '{size}', 'important')"
                    )
                year = self.page.get_by_label("出生年（選填）", exact=True)
                password = self.page.get_by_label("密碼", exact=True)
                confirmation = self.page.get_by_label("密碼確認", exact=True)
                for field in (year, password, confirmation):
                    self.assertIsNone(self.tick(field))
                year.fill("200")
                self.assertIsNone(self.tick(year))
                year.fill("44")
                # The room for the tick must not squeeze out the typing at double text size:
                # a field with no room left takes no typing at all.
                expect(year).to_have_value("44")
                self.assert_tick_inside(year, "出生年")
                expect(self.main().get_by_role("status").filter(has_text="格式正確")).to_have_count(
                    1
                )
                year.fill("")
                self.assertIsNone(self.tick(year))
                password.fill("Fake-pass-2468")
                confirmation.fill("Fake-pass-246")
                self.assertIsNone(self.tick(confirmation))
                confirmation.fill("Fake-pass-2468")
                self.assert_tick_inside(confirmation, "密碼確認")
                expect(
                    self.main().get_by_role("status").filter(has_text="兩次密碼相同")
                ).to_have_count(1)
                # 密碼 itself never gets one.
                self.assertIsNone(self.tick(password))
                year.fill("44")
                if size:
                    self.assert_fits_a_phone_at_double_text_size("register with ticks", width)

    COUNT_GREY = "rgb(74, 84, 96)"  # --color-muted
    COUNT_GREEN = "rgb(20, 87, 60)"  # --color-normal, the success green

    # Readability batch 3 (the owner's C1 B): how many characters 密碼 has, and how many are
    # still missing, under it; green with a tick from 8. The 設新密碼 page uses the same include
    # and script (test_password_reset); its counting rules are in password-count.test.js.
    def test_register_counts_the_passwords_characters(self):
        for width, size in ((390, None), (320, "225%")):
            with self.subTest(width=width, text_size=size):
                self.open(width=width, height=640)
                count = self.page.locator(".password-count")
                self.page.goto(f"{self.live_server_url}/register")
                self.page.wait_for_load_state("load")
                if size:
                    self.page.locator("html").evaluate(
                        f"html => html.style.setProperty('font-size', '{size}', 'important')"
                    )
                password = self.page.get_by_label("密碼", exact=True)
                expect(count).to_be_hidden()
                password.fill("Fake-")
                expect(count).to_have_text("已經輸入 5 個字，還差 3 個")
                colour = count.evaluate("el => getComputedStyle(el).color")
                self.assertEqual(colour, self.COUNT_GREY)
                # Right under the field, over the rules. Measured in one go: typing scrolls the
                # field into view, smoothly once the fonts are in, and boxes taken one by one
                # can each catch the page at a different point of that scroll.
                field, line, rules = self.page.evaluate(
                    """() => ["#id_password1", ".password-count", "#id_password1_helptext"]
                        .map((s) => document.querySelector(s).getBoundingClientRect())
                        .map((r) => ({ top: r.top, bottom: r.bottom }))"""
                )
                self.assertGreaterEqual(line["top"], field["bottom"])
                self.assertLessEqual(line["bottom"], rules["top"])
                password.fill("Fake-pas")
                expect(count).to_have_text("✓ 已經輸入 8 個字")
                colour = count.evaluate("el => getComputedStyle(el).color")
                self.assertEqual(colour, self.COUNT_GREEN)
                # Screen readers hear it once typing pauses.
                expect(self.page.locator(".password-count-status")).to_have_text(
                    "✓ 已經輸入 8 個字"
                )
                if size:
                    self.assert_fits_a_phone_at_double_text_size("register with a count", width)

    RED_BG = "rgb(254, 236, 231)"  # --color-severe-bg, the wrong field's fill

    # Owner's call (2026-10-24, #326 self-review): the tick takes the server's red frame and
    # words for that field away with it; going wrong again does not bring them back.
    def test_register_tick_takes_the_servers_red_frame_away(self):
        self.open()
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/register")
            self.page.get_by_label("使用者名稱").fill("tick_e2e")
            self.page.get_by_label("電子郵件").fill("tick_e2e@example.com")
            self.page.get_by_label("密碼", exact=True).fill("Fake-pass-2468")
            self.page.get_by_label("密碼確認", exact=True).fill("Fake-pass-246")
            self.page.get_by_label("出生年（選填）", exact=True).fill("200")
            self.main().get_by_role("button", name="註冊", exact=True).click()
            self.page.wait_for_load_state("load")
            fields = (
                (self.page.get_by_label("出生年（選填）", exact=True), "44", "200"),
                (self.page.get_by_label("密碼確認", exact=True), "Fake-pass-2468", "x"),
            )
            for field, _, _ in fields:
                expect(field).to_have_attribute("aria-invalid", "true")
                expect(field).to_have_css("background-color", self.RED_BG)
                field_id = field.get_attribute("id")
                expect(self.page.locator(f"#{field_id}_error")).to_be_visible()
            self.page.get_by_label("密碼", exact=True).fill("Fake-pass-2468")
            for field, right, wrong in fields:
                field_id = field.get_attribute("id")
                field.fill(right)
                expect(field).not_to_have_attribute("aria-invalid", "true")
                expect(field).not_to_have_css("background-color", self.RED_BG)
                expect(self.page.locator(f"#{field_id}_error")).to_have_count(0)
                self.assertIsNotNone(self.tick(field), field_id)
                field.fill(wrong)
                expect(field).not_to_have_attribute("aria-invalid", "true")
                expect(self.page.locator(f"#{field_id}_error")).to_have_count(0)

    def send_register(self, password, confirmation):
        self.page.goto(f"{self.live_server_url}/register")
        self.page.get_by_label("使用者名稱").fill("weak_e2e")
        self.page.get_by_label("電子郵件").fill("weak_e2e@example.com")
        self.page.get_by_label("密碼", exact=True).fill(password)
        self.page.get_by_label("密碼確認", exact=True).fill(confirmation)
        self.main().get_by_role("button", name="註冊", exact=True).click()
        self.page.wait_for_load_state("load")

    # Owner's call (2026-10-24): the tick on 密碼確認 answers only 「兩次密碼不一致」; what the
    # server said about the password itself stays, red frame and all.
    def test_confirmation_tick_keeps_the_servers_word_on_a_weak_password(self):
        self.open()
        with self.saving_artifacts():
            confirmation = self.page.get_by_label("密碼確認", exact=True)
            errors = self.page.locator("#id_password2_error .field-error")
            # A weak password typed twice differently: the server only says they differ.
            self.send_register("12345678", "1234567")
            expect(errors).to_have_count(1)
            expect(errors).to_have_attribute("data-code", "password_mismatch")
            self.page.get_by_label("密碼", exact=True).fill("12345678")
            confirmation.fill("12345678")
            self.assertIsNotNone(self.tick(confirmation))
            expect(errors).to_have_count(0)
            expect(confirmation).not_to_have_attribute("aria-invalid", "true")
            expect(confirmation).not_to_have_css("background-color", self.RED_BG)
            # The same weak password twice: the server's words are about the password itself.
            self.send_register("12345678", "12345678")
            said = errors.all_inner_texts()
            self.assertGreaterEqual(len(said), 1)
            self.page.get_by_label("密碼", exact=True).fill("12345678")
            confirmation.fill("12345678")
            self.assertIsNotNone(self.tick(confirmation))
            expect(errors).to_have_text(said)
            expect(confirmation).to_have_attribute("aria-invalid", "true")
            expect(confirmation).to_have_css("background-color", self.RED_BG)
            expect(confirmation).to_have_attribute(
                "aria-describedby", re.compile(r"\bid_password2_error\b")
            )


class ReturningUserRetestTest(SavesFailureArtifacts, OnAPhone, StaticLiveServerTestCase):
    """#163: a returning user whose last HHIE-S is over 6 months old takes it again."""

    fixtures = ("questions_fixture.json",)
    TAIPEI = ZoneInfo("Asia/Taipei")
    HHIE_CARD = "第 1 張，共 3 張：聽力對生活的影響（HHIE-S）"
    REMINDER = "距離上次的生活影響評估已經滿 6 個月，建議再做一次追蹤。"
    RETEST_BUTTON = "再做一次（大約 3 分鐘）"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def setUp(self):
        # 200 days ago is past 6 months whatever today is. Unaided, like the retest below, so
        # 我的紀錄 compares the two (the comparison only pairs records worn the same way).
        user = consented_user(username="returning_e2e")
        self.hhie_s = Questionnaire.objects.get(code="hhie-s")
        old = Submission.objects.create(
            user=user, questionnaire=self.hhie_s, wearing_hearing_aid=False
        )
        Answer.objects.bulk_create(
            Answer(submission=old, question=question, score=4)
            for question in self.hhie_s.questions.all()
        )
        old_moment = datetime.now(self.TAIPEI) - timedelta(days=200)
        Submission.objects.filter(pk=old.pk).update(created_at=old_moment)
        self.old_date = f"{old_moment:%Y/%m/%d}"
        self.client.force_login(user)
        self.cookie = {
            "name": settings.SESSION_COOKIE_NAME,
            "value": self.client.cookies[settings.SESSION_COOKIE_NAME].value,
            "url": self.live_server_url,
        }

    def open(self, **device):
        self.context = self.browser.new_context(**{**self.playwright.devices["Pixel 7"], **device})
        self.context.add_cookies([self.cookie])
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.page = self.context.new_page()
        self.addCleanup(self.context.close)

    def test_returning_user_retests_hhie_s(self):
        self.open()
        with self.saving_artifacts():
            self.step1_history_shows_the_reminder()
            self.step2_home_shows_the_reminder()
            self.step3_retest()
            self.step4_result_steps_and_gauge()
            self.step5_home_shows_the_next_date()
            self.step6_history_compares_with_last_time()

    def test_home_and_result_fit_a_phone_at_double_text_size(self):
        """#163 acceptance 3: the returning user's home before and after, and the result."""
        self.open(viewport={"width": 320, "height": 640})
        with self.saving_artifacts():
            self.page.goto(self.live_server_url)
            self.assert_fits_a_phone_at_double_text_size("home, retest due")
            self.page.goto(self.live_server_url)
            self.step3_retest()
            self.assert_fits_a_phone_at_double_text_size("result")
            self.page.goto(self.live_server_url)
            expect(self.main().locator(".journey-tiles")).to_contain_text("離下次篩檢")
            self.assert_fits_a_phone_at_double_text_size("home, next date")

    def test_screening_tab_shows_the_catalogue_with_last_dates(self):
        """#346 (#339 acceptance 1, 2, 8, 22): 問卷 (篩檢 before #748) opens the catalogue."""
        call_command("seed_questionnaires", verbosity=0)
        self.open(viewport={"width": 320, "height": 640})
        with self.saving_artifacts():
            self.page.goto(self.live_server_url)
            nav = self.page.get_by_role("navigation", name="主要導覽")
            nav.get_by_role("link", name="問卷").click()
            expect(nav.locator('a[aria-current="page"]')).to_have_text("問卷")
            expect(self.main().get_by_role("group", name="您最想了解什麼？")).to_have_count(0)
            # The six questionnaires in the walkthrough's three groups, 幫我選 above them.
            cards = self.main().locator('a.questionnaire-card[href^="/questionnaire/"]')
            expect(cards).to_have_count(6)
            expect(cards.first).to_contain_text("HHIE-S")
            # #463: count, minutes and 上次 in one grey line, 上次 and its date kept together.
            last = cards.locator(".inline-block", has_text="上次")
            expect(last).to_have_count(1)
            # #649: then the last result, every answer 4 (40 points).
            expect(cards.first.locator(".inline-block")).to_have_text(
                f"上次 {self.old_date}・顯著影響"
            )
            # #347, #753: the retest is due, so HHIE-S is the first stacked card, and still a
            # card below.
            recommended = self.main().get_by_role("group", name=self.HHIE_CARD)
            expect(recommended).to_contain_text("推薦您做這一份")
            # It no longer says why (the owner's 2026-11-27 walkthrough).
            expect(recommended).not_to_contain_text(self.REMINDER)
            self.assert_fits_a_phone_at_double_text_size("catalogue")
            tag = cards.first.locator(".inline-block")
            self.assertEqual(tag.evaluate("e => e.getClientRects().length"), 1)
            self.assertLessEqual(tag.evaluate("e => e.getBoundingClientRect().right"), 320)
            self.main().get_by_role("link", name="幫我選").click()
            expect(self.main().get_by_role("group", name="您最想了解什麼？")).to_be_visible()
            self.main().get_by_role("link", name="上一步").click()
            expect(self.page).to_have_url(f"{self.live_server_url}/questionnaire_list")
            expect(cards).to_have_count(6)

    def test_both_recommended_life_impact_questionnaires_fit_a_phone(self):
        """#347 (#339 acceptance 5, 22): only THI and no birth year, so HHIE-S and HHIA-S are
        both recommended, the first two stacked cards (#753), no longer saying their ages (the
        owner's 2026-11-27 walkthrough); 320px at 200% text."""
        call_command("seed_questionnaires", verbosity=0)
        user = consented_user(username="thi_only_e2e")
        Submission.objects.create(user=user, questionnaire=Questionnaire.objects.get(code="thi"))
        self.client.force_login(user)
        self.cookie["value"] = self.client.cookies[settings.SESSION_COOKIE_NAME].value
        self.open(viewport={"width": 320, "height": 640})
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/questionnaire_list")
            stack = self.main().get_by_role("region", name="問卷卡片")
            expect(self.main().locator(".btn-primary")).to_have_count(0)
            self.assert_fits_a_phone_at_double_text_size("catalogue, both recommended")
            for place, code, ages in (
                (1, "HHIE-S", "適合 65 歲以上的長輩。"),
                (2, "HHIA-S", "適合 18–64 歲成人"),
            ):
                card = stack.get_by_role("group", name=re.compile(rf"^第 {place} 張"))
                expect(card).to_contain_text(code)
                expect(card).to_contain_text("推薦您做這一份")
                # Whom it suits went in the owner's 2026-11-27 walkthrough.
                expect(card).not_to_contain_text(ages)
                content_width, box_width = card.evaluate("e => [e.scrollWidth, e.clientWidth]")
                self.assertLessEqual(content_width, box_width, code)
                stack.get_by_role("button", name="下一張").click()

    def stack_card(self, place):
        # The front stacked card, checked to be the one at this place of three (#753).
        expect(self.main().locator(".card-stack-position")).to_have_text(
            re.compile(rf"^第 {place} 張，共 3 張")
        )
        card = self.main().get_by_role("group", name=re.compile(rf"^第 {place} 張，共 3 張："))
        expect(card).to_be_visible()
        return card

    def drag_front_card(self, dx):
        box = self.main().locator('.card-stack-card[data-offset="0"]').bounding_box()
        x, y = box["x"] + box["width"] * 0.75, box["y"] + box["height"] / 3
        self.page.mouse.move(x, y)
        self.page.mouse.down()
        self.page.mouse.move(x + dx, y, steps=8)
        self.page.mouse.up()

    def test_the_stacked_cards_change_by_drag_keys_and_buttons_then_start_answering(self):
        """#753 (spec #741 acceptance 44, 46): HHIE-S recommended, then the two for anyone;
        a short drag snaps back, a long one changes card, and so do 上一張, 下一張 and the
        arrow keys."""
        call_command("seed_questionnaires", verbosity=0)
        self.open(viewport={"width": 390, "height": 844})
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/questionnaire_list")
            stack = self.main().get_by_role("region", name="問卷卡片")
            expect(stack).not_to_contain_text("HHIA-S")
            expect(self.stack_card(1)).to_contain_text("HHIE-S")
            self.drag_front_card(-20)
            self.stack_card(1)
            self.drag_front_card(-120)
            expect(self.stack_card(2)).to_contain_text("SSQ12-TW")
            self.drag_front_card(120)
            self.stack_card(1)
            stack.get_by_role("button", name="下一張").click()
            self.stack_card(2)
            self.page.keyboard.press("ArrowRight")
            expect(self.stack_card(3)).to_contain_text("THI")
            # At the end 下一張 can no longer be pressed, and the focus goes to 上一張.
            expect(stack.get_by_role("button", name="下一張")).to_be_disabled()
            expect(stack.get_by_role("button", name="上一張")).to_be_focused()
            self.page.keyboard.press("ArrowLeft")
            card = self.stack_card(2)
            card.get_by_role("link", name="開始作答").click()
            ssq12 = Questionnaire.objects.get(code="ssq12-tw")
            expect(self.page).to_have_url(f"{self.live_server_url}/questionnaire/{ssq12.pk}")

    def test_without_javascript_the_first_stacked_card_and_the_list(self):
        """#753 (spec #741 acceptance 58)."""
        call_command("seed_questionnaires", verbosity=0)
        self.open(java_script_enabled=False)
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/questionnaire_list")
            cards = self.main().locator(".card-stack-card")
            expect(cards).to_have_count(3)
            expect(cards.first).to_be_visible()
            expect(cards.first).to_contain_text("推薦您做這一份")
            expect(cards.nth(1)).to_be_hidden()
            expect(cards.nth(2)).to_be_hidden()
            expect(self.main().locator(".card-stack-controls")).to_be_hidden()
            expect(self.main().locator("a.questionnaire-card")).to_have_count(6)

    def test_reduced_motion_changes_card_without_sliding(self):
        """#753 (P3, P4's 從其他決定推出): the card changes, nothing slides."""
        call_command("seed_questionnaires", verbosity=0)
        self.open(reduced_motion="reduce")
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/questionnaire_list")
            cards = self.main().locator(".card-stack-card")
            for i in range(3):
                self.assertEqual(
                    cards.nth(i).evaluate("e => getComputedStyle(e).transitionDuration"), "0s"
                )
            self.main().get_by_role("button", name="下一張").click()
            self.stack_card(2)

    def test_history_fits_a_phone_at_double_text_size(self):
        """#163 acceptance 3: 我的紀錄 due, with the reminder and its button, and after the
        retest, with 和上一次比 and the trend chart."""
        self.open(viewport={"width": 320, "height": 640})
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/my_hearing")
            reminder = self.page.locator("#retest-reminder")
            expect(reminder).to_contain_text(self.REMINDER)
            expect(
                reminder.get_by_role("link", name=self.RETEST_BUTTON, exact=True)
            ).to_be_visible()
            expect(self.page.locator(".recharts-wrapper")).to_be_visible()
            self.assert_fits_a_phone_at_double_text_size("my_hearing, retest due")
            self.page.goto(self.live_server_url)
            self.step3_retest()
            self.page.goto(f"{self.live_server_url}/my_hearing")
            # #465 (the #464 mockup 1A): 和上一次比 is in the score block.
            expect(self.main().locator("#since-last")).to_be_visible()
            # The trend chart arrives after the page loads; measure the page with it.
            expect(self.page.locator(".recharts-wrapper")).to_be_visible()
            self.assert_fits_a_phone_at_double_text_size("my_hearing")
            # Its dates stay inside its own block, not only inside the page.
            since_last = self.main().locator(".records-score")
            content_width, box_width = since_last.evaluate("e => [e.scrollWidth, e.clientWidth]")
            self.assertLessEqual(content_width, box_width, "和上一次比")

    def step1_history_shows_the_reminder(self):
        # Before the retest: the reminder is there and one record has nothing to compare with.
        self.page.goto(f"{self.live_server_url}/my_hearing")
        expect(self.page.locator("#retest-reminder")).to_contain_text(self.REMINDER)
        expect(self.main().locator("#since-last")).to_have_count(0)

    def step2_home_shows_the_reminder(self):
        # #459: no audiogram, so recording one is the 現在這一步 and the due retest is on top.
        self.page.goto(self.live_server_url)
        expect(self.main().get_by_role("heading", name="照顧旅程")).to_be_visible()
        tiles = self.main().locator(".journey-tiles")
        expect(tiles).to_contain_text("40 分")
        expect(tiles).to_contain_text("已到期")
        expect(self.main().locator(".journey-steps")).to_contain_text(self.old_date)

    def step3_retest(self):
        # The home page's 再做一次 on top (#459), my records' due reminder its own.
        self.main().get_by_role("link", name=re.compile(r"^再做一次")).first.click()
        expect(self.page).to_have_url(re.compile(rf"/questionnaire/{self.hhie_s.pk}$"))
        self.answer("沒戴")
        self.next()
        for number in range(1, QUESTION_COUNT + 1):
            self.answer("有時", number=number)
            if number < QUESTION_COUNT:
                self.next()
        self.main().get_by_role("button", name="送出").click()
        expect(self.page).to_have_url(re.compile(r"/submission/\d+$"))

    def step4_result_steps_and_gauge(self):
        # Every answer 有時 (2 points) x 10.
        expect(self.main().locator("#result-score")).to_contain_text("總分 20 分")
        expect(self.main().locator(".result-banner")).to_contain_text("輕度到中度影響")
        # #750 (page grill P11): large, the level's short name.
        expect(self.main().locator(".result-level-short")).to_have_text("輕到中度")
        # HHIE-S 輕度到中度影響's step 1 (ticket #157), since 2026-11-21 in 這個分數怎麼算, open
        # above the 建議下一步; since the owner's acceptance that day no 看完整建議, so not the
        # check or the retest. The report is left to the list rows (result page tidy-up); since
        # spec #693 no link to the hearing-aid guide.
        how = self.main().locator(".score-explain")
        # Its heading went in the owner's 2026-11-27 walkthrough; the ruler opens it.
        expect(how.get_by_role("heading", name="這個分數怎麼算")).to_have_count(0)
        ruler = self.main().locator(".band-scale .score-ruler")
        expect(ruler).to_be_visible()
        expect(how.locator(".score-explain-advice")).to_contain_text(
            "聽力問題已經慢慢影響您的社交活動與情緒"
        )
        expect(how.locator("details.dropdown-line > summary")).to_have_text(["看各級的分數"])
        expect(self.main()).not_to_contain_text("看完整建議")
        expect(self.main()).not_to_contain_text("建議前往醫院或診所耳鼻喉科進行聽力檢查")
        expect(self.main()).not_to_contain_text("半年後再做一次，時間到了首頁會提醒您。")
        expect(how.get_by_role("link", name="看助聽器選配與補助")).to_have_count(0)
        expect(how.get_by_role("link", name="看／印聽力報告")).to_have_count(0)
        # 20 of 40 sits at the middle of the horizontal ruler, inside the current 輕到中度 band.
        track = ruler.locator(".score-ruler-track").bounding_box()
        dot = ruler.locator(".score-ruler-dot").bounding_box()
        centre = dot["x"] + dot["width"] / 2
        self.assertAlmostEqual(centre, track["x"] + track["width"] / 2, delta=1)
        mild = ruler.locator(".score-ruler-band-current").bounding_box()
        self.assertTrue(mild["x"] < centre < mild["x"] + mild["width"])
        expect(ruler.locator(".score-ruler-band-current")).to_have_class(
            re.compile("mild_to_moderate")
        )
        expect(ruler.locator(".score-ruler-names > span")).to_have_text(
            ["極輕微", "輕到中度", "顯著"]
        )

    def step5_home_shows_the_next_date(self):
        # #461: the result page's 回首頁 went; the tab bar has 首頁.
        self.page.goto(f"{self.live_server_url}/")
        today = datetime.now(self.TAIPEI).date()
        tiles = self.main().locator(".journey-tiles")
        expect(tiles).to_contain_text("20 分")
        expect(tiles).to_contain_text(f"{six_months_after(today):%Y/%m/%d}")
        expect(tiles).not_to_contain_text("已到期")
        expect(self.main().locator(".journey-steps")).to_contain_text(f"{today:%Y/%m/%d}")

    def step6_history_compares_with_last_time(self):
        today = f"{datetime.now(self.TAIPEI):%Y/%m/%d}"
        self.page.get_by_role("navigation", name="主要導覽").get_by_role(
            "link", name="紀錄"
        ).click()
        expect(self.page.locator("#retest-reminder")).to_have_count(0)
        # #465 (the #464 mockup 1A): 和上一次比 in the score block, under its 最近一次.
        since_last = self.main().locator(".records-score")
        expect(since_last).to_contain_text(f"上一次（{self.old_date}）：40 分")
        expect(since_last).to_contain_text(f"最近一次（{today}，沒戴助聽器）")
        # 40 then 20 points, both 沒戴.
        expect(since_last.locator(".change-label")).to_have_text("比上次少 20 分")
        expect(since_last).to_contain_text(f"上一次（{self.old_date}）：40 分（分數越低越好）")


class ContinueNoticeTest(SavesFailureArtifacts, OnAPhone, StaticLiveServerTestCase):
    """#326 E7 (#337): an unfinished draft is offered on the home and screening pages."""

    fixtures = ("questions_fixture.json",)
    NOTICE = "您上次的「聽力對生活的影響（HHIE-S）」答到第 2 題，答案都還在。"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def setUp(self):
        self.hhie_s = Questionnaire.objects.get(code="hhie-s")
        self.context = self.browser.new_context(**self.playwright.devices["Pixel 7"])
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.page = self.context.new_page()
        self.addCleanup(self.context.close)

    def log_in(self, username):
        client = Client()
        client.force_login(consented_user(username=username))
        self.context.clear_cookies()
        self.context.add_cookies(
            [
                {
                    "name": settings.SESSION_COOKIE_NAME,
                    "value": client.cookies[settings.SESSION_COOKIE_NAME].value,
                    "url": self.live_server_url,
                }
            ]
        )

    def test_draft_is_offered_on_home_and_screening_pages_to_its_account_only(self):
        with self.saving_artifacts():
            self.log_in("notice_a")
            self.page.goto(f"{self.live_server_url}/questionnaire/{self.hhie_s.pk}")
            self.answer("沒戴")
            self.next()
            self.answer("有時", 1)
            self.next()
            self.question(2)
            for path in ("/", "/questionnaire_list"):
                self.page.goto(f"{self.live_server_url}{path}")
                notice = self.main().locator("#continue-notice p")
                expect(notice).to_have_count(1)
                expect(notice).to_have_text(f"{self.NOTICE}接著答")
                self.assert_fits_a_phone_at_double_text_size(path, width=412)
            notice.get_by_role("link", name="接著答").click()
            expect(self.page).to_have_url(f"{self.live_server_url}/questionnaire/{self.hhie_s.pk}")
            expect(self.main()).to_contain_text("您上次答到第 2 題，要接著答嗎？")
            # Another account on the same phone sees nothing of it (#326 user story 49).
            self.log_in("notice_b")
            self.page.goto(self.live_server_url)
            expect(self.main().locator("h1")).to_be_visible()
            expect(self.main().locator("#continue-notice p")).to_have_count(0)
            expect(self.main()).not_to_contain_text("您上次的")


def six_months_after(day):
    """The same day six calendar months on, or that month's last day (ADR 0010)."""
    month_index = day.month + 5  # 0-based month, six months on
    year, month = day.year + month_index // 12, month_index % 12 + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


class SharedLayoutTest(SavesFailureArtifacts, OnAPhone, StaticLiveServerTestCase):
    """Spec phase9_ui_refresh_1_shared.md acceptance 1, 2 and 11: only a browser lays pages out."""

    fixtures = ("questions_fixture.json",)
    CONTENT_MAX = 40 * 18  # 40rem at the 18px base
    AXIS_DATES = ".recharts-xAxis-tick-labels .recharts-cartesian-axis-tick-value"
    PREVIOUS_IOI = (4, 3, 2, 3, 4, 4, 2)
    LATEST_IOI = (5, 2, 3, 4, 3, 5, 1)

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def setUp(self):
        # Fake records straight in the test database, then the session cookie in the browser.
        user = self.user = consented_user(username="layout_e2e")
        hhie_s = Questionnaire.objects.get(code="hhie-s")
        submission = Submission.objects.create(
            user=user, questionnaire=hhie_s, wearing_hearing_aid=False
        )
        Answer.objects.bulk_create(
            Answer(submission=submission, question=question, score=2)
            for question in hhie_s.questions.all()
        )
        audiogram = Audiogram.objects.create(user=user, tested_on=date(2026, 9, 28))
        AudiogramPoint.objects.bulk_create(
            AudiogramPoint(audiogram=audiogram, ear=ear, conduction="air", frequency=f, db=40)
            for ear in ("right", "left")
            for f in (500, 1000, 2000, 4000)
        )
        ioi_ha = Questionnaire.objects.get(code="ioi-ha")
        # An earlier answer in the same norm group first, so the chart also draws its diamonds.
        for scores in (self.PREVIOUS_IOI, self.LATEST_IOI):
            ioi = Submission.objects.create(
                user=user,
                questionnaire=ioi_ha,
                norm_group=NormGroup.MILD_MODERATE,
                norm_basis=submission,
                wearing_hearing_aid=True,
            )
            Answer.objects.bulk_create(
                Answer(submission=ioi, question=question, score=score)
                for question, score in zip(ioi_ha.questions.all(), scores, strict=True)
            )
        self.client.force_login(user)
        self.cookie = {
            "name": settings.SESSION_COOKIE_NAME,
            "value": self.client.cookies[settings.SESSION_COOKIE_NAME].value,
            "url": self.live_server_url,
        }
        self.pages = [
            "/",
            "/my_hearing?questionnaire=hhie-s",
            "/my_hearing?questionnaire=ioi-ha",
            "/audiograms",
            "/questionnaire_list",
            "/report",
        ]

    def open(self, width, height=900, signed_in=True):
        self.context = self.browser.new_context(viewport={"width": width, "height": height})
        if signed_in:
            self.context.add_cookies([self.cookie])
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.page = self.context.new_page()
        self.addCleanup(self.context.close)

    def record(self, code, score, wearing, when):
        """A record of code with every item scored score, made at when (Taipei) for a fixed date."""
        questionnaire = Questionnaire.objects.get(code=code)
        record = Submission.objects.create(
            user=self.user, questionnaire=questionnaire, wearing_hearing_aid=wearing
        )
        Answer.objects.bulk_create(
            Answer(submission=record, question=question, score=score)
            for question in questionnaire.questions.all()
        )
        Submission.objects.filter(pk=record.pk).update(
            created_at=datetime(*when, tzinfo=ZoneInfo("Asia/Taipei"))
        )
        return record

    def hold(self, url):
        """Requests to url wait in the returned list until release() lets them through."""
        held = []
        self.page.route(url, lambda route: held.append(route))
        return held

    def release(self, held):
        for _ in range(100):  # 5 seconds for the request to arrive
            if held:
                held[0].continue_()
                return
            self.page.wait_for_timeout(50)
        self.fail("The held request never came")

    # The trend chart draws after its data arrives; the record cards below must not move then.
    def test_trend_chart_does_not_push_the_records_down(self):
        sizes = ((320, False), (390, False), (1280, False), (320, True), (390, True))
        for width, large_text in sizes:
            with self.subTest(width=width, large_text=large_text):
                self.open(width)
                # Hold the records' API answer, so the page is measured before the chart draws.
                held = self.hold("**/api/submissions/?*")
                with self.saving_artifacts():
                    self.page.goto(f"{self.live_server_url}/my_hearing?questionnaire=hhie-s")
                    if large_text:
                        self.page.add_style_tag(content="html { font-size: 225% !important; }")
                    card = self.page.locator("a.link-card").first
                    before = card.bounding_box()["y"]
                    loading = self.page.get_by_text("趨勢圖載入中…")
                    expect(loading).to_be_visible()
                    self.release(held)
                    expect(self.page.locator(".recharts-wrapper")).to_be_visible()
                    expect(loading).to_have_count(0)
                    self.assertAlmostEqual(card.bounding_box()["y"], before, delta=1)

    def test_skip_link_moves_keyboard_focus_on_public_and_signed_in_pages(self):
        self.open(320)
        with self.saving_artifacts():
            for path in self.pages:
                self.page.goto(f"{self.live_server_url}{path}")
                skip = self.page.get_by_role("link", name="跳到主要內容", exact=True)
                self.page.keyboard.press("Tab")
                expect(skip).to_be_focused()
                expect(skip).to_be_visible()
                self.page.keyboard.press("Enter")
                expect(self.page.get_by_role("main")).to_be_focused()
            with self.browser.new_context(viewport={"width": 320, "height": 800}) as anonymous:
                page = anonymous.new_page()
                for path in ("/", "/login", "/register", "/privacy", "/family"):
                    with self.subTest(path=path):
                        page.goto(f"{self.live_server_url}{path}")
                        page.keyboard.press("Tab")
                        expect(page.get_by_role("link", name="跳到主要內容")).to_be_focused()
                        page.keyboard.press("Enter")
                        expect(page.get_by_role("main")).to_be_focused()

    def test_hhi_comparison_keyboard_errors_and_narrow_layout_without_js(self):
        """#82: explicit preview/save/remove works with keyboard and no scripts."""
        questionnaire = Questionnaire.objects.get(code="hhie-s")
        unaided = self.user.submissions.get(questionnaire=questionnaire)
        aided = Submission.objects.create(
            user=self.user, questionnaire=questionnaire, wearing_hearing_aid=True
        )
        Answer.objects.bulk_create(
            Answer(submission=aided, question=q, score=0) for q in questionnaire.questions.all()
        )
        self.context = self.browser.new_context(
            java_script_enabled=False, viewport={"width": 320, "height": 640}
        )
        self.context.add_cookies([self.cookie])
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/comparisons/{questionnaire.pk}")
            self.page.locator("html").evaluate("element => element.style.fontSize = '200%'")
            self.assertLessEqual(self.page.evaluate("document.documentElement.scrollWidth"), 320)
            # #190: radio cards, chosen with the keyboard.
            first = self.page.locator(f'input[name="unaided"][value="{unaided.pk}"]')
            first.focus()
            self.page.keyboard.press("Space")
            self.page.locator(f'input[name="aided"][value="{aided.pk}"]').check()
            expect(first).to_be_checked()
            self.page.get_by_role("button", name="查看比較", exact=True).click()
            # 分數變化, 目前查看的兩筆 till the owner's 2026-11-27 walkthrough.
            expect(self.page.get_by_role("heading", name="分數變化")).to_be_visible()
            expect(
                self.page.get_by_text("有戴比沒戴少 20 分（分數越低越好）", exact=True)
            ).to_be_visible()
            # Submit a stale/foreign id through the actual form to check server-side errors.
            self.page.locator('input[type="hidden"][name="aided"]').evaluate(
                "el => el.value = '999999'"
            )
            self.page.get_by_role("button", name="放進聽力報告", exact=True).click()
            expect(self.page.locator("#comparison-errors")).to_be_focused()
            expect(self.page.get_by_role("heading", name="聽力報告裡的組合")).to_have_count(0)
            self.page.locator(f'input[name="aided"][value="{aided.pk}"]').check()
            self.page.get_by_role("button", name="查看比較", exact=True).click()
            self.page.get_by_role("button", name="放進聽力報告", exact=True).focus()
            self.page.keyboard.press("Enter")
            expect(self.page.get_by_text("這一組已經在聽力報告裡", exact=True)).to_be_visible()
            self.page.get_by_role("button", name="從報告移除", exact=True).click()
            expect(self.page.get_by_role("heading", name="聽力報告裡的組合")).to_have_count(0)
            expect(self.page.get_by_role("button", name="從報告移除")).to_have_count(0)

    def test_ioi_discloses_hhia_basis_before_saving(self):
        """#81: IOI-HA reveals and keeps the chosen adult HHI source."""
        call_command("seed_questionnaires", verbosity=0)
        questionnaire = Questionnaire.objects.get(code="hhia-s")
        basis = Submission.objects.create(
            user=self.user, questionnaire=questionnaire, wearing_hearing_aid=False
        )
        Answer.objects.bulk_create(
            Answer(submission=basis, question=q, score=4) for q in questionnaire.questions.all()
        )
        self.open(320)
        ioi = Questionnaire.objects.get(code="ioi-ha")
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/questionnaire/{ioi.pk}")
            # #245: on React; only its copy of the intro shows, the page's own is hidden. ADR
            # 0085: the norm basis in that fold alone.
            self.assert_fits_a_phone_at_double_text_size("IOI-HA answer item 1")
            self.answer_ioi_ha()
            expect(self.page.get_by_text("分組依據：", exact=False)).to_contain_text("HHIA-S")
            expect(self.page.get_by_text("分組依據：", exact=False)).to_contain_text("40 分")

    # 1
    def test_wide_screen_content_is_centred_and_narrow(self):
        self.open(1920)
        with self.saving_artifacts():
            for path in self.pages:
                with self.subTest(path=path):
                    self.page.goto(f"{self.live_server_url}{path}")
                    main_el = self.page.locator("main")
                    inner = main_el.locator(".band-tile-in, .band-tile-narrow").first
                    if not inner.count():
                        inner = main_el.locator("> article").first
                    box = inner.bounding_box() if inner.count() else main_el.bounding_box()
                    self.assertLessEqual(box["width"], 1008)
                    self.assertAlmostEqual(box["x"], (1920 - box["width"]) / 2, delta=2)
                    for band in (".site-header", ".site-footer"):
                        self.assertEqual(self.page.locator(band).bounding_box()["width"], 1920)

    # 2
    def test_phone_width_needs_no_sideways_scrolling(self):
        self.open(320, 640)
        with self.saving_artifacts():
            for path in self.pages:
                with self.subTest(path=path):
                    self.page.goto(f"{self.live_server_url}{path}")
                    # Not networkidle, which Playwright discourages and which once never came in
                    # CI: wait for the charts React draws (/report has an audiogram), then their
                    # fonts. #471: on the report the audiogram waits in a closed fold.
                    expect(self.page.get_by_text("趨勢圖載入中…")).to_have_count(0)
                    if self.page.locator("#audiogram-chart").count():
                        expect(self.page.locator("#audiogram-chart svg").first).to_be_attached()
                    self.page.evaluate("document.fonts.ready")
                    scroll_width = self.page.evaluate("document.documentElement.scrollWidth")
                    self.assertLessEqual(scroll_width, 320)
                    # Spec 4.3: at the very bottom the footer's last line clears the tab bar.
                    self.page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
                    last = self.page.locator(".site-footer p").last.bounding_box()
                    tab_bar = self.page.locator(".site-nav").bounding_box()
                    self.assertLessEqual(last["y"] + last["height"], tab_bar["y"])

    # 11
    def test_report_print_hides_footer_nav_and_sharing(self):
        self.open(1280)
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/report")
            parts = [
                self.page.locator(".site-footer"),
                self.page.get_by_role("navigation", name="主要導覽"),
                self.page.locator("#report-share"),
            ]
            for part in parts:
                expect(part).to_be_visible()
            self.page.emulate_media(media="print")
            for part in parts:
                expect(part).to_be_hidden()

    # Pages tidy-up: the report on screen is cards with coloured level labels and no handwriting
    # line; on paper the line is back and the level is the plain bordered word, as before. The
    # family's copy shows its 「先看重點」 card on screen and the summary only on paper.
    def test_report_screen_and_paper_differ_only_where_meant(self):
        share = ReportShare.objects.create(user=self.user)
        self.open(390)
        clear = "rgba(0, 0, 0, 0)"
        background = "el => getComputedStyle(el).backgroundColor"
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/report")
            handwrite = self.page.locator(".report-handwrite")
            level = self.page.locator(".report-summary .level-badge").first
            expect(handwrite).to_be_hidden()
            self.assertNotEqual(level.evaluate(background), clear)
            self.page.emulate_media(media="print")
            expect(handwrite).to_be_visible()
            self.assertEqual(level.evaluate(background), clear)
            self.page.emulate_media(media="screen")
            self.page.goto(f"{self.live_server_url}/shared/{share.token}/report")
            expect(self.page.locator("#family-highlights")).to_be_visible()
            expect(self.page.locator(".report-summary")).to_be_hidden()
            self.page.emulate_media(media="print")
            expect(self.page.locator(".report-summary")).to_be_visible()

    # phase9_ui_refresh_2_data.md acceptance 12
    def test_ioi_ha_numbers_points_and_lines_line_up(self):
        self.open(1280)
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/my_hearing?questionnaire=ioi-ha")

            def centre(locator):
                box = locator.bounding_box()
                return box["y"] + box["height"] / 2

            axis = self.page.locator(".ioi-axis")
            numbers = {
                int(span.text_content()): centre(span)
                for span in axis.locator(".ioi-grid > span").all()
            }
            self.assertEqual(sorted(numbers), [1, 2, 3, 4, 5])
            for row, score in enumerate((5, 4, 3, 2, 1), start=1):
                line = centre(axis.locator(f'.ioi-line[style="grid-row: {row}"]'))
                self.assertAlmostEqual(numbers[score], line, delta=1)
            columns = self.page.locator(".ioi-columns > li:not(.ioi-axis)")
            marks = ((".ioi-dot-latest", self.LATEST_IOI), (".ioi-dot-previous", self.PREVIOUS_IOI))
            for mark, scores in marks:
                for index, score in enumerate(scores):
                    with self.subTest(mark=mark, item=index + 1):
                        column = columns.nth(index)
                        dot = centre(column.locator(mark))
                        line = centre(column.locator(f'.ioi-line[style="grid-row: {6 - score}"]'))
                        self.assertAlmostEqual(dot, numbers[score], delta=1)
                        self.assertAlmostEqual(dot, line, delta=1)

    # phase9_ui_refresh_2_data.md 4.3 and acceptance 15: dates inside the chart, never crowded
    def test_trend_dates_stay_inside_and_apart(self):
        hhie_s = Questionnaire.objects.get(code="hhie-s")
        taipei = ZoneInfo("Asia/Taipei")
        for when, wearing in (
            ((2026, 9, 1, 10, 0), False),
            ((2026, 9, 20, 10, 0), False),
            ((2026, 10, 1, 10, 0), True),
            ((2026, 10, 15, 14, 30), False),
            ((2026, 10, 15, 16, 10), True),
        ):
            record = Submission.objects.create(
                user=self.user, questionnaire=hhie_s, wearing_hearing_aid=wearing
            )
            Answer.objects.bulk_create(
                Answer(submission=record, question=question, score=2)
                for question in hhie_s.questions.all()
            )
            Submission.objects.filter(pk=record.pk).update(
                created_at=datetime(*when, tzinfo=taipei)
            )
        for width in (320, 1280):
            with self.subTest(width=width):
                self.open(width)
                with self.saving_artifacts():
                    self.page.goto(f"{self.live_server_url}/my_hearing?questionnaire=hhie-s")
                    dates = self.page.locator(f"#trend-chart {self.AXIS_DATES}")
                    expect(dates.first).to_be_visible()
                    chart = self.page.locator("#trend-chart svg.recharts-surface").first
                    edge = chart.bounding_box()
                    boxes = sorted((d.bounding_box() for d in dates.all()), key=lambda b: b["x"])
                    for box in boxes:
                        self.assertGreaterEqual(box["x"], edge["x"])
                        self.assertLessEqual(box["x"] + box["width"], edge["x"] + edge["width"])
                    # At least 1.5rem (27px) between dates; a pixel of slack for text measuring.
                    for left, right in pairwise(boxes):
                        self.assertGreaterEqual(right["x"] - (left["x"] + left["width"]), 26)

    # #192 (#183 接縫 3): batch 1's route, 結果頁 → 比較 → 放進聽力報告 → 聽力報告, for HHIE-S
    # and SSQ12-TW, each with two unaided records to choose from and one aided.
    def test_wearing_comparison_route_from_result_page_to_report(self):
        call_command("seed_questionnaires", verbosity=0)
        # setUp's unaided HHIE-S (20 points) gets a fixed date like the others.
        self.user.submissions.filter(questionnaire__code="hhie-s").update(
            created_at=datetime(2026, 9, 1, 10, 0, tzinfo=ZoneInfo("Asia/Taipei"))
        )
        self.record("hhie-s", 4, False, (2026, 8, 1, 10, 0))
        self.record("ssq12-tw", 3, False, (2026, 8, 2, 10, 0))
        self.record("ssq12-tw", 5, False, (2026, 9, 2, 10, 0))
        routes = (
            (
                self.record("hhie-s", 0, True, (2026, 10, 1, 10, 0)),
                ("2026/09/01・20 分", "2026/10/01・0 分"),
                ("20 分", "0 分", "有戴比沒戴少 20 分（分數越低越好）"),
                "report-difference",
                ("未配戴：2026/09/01 10:00，20 分", "配戴：2026/10/01 10:00，0 分"),
            ),
            (
                self.record("ssq12-tw", 7, True, (2026, 10, 2, 10, 0)),
                ("2026/09/02・平均 5.0 分", "2026/10/02・平均 7.0 分"),
                ("平均 5.0 分", "平均 7.0 分", "有戴比沒戴多 2.0 分（分數越高越好）"),
                "report-comparison-ssq12-tw",
                ("未配戴：2026/09/02 10:00，平均 5.0 分", "配戴：2026/10/02 10:00，平均 7.0 分"),
            ),
        )
        self.open(390)
        with self.saving_artifacts():
            for aided, (unaided_card, aided_card), card_texts, section, report_texts in routes:
                with self.subTest(questionnaire=aided.questionnaire.code):
                    self.page.goto(f"{self.live_server_url}/submission/{aided.pk}")
                    # The owner's 2026-11-27 walkthrough: the result page's way in is the block
                    # 戴上助聽器，差多少？ over the 建議下一步 card, opening this record's pair;
                    # the comparison page itself is opened plainly here to choose the pair.
                    door = self.main().locator(".result-compare-door")
                    expect(door).to_contain_text("戴上助聽器，差多少？")
                    expect(door).to_have_attribute(
                        "href", re.compile(rf"^/comparisons/{aided.questionnaire_id}\?")
                    )
                    expect(
                        self.main().get_by_role("link", name="比較戴與不戴助聽器", exact=True)
                    ).to_have_count(0)
                    self.page.goto(f"{self.live_server_url}/comparisons/{aided.questionnaire_id}")
                    expect(self.page).to_have_url(
                        re.compile(rf"/comparisons/{aided.questionnaire_id}$")
                    )
                    # Nothing kept yet (ADR 0003): only the lone aided record is chosen (F2); the
                    # two unaided ones wait for the user.
                    checked = self.main().get_by_role("radio", checked=True)
                    expect(checked).to_have_count(1)
                    expect(
                        self.main()
                        .get_by_role("group", name="戴助聽器時", exact=True)
                        .get_by_label(aided_card, exact=True)
                    ).to_be_checked()
                    choices = (("沒戴助聽器時", unaided_card), ("戴助聽器時", aided_card))
                    for legend, card in choices:
                        self.main().get_by_role("group", name=legend, exact=True).get_by_label(
                            card, exact=True
                        ).check()
                    self.main().get_by_role("button", name="查看比較", exact=True).click()
                    result = self.main().get_by_role("region", name="分數變化")
                    for text in card_texts:
                        expect(result.get_by_text(text, exact=True)).to_be_visible()
                    # The card's reminders went in the owner's 2026-11-27 walkthrough.
                    expect(
                        result.get_by_text("差值不能單獨判定助聽器效益。", exact=True)
                    ).to_have_count(0)
                    result.get_by_role("button", name="放進聽力報告", exact=True).click()
                    expect(self.main()).to_contain_text(
                        "已放進聽力報告，新增紀錄不會自動換掉這一組。"
                    )
                    # Pages tidy-up: the pair on screen is the saved one, so it shows once.
                    preview = self.main().get_by_role("region", name="分數變化")
                    expect(preview).to_have_count(0)
                    saved = self.main().get_by_role("region", name="聽力報告裡的組合")
                    expect(saved.get_by_text("這一組已經在聽力報告裡", exact=True)).to_be_visible()
                    expect(saved.get_by_text(card_texts[2], exact=True)).to_be_visible()
                    self.page.goto(f"{self.live_server_url}/report")
                    for text in report_texts:
                        expect(self.page.locator(f"#{section}")).to_contain_text(text)

    # #192 (#183 acceptance 31): batch 1's new and redesigned pages, 320px wide at 200% text,
    # with every fold open: the IOI-HA and SSQ12-TW results, the HHIE-S result's comparison
    # entry, and the comparison page with its result card and the card of the kept pair.
    def test_batch1_pages_fit_a_phone_at_double_text_size(self):
        call_command("seed_questionnaires", verbosity=0)
        hhie_s = self.user.submissions.get(questionnaire__code="hhie-s")
        hhie_aided = self.record("hhie-s", 0, True, (2026, 10, 1, 10, 0))
        ssq_unaided = self.record("ssq12-tw", 5, False, (2026, 9, 2, 10, 0))
        self.record("ssq12-tw", 7, True, (2026, 10, 2, 10, 0))
        ssq_latest = self.record("ssq12-tw", 6, True, (2026, 10, 12, 10, 0))
        ReportComparison.objects.create(
            user=self.user, questionnaire=hhie_s.questionnaire, unaided=hhie_s, aided=hhie_aided
        )
        hhie_other = self.record("hhie-s", 2, True, (2026, 10, 5, 10, 0))
        ioi = self.user.submissions.filter(questionnaire__code="ioi-ha").latest("pk")
        self.open(320, 640)
        with self.saving_artifacts():
            with self.subTest(page="IOI-HA result"):
                self.page.goto(f"{self.live_server_url}/submission/{ioi.pk}")
                self.main().locator(".result-details > summary").click()
                self.main().get_by_text(re.compile(r"^其他 \d+ 項$")).click()
                expect(self.main().locator(".ioi-others .ioi-item").first).to_be_visible()
                self.assert_fits_a_phone_at_double_text_size("IOI-HA result")
            with self.subTest(page="SSQ12-TW result"):
                self.page.goto(f"{self.live_server_url}/submission/{ssq_latest.pk}")
                # #461: SSQ12-TW is not graded, so no 比上次 (#646); its items are folded.
                expect(self.main()).not_to_contain_text("比上次")
                self.main().locator(".result-details > summary").click()
                expect(self.main().get_by_role("heading", name="分數最低的 3 題")).to_be_visible()
                self.main().get_by_text("看全部 12 題的回答", exact=True).click()
                # 戴上助聽器，差多少？ over the 建議下一步 card since the owner's 2026-11-27
                # walkthrough, in place of the row 比較戴與不戴助聽器.
                expect(self.main().locator(".result-compare-door")).to_be_visible()
                self.assert_fits_a_phone_at_double_text_size("SSQ12-TW result")
            with self.subTest(page="HHIE-S result"):
                self.page.goto(f"{self.live_server_url}/submission/{hhie_aided.pk}")
                expect(self.main().locator(".result-compare-door")).to_be_visible()
                self.assert_fits_a_phone_at_double_text_size("HHIE-S result")
            with self.subTest(page="HHIE-S comparison"):
                self.page.goto(
                    f"{self.live_server_url}/comparisons/{hhie_s.questionnaire_id}"
                    f"?unaided={hhie_s.pk}&aided={hhie_other.pk}&action=preview"
                )
                expect(
                    self.main().get_by_role("button", name="改放這一組到報告", exact=True)
                ).to_be_visible()
                # #465 (the #464 mockup 7): the pair in the report folds below the one on screen.
                self.main().locator("summary", has_text="聽力報告裡的組合").click()
                expect(self.main().get_by_role("button", name="從報告移除")).to_be_visible()
                self.assert_fits_a_phone_at_double_text_size("HHIE-S comparison")
            with self.subTest(page="SSQ12-TW comparison"):
                self.page.goto(
                    f"{self.live_server_url}/comparisons/{ssq_latest.questionnaire_id}"
                    f"?unaided={ssq_unaided.pk}&aided={ssq_latest.pk}&action=preview"
                )
                self.main().get_by_text("看每一題的回答", exact=True).click()
                expect(self.main().locator(".comparison-items li").first).to_be_visible()
                self.assert_fits_a_phone_at_double_text_size("SSQ12-TW comparison")

    # #198 (#183 batch 2 route): report -> share page -> make the link -> copy it -> the
    # family's cover -> the family's report, then the account page says the link is live.
    def test_share_route_from_report_to_family_report(self):
        self.open(390)
        self.context.grant_permissions(
            ["clipboard-read", "clipboard-write"], origin=self.live_server_url
        )
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/report")
            self.main().get_by_role("link", name="分享報告給家人", exact=True).click()
            expect(self.page).to_have_url(f"{self.live_server_url}/share")
            self.main().get_by_role("button", name="產生分享連結", exact=True).click()
            expect(self.page).to_have_url(f"{self.live_server_url}/share")
            share = self.user.report_shares.get()
            self.main().get_by_role("button", name="複製連結", exact=True).click()
            # #332: the button itself says it now.
            expect(self.main().get_by_role("button", name="已複製", exact=True)).to_be_visible()
            copied = self.page.evaluate("navigator.clipboard.readText()")
            # The link takes the page's own scheme: http on the test server, https on the site.
            self.assertEqual(copied, f"{self.live_server_url}/shared/{share.token}")

            family = self.browser.new_context(viewport={"width": 390, "height": 900})
            self.addCleanup(family.close)
            family_page = family.new_page()
            family_page.goto(copied)
            expect(
                family_page.get_by_role("heading", name="家人分享了一份聽伴聽力報告給您")
            ).to_be_visible()
            family_page.get_by_role("link", name="打開報告", exact=True).click()
            expect(family_page).to_have_url(f"{self.live_server_url}/shared/{share.token}/report")
            highlights = family_page.get_by_role("region", name="先看重點")
            expect(highlights).to_contain_text("2026/09/28")
            expect(family_page.get_by_role("region", name="您可以怎麼幫忙")).to_be_visible()

            self.page.goto(f"{self.live_server_url}/account")
            expires = timezone.localtime(share.expires_at)
            expect(
                self.main().get_by_role("link", name=re.compile("^分享報告給家人"))
            ).to_contain_text(f"分享中，{expires:%Y/%m/%d} 到期")

    # #204 (#183 batch 3 route): a new audiogram in four steps -> its result -> compared with the
    # one from setUp (2026/09/28, 40 dB at the four average frequencies in both ears).
    def test_audiogram_route_in_four_steps_to_result_and_compare(self):
        self.open(390)
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/audiograms/new")
            main = self.main()
            expect(main.get_by_text("第 1 步／共 4 步：哪一種、哪一天", exact=True)).to_be_visible()
            type_audiogram_date(main, "115", "10", "1")
            main.get_by_role("button", name="下一步：標右耳", exact=True).click()
            for ear, button in (("右耳", "右耳標完了，換左耳"), ("左耳", "左耳標完了，確認存檔")):
                expect(main.get_by_role("button", name=re.compile(f"^{ear}氣導"))).to_be_visible()
                # Opened on the right ear's step, the table stays open on the left ear's.
                if ear == "右耳":
                    main.get_by_text("用數值輸入（鍵盤或螢幕閱讀器）").click()
                for frequency in (500, 1000, 2000, 4000):
                    main.get_by_label(f"{ear}氣導 {frequency} Hz", exact=True).select_option("50")
                count = f"{ear}已標：氣導 4 個、骨導 0 個"
                expect(main.locator(".audiogram-count")).to_have_text(count)
                main.get_by_role("button", name=button, exact=True).click()
            expect(main.get_by_text("哪一種：聽力檢查", exact=True)).to_be_visible()
            expect(main.get_by_text("日期：2026/10/01", exact=True)).to_be_visible()
            expect(main.get_by_text("右耳：氣導 4 個、骨導 0 個", exact=True)).to_be_visible()
            expect(main.get_by_text("中度")).to_have_count(0)
            main.get_by_role("button", name="存檔", exact=True).click()
            expect(self.page).to_have_url(re.compile(r"/audiograms/\d+$"))

            # #465 (the #464 mockup 3A): each ear a block with its degree.
            summary = main.get_by_role("region", name="兩耳程度")
            expect(summary).to_have_text(re.compile(r"右耳\s*中度.*左耳\s*中度", re.S))
            expect(main.locator(".audiogram-plot svg")).to_be_visible()
            main.get_by_role("link", name="和以前的聽力圖比較").click()

            expect(main.locator(".compare-pick summary").nth(0)).to_have_text(
                re.compile(r"舊\s*2026/09/28\s*換一張")
            )
            expect(main.locator(".compare-pick summary").nth(1)).to_have_text(
                re.compile(r"新\s*2026/10/01\s*換一張")
            )
            card = main.get_by_role("region", name="右耳的比較")
            expect(card).to_contain_text("右耳四頻平均：舊 40 → 新 50 dB HL，多 10 dB")
            expect(card).to_contain_text("程度：舊 輕度，新 中度")
            expect(card).to_contain_text("差最多的頻率：500、1000、2000、4000 Hz，各多 10 dB")
            # #465 (the #464 mockup 6): the chart in its own frame right under the summary.
            expect(main.locator(".audiogram-plot svg")).to_be_visible()
            main.get_by_role("link", name="左耳", exact=True).click()
            expect(main.get_by_role("region", name="左耳的比較")).to_contain_text(
                "左耳四頻平均：舊 40 → 新 50 dB HL"
            )

    # #204: without JavaScript the compare page still changes an audiogram.
    def test_audiogram_compare_changes_one_without_javascript(self):
        older = Audiogram.objects.create(user=self.user, tested_on=date(2026, 6, 1))
        AudiogramPoint.objects.bulk_create(
            AudiogramPoint(audiogram=older, ear="right", conduction="air", frequency=f, db=20)
            for f in (500, 1000, 2000, 4000)
        )
        newest = Audiogram.objects.create(user=self.user, tested_on=date(2026, 10, 1))
        AudiogramPoint.objects.bulk_create(
            AudiogramPoint(audiogram=newest, ear="right", conduction="air", frequency=f, db=50)
            for f in (500, 1000, 2000, 4000)
        )
        self.context = self.browser.new_context(
            viewport={"width": 390, "height": 900}, java_script_enabled=False
        )
        self.addCleanup(self.context.close)
        self.context.add_cookies([self.cookie])
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.page = self.context.new_page()
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/audiograms/compare")
            rows = self.main().locator(".compare-pick")
            expect(rows.nth(0).locator("summary")).to_contain_text("2026/09/28")
            rows.nth(0).locator("summary").click()
            rows.nth(0).get_by_label("2026/06/01", exact=True).check()
            rows.nth(0).get_by_role("button", name="比較", exact=True).click()
            expect(rows.nth(0).locator("summary")).to_contain_text("2026/06/01")
            expect(rows.nth(1).locator("summary")).to_contain_text("2026/10/01")
            expect(self.main()).to_contain_text("右耳四頻平均：舊 20 → 新 50 dB HL，多 30 dB")

    # #204 (#183 acceptance 31): batch 3's pages, 320px wide at 200% text, every fold open.
    def test_batch3_pages_fit_a_phone_at_double_text_size(self):
        newer = Audiogram.objects.create(user=self.user, tested_on=date(2026, 10, 1))
        AudiogramPoint.objects.bulk_create(
            AudiogramPoint(audiogram=newer, ear=ear, conduction="air", frequency=f, db=55)
            for ear in ("right", "left")
            for f in (500, 1000, 2000, 4000, 8000)
        )
        self.open(320, 640)
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/audiograms/new")
            for step in ("哪一種、哪一天", "標右耳", "標左耳", "確認存檔"):
                with self.subTest(step=step):
                    expect(self.main()).to_contain_text(f"共 4 步：{step}")
                    if step == "哪一種、哪一天":
                        type_audiogram_date(self.main(), "115", "9", "1")
                    for summary in self.main().locator("details > summary").all():
                        summary.click()
                    self.assert_fits_a_phone_at_double_text_size(f"new audiogram, {step}")
                    forward = self.main().get_by_role(
                        "button", name=re.compile("^下一步：標右耳$|換左耳$|確認存檔$")
                    )
                    if forward.count():
                        forward.click()
            for path in (f"/audiograms/{newer.pk}", "/audiograms/compare"):
                with self.subTest(path=path):
                    self.page.goto(f"{self.live_server_url}{path}")
                    self.page.locator(".audiogram-plot svg").wait_for()
                    for summary in self.main().locator("details > summary").all():
                        summary.click()
                    self.assert_fits_a_phone_at_double_text_size(path)

    # #198 (#183 acceptance 31): batch 2's pages, 320px wide at 200% text, folds open.
    def test_batch2_pages_fit_a_phone_at_double_text_size(self):
        share = ReportShare.objects.create(user=self.user)
        self.open(320, 640)
        with self.saving_artifacts():
            for path in ("/report", "/share", "/account", "/privacy", "/add_to_home"):
                with self.subTest(path=path):
                    self.page.goto(f"{self.live_server_url}{path}")
                    for block in self.main().locator("details").all():
                        block.locator(":scope > summary").click()
                    self.assert_fits_a_phone_at_double_text_size(path)
            for path in (f"/shared/{share.token}", f"/shared/{share.token}/report"):
                with self.subTest(path="family " + path.rsplit("/", 1)[-1]):
                    family = self.browser.new_context(viewport={"width": 320, "height": 640})
                    self.addCleanup(family.close)
                    self.page = family.new_page()
                    self.page.goto(f"{self.live_server_url}{path}")
                    self.assert_fits_a_phone_at_double_text_size(path)

    # #659 (spec #656 acceptance 40): the account settings' email 重測提醒 in each of its states,
    # a long address included, 320px wide at 200% text.
    def test_account_retest_reminder_fits_a_phone_at_double_text_size(self):
        self.open(320, 640)
        section = "#retest-reminder"
        with self.saving_artifacts():
            for state, words in (
                ("no email", "補上 email"),
                ("unconfirmed", "重寄確認信"),
                ("off", "打開提醒"),
                ("on", "關掉提醒"),
                # Spec #741 (the owner at acceptance, 2026-11-21): due, the block asks nothing more.
                ("on and due", "關掉提醒"),
            ):
                with self.subTest(state=state):
                    if state == "unconfirmed":
                        User.objects.filter(pk=self.user.pk).update(
                            email="wang.daughter.reminder.address@example.com"
                        )
                    elif state == "off":
                        # Its 確認信 answered (security check 2026-11-19).
                        User.objects.filter(pk=self.user.pk).update(
                            confirmed_email="wang.daughter.reminder.address@example.com"
                        )
                    elif state == "on":
                        RetestReminder.objects.create(
                            user=self.user, enabled=True, enabled_on=date(2026, 11, 16)
                        )
                    elif state == "on and due":
                        self.user.submissions.update(
                            created_at=datetime.now(ZoneInfo("Asia/Taipei")) - timedelta(days=200)
                        )
                    self.page.goto(f"{self.live_server_url}/account")
                    expect(self.page.locator(section)).to_contain_text(words)
                    expect(self.page.locator(section)).not_to_contain_text("再做一次")
                    expect(self.page.locator(section)).not_to_contain_text("下次篩檢")
                    self.assert_fits_a_phone_at_double_text_size(state)

    # #662 (spec #656 acceptance 40): an email's cancel link, opened without signing in, and the
    # 已取消 page its button leads to, a long account name included, 320px wide at 200% text.
    def test_reminder_cancel_pages_fit_a_phone_at_double_text_size(self):
        owner = User.objects.create_user(username="wang_family_father_hearing_account")
        reminder = RetestReminder.objects.create(
            user=owner, enabled=True, enabled_on=date(2026, 11, 16)
        )
        self.open(320, 640, signed_in=False)
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/reminder/cancel/{reminder.cancel_token}")
            expect(self.main()).to_contain_text(owner.username)
            self.assert_fits_a_phone_at_double_text_size("cancel")
            self.main().get_by_role("button", name="取消提醒").click()
            expect(self.page).to_have_url(f"{self.live_server_url}/reminder/cancelled")
            expect(self.main()).to_contain_text("已取消")
            self.assert_fits_a_phone_at_double_text_size("cancelled")

    # #198 (#183 story 121, ADR 0006): the phone blocks change colour when hovered and pressed,
    # and never move. #303: the account's link rows are link cards now, which move like any other.
    def test_account_rows_and_phone_blocks_only_change_colour(self):
        self.open(1024)
        background = "el => getComputedStyle(el).backgroundColor"
        with self.saving_artifacts():
            for path, selector in (("/add_to_home", ".fold-row > summary"),):
                with self.subTest(path=path):
                    self.page.goto(f"{self.live_server_url}{path}")
                    target = self.page.locator(selector).first
                    before = target.bounding_box()
                    rest = target.evaluate(background)
                    target.hover()
                    hovered = target.evaluate(background)
                    self.assertNotEqual(hovered, rest)
                    self.assertEqual(target.bounding_box(), before)
                    self.page.mouse.down()
                    self.assertNotEqual(target.evaluate(background), rest)
                    self.assertEqual(target.bounding_box(), before)
                    self.page.mouse.up()
            with self.subTest(rows="account details"):
                # Not links, so hovering or pressing them changes nothing at all.
                self.page.goto(f"{self.live_server_url}/account")
                for row in self.page.locator(".settings-row").all():
                    # #757: the account card pushed the rows down, past the first screen.
                    row.scroll_into_view_if_needed()
                    before = (row.bounding_box(), row.evaluate(background))
                    row.hover()
                    self.assertEqual((row.bounding_box(), row.evaluate(background)), before)
                    self.page.mouse.down()
                    self.assertEqual((row.bounding_box(), row.evaluate(background)), before)
                    self.page.mouse.up()

    # phase9_ui_refresh_3_structure.md acceptance 11: more questionnaires wrap, nothing off screen
    def test_many_questionnaires_wrap_on_a_phone(self):
        self.enterContext(register(*(fake_definition(f"extra-{n}") for n in (4, 5, 6))))
        for number in (4, 5, 6):
            extra = Questionnaire.objects.create(
                questionnaire_name=f"問卷{number}", code=f"extra-{number}"
            )
            Submission.objects.create(user=self.user, questionnaire=extra)
        self.open(320, 640)
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/my_hearing?questionnaire=hhie-s")
            tabs = self.page.locator(".history-tabs a")
            expect(tabs).to_have_count(5)
            boxes = [tab.bounding_box() for tab in tabs.all()]
            for box in boxes:
                self.assertGreaterEqual(box["x"], 0)
                self.assertLessEqual(box["x"] + box["width"], 320)
                self.assertGreaterEqual(box["height"], 2.75 * 18 - 1)
            self.assertGreater(len({round(box["y"]) for box in boxes}), 1)  # more than one row
            scroll_width = self.page.evaluate("document.documentElement.scrollWidth")
            self.assertLessEqual(scroll_width, 320)
            # Flex-wrap pill chips: on a common phone all five tabs fit without scroll.
            self.page.set_viewport_size({"width": 390, "height": 800})
            self.assertLessEqual(self.page.evaluate("document.documentElement.scrollWidth"), 390)
            for tab in tabs.all():
                tbox = tab.bounding_box()
                self.assertGreaterEqual(tbox["x"], 0)
                self.assertLessEqual(tbox["x"] + tbox["width"], 390)

    # phase9_ui_refresh_4b_questionnaire_cards.md review A: the icon's circle stays visible on hover
    def test_icon_circle_stays_visible_on_hover(self):
        self.open(1280)
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/questionnaire_list?choose=self")
            card = self.page.locator("a.link-card").first
            card.hover()
            # #491: the card fades to blue over 0.15 s but the circle turns white at once, so
            # compare only after the fade has started and finished.
            wait_until(
                self.page,
                """el => getComputedStyle(el).backgroundColor !== "rgb(255, 255, 255)"
                    && el.getAnimations().length === 0""",
                arg=card.element_handle(),
            )
            colour = "el => getComputedStyle(el).backgroundColor"
            card_bg = card.evaluate(colour)
            icon_bg = card.locator(".questionnaire-icon").evaluate(colour)
            self.assertNotEqual(icon_bg, card_bg)

    # phase9_ui_refresh_4c_audiogram_thumbnails.md acceptance 9: no badge split over two lines
    def test_audiogram_cards_fit_a_phone(self):
        self.open(320, 640)
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/audiograms")
            expect(self.page.locator(".audiogram-thumbnail").first).to_be_visible()
            badges = self.page.locator("main .level-badge")
            self.assertGreater(badges.count(), 0)
            for badge in badges.all():
                lines = badge.evaluate(
                    "el => el.getClientRects().length"
                )  # a badge broken over two lines has two boxes
                self.assertEqual(lines, 1)
            scroll_width = self.page.evaluate("document.documentElement.scrollWidth")
            self.assertLessEqual(scroll_width, 320)

    # #129: The legacy w-100 was 100%, Tailwind's is 25rem; the buttons fill their column again.
    def test_audiogram_entry_buttons_fill_their_column(self):
        for width in (390, 1024):
            self.open(width)
            with self.saving_artifacts():
                main = self.page.get_by_role("main")
                # #199: the ear steps hold masking and clear; saving is on the confirm step.
                # #333: masking is a switch now.
                for step, role, name in (
                    (2, "switch", "遮蔽"),
                    (2, "button", "清除剛標的點"),
                    (4, "button", "存檔"),
                ):
                    audiogram_step(self.page, self.live_server_url, step)
                    with self.subTest(width=width, button=name):
                        widths = main.get_by_role(role, name=name).evaluate(
                            """el => {
                                const column = el.parentElement;
                                const style = getComputedStyle(column);
                                const padding = parseFloat(style.paddingLeft)
                                    + parseFloat(style.paddingRight);
                                return [el.getBoundingClientRect().width,
                                        column.clientWidth - padding];
                            }"""
                        )
                        if width == 390:
                            self.assertAlmostEqual(widths[0], widths[1], delta=0.5)
                        else:
                            # On desktop >= 52em the audiogram controls sit in their own column.
                            self.assertGreater(widths[0], 300)
                            self.assertLessEqual(widths[0], widths[1] + 0.5)

    # phase9_ui_refresh_4a_home.md acceptance 8: the visitor's steps stack on a phone. #471
    # (mockup #458 ⑪): three numbered steps in the 空狀態首頁's dashed box since.
    def test_home_steps_stack_on_a_phone(self):
        # #159: this fixture user has records, so another without (since spec #655 a visitor's
        # home is the two doors).
        self.cookie = signed_in_without_records(self, "steps_stack_e2e")
        self.open(320, 640)
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/")
            steps = self.page.locator(".empty-preview .step-list > li")
            boxes = [step.bounding_box() for step in steps.all()]
            self.assertEqual(len(boxes), 3)
            self.assertEqual({box["x"] for box in boxes}, {boxes[0]["x"]})
            for upper, lower in pairwise(boxes):
                self.assertGreaterEqual(lower["y"], upper["y"] + upper["height"])
            scroll_width = self.page.evaluate("document.documentElement.scrollWidth")
            self.assertLessEqual(scroll_width, 320)

    # #127 acceptance 3: public and account pages at 200% text on a phone
    def test_public_and_account_pages_fit_a_phone_at_double_text_size(self):
        undecided = Client()
        undecided.force_login(User.objects.create_user(username="layout_undecided"))
        cookies = {
            "anonymous": None,
            "signed in": self.cookie["value"],
            "undecided": undecided.cookies[settings.SESSION_COOKIE_NAME].value,
        }
        pages = [
            # #471: the visitor's 空狀態首頁 and the Chinese 404 page are on this list too.
            *(("anonymous", path) for path in ("/", "/login", "/register", "/no-such-page")),
            *(
                (who, path)
                for who in ("anonymous", "signed in")
                for path in ("/privacy", "/family", "/add_to_home")
            ),
            *(("signed in", path) for path in ("/", "/account", "/account/delete")),
            ("undecided", "/consent"),
        ]
        for who, path in pages:
            with self.subTest(who=who, path=path):
                self.context = self.browser.new_context(viewport={"width": 320, "height": 640})
                self.addCleanup(self.context.close)
                if cookies[who]:
                    self.context.add_cookies([{**self.cookie, "value": cookies[who]}])
                self.context.tracing.start(screenshots=True, snapshots=True)
                self.page = self.context.new_page()
                with self.saving_artifacts():
                    self.page.goto(f"{self.live_server_url}{path}")
                    self.page.add_style_tag(content="html { font-size: 225% !important; }")
                    scroll_width = self.page.evaluate("document.documentElement.scrollWidth")
                    self.assertLessEqual(scroll_width, 320)
                    controls = self.page.locator(
                        "main :is(.btn, .form-control, .input-group-text):visible"
                    ).all()
                    boxes = [control.bounding_box() for control in controls]
                    # An input group's parts share their border on purpose: 1px, or 2px on the
                    # register page's thicker fields, which since #471 (no card round the form)
                    # have the room to keep 民國, the year and 年 on one line.
                    for a, b in combinations(boxes, 2):
                        apart = (
                            a["x"] + a["width"] <= b["x"] + 2
                            or b["x"] + b["width"] <= a["x"] + 2
                            or a["y"] + a["height"] <= b["y"] + 1
                            or b["y"] + b["height"] <= a["y"] + 1
                        )
                        self.assertTrue(apart, f"controls overlap: {a} {b}")


class MaskingSwitchTest(SavesFailureArtifacts, OnAPhone, StaticLiveServerTestCase):
    """#333 (spec #326 D4, ADR 0028): masking on the new-audiogram page is a real switch."""

    ORANGE = "rgb(179, 89, 0)"
    KNOB_X = "el => el.getBoundingClientRect().x"
    # Set before the click, as a finished transition is gone from getAnimations() and a slow
    # machine can take longer than the slide to read it: this notes each slide as it starts.
    WATCH_KNOB = """el => {
        window.knobSlides = [];
        el.addEventListener("transitionrun", (event) => window.knobSlides.push({
            property: event.propertyName, duration: getComputedStyle(el).transitionDuration }));
    }"""
    # A transition's first event comes in the frame after the one that starts it.
    KNOB_SLIDES = """() => new Promise((resolve) => requestAnimationFrame(() =>
        requestAnimationFrame(() => resolve(window.knobSlides))))"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def setUp(self):
        self.client.force_login(consented_user(username="masking_switch_e2e"))
        self.cookie = {
            "name": settings.SESSION_COOKIE_NAME,
            "value": self.client.cookies[settings.SESSION_COOKIE_NAME].value,
            "url": self.live_server_url,
        }

    def open(self, width=390, reduced_motion="no-preference"):
        self.context = self.browser.new_context(
            viewport={"width": width, "height": 900}, reduced_motion=reduced_motion
        )
        self.context.add_cookies([self.cookie])
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.page = self.context.new_page()
        self.addCleanup(self.context.close)
        audiogram_step(self.page, self.live_server_url, 2)

    def switch(self):
        return self.main().get_by_role("switch", name="遮蔽", exact=True)

    def style(self, locator, prop):
        return locator.evaluate("(el, prop) => getComputedStyle(el)[prop]", prop)

    def assert_state(self, on):
        switch = self.switch()
        expect(switch).to_have_attribute("aria-checked", "true" if on else "false")
        expect(switch).to_have_text("遮蔽開" if on else "遮蔽關")
        track = switch.locator(".audiogram-mask-track")
        self.assertEqual(self.style(track, "backgroundColor") == self.ORANGE, on)
        frame = self.main().locator(".audiogram-chart")
        self.assertEqual(self.style(frame, "outlineStyle"), "dashed" if on else "none")
        if on:
            self.assertEqual(self.style(frame, "outlineColor"), self.ORANGE)

    # #326 acceptance 17: the mouse and the space bar change the switch, its 開／關 and the frame.
    def test_mouse_and_space_bar_switch_masking(self):
        self.open()
        with self.saving_artifacts():
            expect(self.switch()).to_have_accessible_name("遮蔽")
            self.assert_state(on=False)
            self.switch().click()
            self.assert_state(on=True)
            self.switch().focus()
            self.page.keyboard.press("Space")
            self.assert_state(on=False)
            self.page.keyboard.press("Space")
            self.assert_state(on=True)
            box = self.switch().bounding_box()
            self.assertGreaterEqual(min(box["width"], box["height"]), 44)

    # ADR 0028: hovering, pressing and keyboard focus only change colours; the switch keeps its
    # border and the keyboard sees a ring.
    def test_hover_press_and_focus_change_colour_only(self):
        # Reduced motion, so the buttons' colour transitions are read at their final value.
        self.open(reduced_motion="reduce")
        with self.saving_artifacts():
            switch = self.switch()
            border = "rgb(108, 117, 125)"
            self.assertEqual(self.style(switch, "backgroundColor"), "rgb(255, 255, 255)")
            box = switch.bounding_box()
            switch.hover()
            self.assertEqual(self.style(switch, "backgroundColor"), "rgb(238, 245, 252)")
            self.assertEqual(self.style(switch, "borderTopColor"), border)
            self.page.mouse.down()
            self.assertEqual(self.style(switch, "backgroundColor"), "rgb(214, 231, 250)")
            self.assertEqual(self.style(switch, "borderTopColor"), border)
            self.assertEqual(switch.bounding_box(), box)
            self.page.mouse.up()
            self.page.mouse.move(0, 0)
            self.page.keyboard.press("Shift+Tab")
            self.page.keyboard.press("Tab")
            expect(switch).to_be_focused()
            self.assertEqual(self.style(switch, "borderTopColor"), border)
            self.assertNotEqual(self.style(switch, "boxShadow"), "none")

    # #326 acceptance 17 and 23 (ADR 0028): the knob slides over 0.2 s; with reduced motion it
    # is already in place.
    def test_knob_slides_only_without_reduced_motion(self):
        slide = {"property": "transform", "duration": "0.2s"}
        for motion, slides in (("no-preference", [slide]), ("reduce", [])):
            with self.subTest(motion=motion):
                self.open(reduced_motion=motion)
                knob = self.switch().locator(".audiogram-mask-knob")
                off = knob.evaluate(self.KNOB_X)
                knob.evaluate(self.WATCH_KNOB)
                self.switch().click()
                self.assertEqual(self.page.evaluate(self.KNOB_SLIDES), slides)
                knob.evaluate("el => Promise.all(el.getAnimations().map(a => a.finished))")
                self.assertGreater(knob.evaluate(self.KNOB_X), off)

    # #326 (C1's 200% rule, kept for D4): the switch fits a phone at double text size.
    def test_switch_fits_a_phone_at_double_text_size(self):
        self.open(width=320)
        with self.saving_artifacts():
            self.page.locator("html").evaluate(
                "html => html.style.setProperty('font-size', '225%', 'important')"
            )
            self.switch().click()
            widths = self.switch().evaluate("el => [el.scrollWidth, el.clientWidth]")
            self.assertLessEqual(widths[0], widths[1])
            for part in self.switch().locator("span:not(.audiogram-mask-knob)").all():
                box = part.bounding_box()
                self.assertGreaterEqual(box["x"], 0)
                self.assertLessEqual(box["x"] + box["width"], 320)
            # 遮蔽 is never broken over two lines, and 開 stays beside its track.
            lines = self.switch().evaluate(
                """el => {
                    const range = document.createRange();
                    range.selectNodeContents(el.firstChild);
                    return range.getClientRects().length;
                }"""
            )
            self.assertEqual(lines, 1)
            track = self.switch().locator(".audiogram-mask-track").bounding_box()
            state = self.switch().locator(".audiogram-mask-state").bounding_box()
            self.assertLess(state["y"], track["y"] + track["height"])
            self.assertLess(track["y"], state["y"] + state["height"])


class RecordsSwitchTest(SavesFailureArtifacts, OnAPhone, StaticLiveServerTestCase):
    """#270 (spec #268, ADR 0019): 我的紀錄's questionnaires or audiograms switch in a browser."""

    fixtures = ("questions_fixture.json",)

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def setUp(self):
        user = consented_user(username="records_switch_e2e")
        hhie_s = Questionnaire.objects.get(code="hhie-s")
        submission = Submission.objects.create(
            user=user, questionnaire=hhie_s, wearing_hearing_aid=False
        )
        Answer.objects.bulk_create(
            Answer(submission=submission, question=question, score=2)
            for question in hhie_s.questions.all()
        )
        audiogram = Audiogram.objects.create(user=user, tested_on=date(2026, 9, 28))
        AudiogramPoint.objects.bulk_create(
            AudiogramPoint(audiogram=audiogram, ear=ear, conduction="air", frequency=f, db=40)
            for ear in ("right", "left")
            for f in (500, 1000, 2000, 4000)
        )
        self.client.force_login(user)
        self.context = self.browser.new_context(viewport={"width": 390, "height": 800})
        self.context.add_cookies(
            [
                {
                    "name": settings.SESSION_COOKIE_NAME,
                    "value": self.client.cookies[settings.SESSION_COOKIE_NAME].value,
                    "url": self.live_server_url,
                }
            ]
        )
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.page = self.context.new_page()
        self.addCleanup(self.context.close)

    def switch(self):
        return self.main().get_by_role("navigation", name="紀錄種類")

    def assert_on(self, side):
        expect(self.main().get_by_role("heading", level=1)).to_have_text("我的紀錄")
        expect(self.switch().locator('a[aria-current="page"]')).to_have_text(side)

    def test_switch_to_audiograms_and_back(self):
        with self.saving_artifacts():
            self.page.goto(self.live_server_url)
            nav = self.page.get_by_role("navigation", name="主要導覽")
            nav.get_by_role("link", name="紀錄").click()
            self.assert_on("問卷")
            self.switch().get_by_role("link", name="聽力圖").click()
            expect(self.page).to_have_url(f"{self.live_server_url}/audiograms")
            self.assert_on("聽力圖")
            expect(self.main().get_by_role("link", name="記錄聽力圖")).to_be_visible()
            self.switch().get_by_role("link", name="問卷").click()
            expect(self.page).to_have_url(f"{self.live_server_url}/my_hearing?view=questionnaires")
            self.assert_on("問卷")
            expect(self.main().locator("a.link-card:not(.action-card)")).to_contain_text("總分：20")
            # Each side is its own address: the back button returns to the audiograms.
            self.page.go_back()
            self.assert_on("聽力圖")

    def test_switch_fits_a_phone_at_double_text_size(self):
        for path in ("/my_hearing", "/audiograms"):
            with self.subTest(path=path):
                self.page.goto(f"{self.live_server_url}{path}")
                self.page.wait_for_load_state("load")
                # 2 x the site's 112.5% base, as in assert_fits_a_phone_at_double_text_size.
                self.page.locator("html").evaluate(
                    "html => html.style.setProperty('font-size', '225%', 'important')"
                )
                # The audiogram list's cards were already wider than a phone at 200% before the
                # switch (their 6rem thumbnail), so only 我的紀錄 is checked as a whole page.
                if path == "/my_hearing":
                    scroll_width = self.page.evaluate("document.documentElement.scrollWidth")
                    self.assertLessEqual(scroll_width, 390)
                widths = self.switch().evaluate("nav => [nav.scrollWidth, nav.clientWidth]")
                self.assertLessEqual(widths[0], widths[1])
                for link in self.switch().get_by_role("link").all():
                    box = link.bounding_box()
                    self.assertGreaterEqual(box["x"], 0)
                    self.assertLessEqual(box["x"] + box["width"], 390)


# Runs before the site's own scripts on every page: notes whether the page arrived with a view
# transition, which parts of the page it animates, where each pill starts (its group's first
# keyframe) and where it is on the new page, both [left, top] in the viewport: window.pills by
# name, window.pill the switch's. #748: the tab bar's pill takes part too.
REVEAL_WATCH = """
const PILLS = { "switch-pill": "main [aria-current]", "tab-pill": ".site-nav [aria-current]" };
addEventListener("pagereveal", async (event) => {
    if (!event.viewTransition) {
        window.revealed = "none";
        return;
    }
    try {
        await event.viewTransition.ready;
    } catch (error) {
        // switch-reveal.js skipped it (AbortError: the page painted before its switch was
        // parsed), or the browser gave up on it (TimeoutError). Noted so a failure says which.
        window.revealed = "skipped";
        window.skipReason = {
            error: error.name,
            pill: Boolean(document.querySelector("main [aria-current]")),
            parsed: document.getElementsByTagName("*").length,
            ms: Math.round(performance.now()),
        };
        return;
    }
    window.revealed = "transition";
    const html = document.documentElement;
    const animations = document.getAnimations().filter((a) => a.effect.target === html);
    window.moving = [...new Set(animations.map((a) => a.effect.pseudoElement))].sort();
    // Without the new pill (a page painted before its switch was parsed) there is no group to
    // slide; window.moving then says so and the test fails at once rather than time out.
    window.pills = {};
    for (const group of animations.filter((a) => a.effect.pseudoElement.includes("-group("))) {
        const name = group.effect.pseudoElement.match(/[(](.*)[)]/)[1];
        const start = new DOMMatrix(group.effect.getKeyframes()[0].transform);
        const end = document.querySelector(PILLS[name]).getBoundingClientRect();
        window.pills[name] = [[start.e, start.f], [end.left, end.top]].map((at) =>
            at.map(Math.round)
        );
    }
    window.pill = window.pills["switch-pill"];
    await event.viewTransition.finished;
    window.settled = true;
});
"""
# A jump's target landed at the top, just under the header that stays there since #748 (the
# target's scroll-margin-top in site.css).
LANDED_UNDER_THE_HEADER = (
    "id => { const target = document.getElementById(id); return Math.abs("
    "target.getBoundingClientRect().top - parseFloat(getComputedStyle(target).scrollMarginTop))"
    " < 10 && window.scrollY > 0; }"
)
PILL_PARTS = [f"::view-transition-{part}(switch-pill)" for part in ("group", "new", "old")]
TAB_PILL_PARTS = [f"::view-transition-{part}(tab-pill)" for part in ("group", "new", "old")]
# Chromium made into a browser without cross-document view transitions: it never fires pageswap
# or pagereveal, and it does not know @view-transition, so site.css cannot opt a page in.
NO_VIEW_TRANSITIONS = """
const listen = EventTarget.prototype.addEventListener;
EventTarget.prototype.addEventListener = function (type, ...rest) {
    if (type === "pageswap" || type === "pagereveal") return;
    return listen.call(this, type, ...rest);
};
const drop = (rules) => {
    for (let i = rules.cssRules.length - 1; i >= 0; i--) {
        const rule = rules.cssRules[i];
        if (rule.cssText.startsWith("@view-transition")) {
            rules.deleteRule(i);
            window.droppedRules = (window.droppedRules || 0) + 1;
        } else if (rule.cssRules) {
            drop(rule);
        }
    }
};
addEventListener("load", () => [...document.styleSheets].forEach(drop));
"""
# A browser without render-blocking (Safari, Firefox): the head's <link rel="expect"> is taken out
# as it is parsed, so a slow page paints before its switch again.
NO_RENDER_BLOCKING = """
new MutationObserver(() => {
    for (const link of document.querySelectorAll("link[rel=expect]")) {
        link.remove();
        window.removedExpect = true;
    }
}).observe(document, { childList: true, subtree: true });
"""


class SlidingPillTest(SavesFailureArtifacts, OnAPhone, StaticLiveServerTestCase):
    """#334 (spec #326 D3, ADR 0028): the blue pill of the 問卷 or 聽力圖 and 右耳 or 左耳
    switches slides to the side pressed, by a cross-document view transition; nothing else on
    the page fades."""

    fixtures = ("questions_fixture.json",)

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def setUp(self):
        user = consented_user(username="sliding_pill_e2e")
        for tested_on in (date(2026, 6, 1), date(2026, 9, 28)):
            audiogram = Audiogram.objects.create(user=user, tested_on=tested_on)
            AudiogramPoint.objects.bulk_create(
                AudiogramPoint(audiogram=audiogram, ear=ear, conduction="air", frequency=f, db=40)
                for ear in ("right", "left")
                for f in (500, 1000, 2000, 4000)
            )
        self.client.force_login(user)
        self.cookie = {
            "name": settings.SESSION_COOKIE_NAME,
            "value": self.client.cookies[settings.SESSION_COOKIE_NAME].value,
            "url": self.live_server_url,
        }

    def open(self, reduced_motion="no-preference", view_transitions=True, render_blocking=True):
        self.context = self.browser.new_context(
            viewport={"width": 390, "height": 844}, reduced_motion=reduced_motion
        )
        self.addCleanup(self.context.close)
        self.context.add_cookies([self.cookie])
        self.context.add_init_script(REVEAL_WATCH if view_transitions else NO_VIEW_TRANSITIONS)
        if not render_blocking:
            self.context.add_init_script(NO_RENDER_BLOCKING)
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.page = self.context.new_page()

    def arrived(self, current):
        """Waits for the new page's current pill, then says how the page arrived."""
        expect(self.main().locator("[aria-current]")).to_have_text(current)
        wait_until(self.page, "window.revealed")
        return self.page.evaluate("window.revealed")

    def assert_pill_slid(self):
        wait_until(self.page, "window.settled")
        # #748: 紀錄 is the current tab on both sides, so its pill takes part, and stays put.
        self.assertEqual(self.page.evaluate("window.moving"), sorted(PILL_PARTS + TAB_PILL_PARTS))
        start, end = self.page.evaluate("window.pill")
        self.assertNotEqual(start, end)
        start, end = self.page.evaluate("window.pills['tab-pill']")
        self.assertEqual(start, end)

    def assert_slid(self, current):
        arrived = self.arrived(current)
        self.assertEqual(arrived, "transition", self.page.evaluate("window.skipReason"))
        self.assert_pill_slid()

    def slow_down(self, rate=6):
        cdp = self.context.new_cdp_session(self.page)
        cdp.send("Emulation.setCPUThrottlingRate", {"rate": rate})

    # On a slow phone the next page used to paint before its switch was parsed, and then
    # switch-reveal.js skipped the slide (measured by hand at 4x slower CPU: 22 of 30 changes).
    # The page now holds its first paint until the switch is parsed, so the pill slides every time.
    def test_pill_slides_on_a_slow_phone(self):
        self.open()
        self.slow_down()
        with self.saving_artifacts():
            for start, switch, sides in (
                ("/my_hearing?view=questionnaires", "紀錄種類", ("聽力圖", "問卷")),
                ("/audiograms/compare", "選耳朵", ("左耳", "右耳")),
            ):
                with self.subTest(switch=switch):
                    self.page.goto(f"{self.live_server_url}{start}")
                    nav = self.main().get_by_role("navigation", name=switch)
                    # Back and forth: one change can slide by luck on a fast enough machine.
                    for side in sides * 3:
                        nav.get_by_role("link", name=side).click()
                        self.assert_slid(side)

    # #334: without render-blocking a slow page still paints before its switch is parsed; then
    # it changes page without the transition (switch-reveal.js) rather than fade the old pill out.
    # ADR 0080 cut site.css almost in half, so 6x throttling finishes before first paint; 16x
    # reproduces the slower phone where switch-reveal.js must still skip cleanly.
    def test_slow_page_without_render_blocking_never_fades_the_pill(self):
        self.open(render_blocking=False)
        self.slow_down(rate=16)
        with self.saving_artifacts():
            for start, switch, sides in (
                ("/my_hearing?view=questionnaires", "紀錄種類", ("聽力圖", "問卷")),
                ("/audiograms/compare", "選耳朵", ("左耳", "右耳")),
            ):
                with self.subTest(switch=switch):
                    self.page.goto(f"{self.live_server_url}{start}")
                    nav = self.main().get_by_role("navigation", name=switch)
                    arrivals = []
                    for side in sides * 3:
                        nav.get_by_role("link", name=side).click()
                        arrivals.append(self.arrived(side))
                        self.assertTrue(self.page.evaluate("window.removedExpect"))
                        if arrivals[-1] == "transition":
                            self.assert_pill_slid()
                    self.assertIn("skipped", arrivals)
                    self.assertLessEqual(set(arrivals), {"transition", "skipped"})

    def test_reduced_motion_changes_page_without_sliding(self):
        self.open(reduced_motion="reduce")
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/my_hearing?view=questionnaires")
            records = self.main().get_by_role("navigation", name="紀錄種類")
            records.get_by_role("link", name="聽力圖").click()
            self.assertEqual(self.arrived("聽力圖"), "none")
            self.page.goto(f"{self.live_server_url}/audiograms/compare")
            self.main().get_by_role("navigation", name="選耳朵").get_by_text("左耳").click()
            self.assertEqual(self.arrived("左耳"), "none")

    # Spec #326 acceptance 16 (D3): a browser without the transition just changes page.
    def test_browser_without_view_transitions_just_changes_page(self):
        self.open(view_transitions=False)
        with self.saving_artifacts():
            for start, switch, side, url in (
                ("/my_hearing?view=questionnaires", "紀錄種類", "聽力圖", r"/audiograms$"),
                ("/audiograms/compare", "選耳朵", "左耳", r"/audiograms/compare\?.*ear=left$"),
            ):
                self.page.goto(f"{self.live_server_url}{start}")
                # The page really has no @view-transition left, so nothing can opt it in.
                wait_until(self.page, "window.droppedRules > 0")
                main = self.main()
                main.get_by_role("navigation", name=switch).get_by_role("link", name=side).click()
                expect(self.page).to_have_url(re.compile(url))
                expect(main.locator("[aria-current]")).to_have_text(side)
                wait_until(self.page, "window.droppedRules > 0")

    def test_loading_bar_shows_while_the_next_side_takes_a_while(self):
        # ADR 0027: the old page still shows the moving bar and 載入中… until the new side
        # arrives. A page being left cannot be read, so it notes what it showed for the next one.
        self.open()
        held = []
        self.page.route(f"{self.live_server_url}/audiograms", lambda route: held.append(route))
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/my_hearing?view=questionnaires")
            self.page.evaluate(
                """() => {
                    const html = document.documentElement;
                    const bar = document.querySelector(".page-loading-bar");
                    const status = document.getElementById("page-loading-status");
                    new MutationObserver(() => {
                        if (!html.classList.contains("page-loading")) return;
                        const shown = [getComputedStyle(bar).animationName, status.textContent];
                        sessionStorage.setItem("waiting", shown.join(" "));
                    }).observe(html, { attributes: true });
                }"""
            )
            records = self.main().get_by_role("navigation", name="紀錄種類")
            # Without no_wait_after the click would wait for the held page.
            records.get_by_role("link", name="聽力圖").click(no_wait_after=True)
            self.page.wait_for_timeout(1000)
            held[0].continue_()
            self.assert_slid("聽力圖")
            waiting = self.page.evaluate("sessionStorage.getItem('waiting')")
            self.assertEqual(waiting, "loading-slide 載入中…")

    def changes_page(self, action):
        """Does action, then says how the page it leads to arrived."""
        with self.page.expect_navigation():
            action()
        wait_until(self.page, "window.revealed")
        return self.page.evaluate("window.revealed")

    # #748 (spec #741 acceptance 37): the tab bar's solid blue pill slides to the tab pressed,
    # alone: the page itself does not fade, nor does the switch's pill on the page left.
    def test_tab_pill_slides_to_the_tab_pressed(self):
        self.open()
        tabs = self.page.get_by_role("navigation", name="主要導覽")
        current = tabs.locator("[aria-current]")
        with self.saving_artifacts():
            for start, tab in (("/learn", "問卷"), ("/my_hearing?view=questionnaires", "首頁")):
                with self.subTest(tab=tab):
                    self.page.goto(f"{self.live_server_url}{start}")
                    link = tabs.get_by_role("link", name=tab)
                    self.assertEqual(self.changes_page(link.click), "transition")
                    expect(current).to_have_text(tab)
                    expect(current).to_have_css("background-color", "rgb(0, 102, 204)")
                    expect(current).to_have_css("color", "rgb(255, 255, 255)")
                    wait_until(self.page, "window.settled")
                    self.assertEqual(self.page.evaluate("window.moving"), TAB_PILL_PARTS)
                    start, end = self.page.evaluate("window.pills['tab-pill']")
                    self.assertNotEqual(start, end)

    # On a slow phone the next page painted before its tab bar was parsed (CI caught it), so only
    # the old pill was there and it was just gone. The first paint now waits for the tab bar, as
    # it waits for the switch (ADR 0028), so the pill slides every time.
    def test_tab_pill_slides_on_a_slow_phone(self):
        self.open()
        self.slow_down()
        tabs = self.page.get_by_role("navigation", name="主要導覽")
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/learn")
            # Back and forth: one change can slide by luck on a fast enough machine.
            for tab in ("問卷", "了解") * 3:
                self.assertEqual(
                    self.changes_page(tabs.get_by_role("link", name=tab).click), "transition"
                )
                wait_until(self.page, "window.settled")
                self.assertEqual(self.page.evaluate("window.moving"), TAB_PILL_PARTS, tab)
                start, end = self.page.evaluate("window.pills['tab-pill']")
                self.assertNotEqual(start, end)

    def test_reduced_motion_tab_pill_does_not_slide(self):
        self.open(reduced_motion="reduce")
        tabs = self.page.get_by_role("navigation", name="主要導覽")
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/learn")
            link = tabs.get_by_role("link", name="問卷")
            self.assertEqual(self.changes_page(link.click), "none")

    def test_no_other_change_of_page_transitions(self):
        self.open()
        with self.saving_artifacts():
            with self.subTest("an audiogram's card"):
                self.page.goto(f"{self.live_server_url}/audiograms")
                card = self.main().locator("a.audiogram-card").first
                self.assertEqual(self.changes_page(card.click), "none")
            with self.subTest("比較 with another audiogram"):
                self.page.goto(f"{self.live_server_url}/audiograms/compare?ear=left")
                row = self.main().locator(".compare-pick").nth(0)
                row.locator("summary").click()
                button = row.get_by_role("button", name="比較", exact=True)
                self.assertEqual(self.changes_page(button.click), "none")
                expect(self.main().locator("[aria-current]")).to_have_text("左耳")
            with self.subTest("the back button after switching"):
                self.page.goto(f"{self.live_server_url}/my_hearing?view=questionnaires")
                records = self.main().get_by_role("navigation", name="紀錄種類")
                records.get_by_role("link", name="聽力圖").click()
                self.assert_slid("聽力圖")
                self.assertEqual(self.changes_page(self.page.go_back), "none")
                expect(self.main().locator("[aria-current]")).to_have_text("問卷")


class HearingAidGuideTest(SavesFailureArtifacts, OnAPhone, StaticLiveServerTestCase):
    """Spec #218 (ticket #231): the guide's cards (#779, in place of its route), and its pages
    at 200% text on a phone."""

    fixtures = ("questions_fixture.json",)
    COUNTY = "花蓮縣"
    # The 1150717 roster's hearing assessment hospitals in 花蓮縣, as the snapshot lists them.
    HOSPITALS = (
        "佛教慈濟醫療財團法人花蓮慈濟醫院",
        "臺灣基督教門諾會醫療財團法人門諾醫院",
        "臺中市立老人復健綜合醫院（委託財團法人中國醫藥大學興建經營）",
    )
    CHAPTERS = (
        "before-you-go",
        "assessment",
        "form-9",
        "types-and-prices",
        "after-fitting",
        "form-25",
    )

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def setUp(self):
        # A returning user without hearing aids; 55 dB in both ears is a 45.0% ratio, just
        # reaching the assessment threshold.
        user = consented_user(username="guide_e2e")
        hhie_s = Questionnaire.objects.get(code="hhie-s")
        submission = Submission.objects.create(
            user=user, questionnaire=hhie_s, wearing_hearing_aid=False
        )
        Answer.objects.bulk_create(
            Answer(submission=submission, question=question, score=2)
            for question in hhie_s.questions.all()
        )
        audiogram = Audiogram.objects.create(user=user, tested_on=date(2026, 10, 1))
        AudiogramPoint.objects.bulk_create(
            AudiogramPoint(audiogram=audiogram, ear=ear, conduction="air", frequency=f, db=55)
            for ear in ("right", "left")
            for f in (500, 1000, 2000, 4000)
        )
        self.client.force_login(user)
        self.cookie = {
            "name": settings.SESSION_COOKIE_NAME,
            "value": self.client.cookies[settings.SESSION_COOKIE_NAME].value,
            "url": self.live_server_url,
        }

    def open(self, width, height=900):
        self.context = self.browser.new_context(viewport={"width": width, "height": height})
        self.context.add_cookies([self.cookie])
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.page = self.context.new_page()
        self.addCleanup(self.context.close)

    # #231: home -> my guide (an audiogram reaching the threshold) -> the assessment chapter
    # with a county chosen -> the form 9 chapter. #744 (spec #741): my guide not opened yet,
    # the 照顧旅程's 現在這一步 is step 4, its entry card the way in.
    def test_route_from_home_card_to_form_9(self):
        self.open(390)
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/")
            # #751: the 現在這一步's card is the hero card on top.
            card = self.main().locator(".journey-card")
            card.get_by_role("link", name="看助聽器選配與補助").click()

            expect(self.page).to_have_url(f"{self.live_server_url}/guide")
            expect(self.main().get_by_role("heading", level=1)).to_have_text("助聽器選配與補助")
            # #780: the numbers are in a shut fold under the 章節磚, two tags under the bird.
            expect(self.main().locator(".guide-tag")).to_have_text(
                ["建議找聽力師評估", "估算達到鑑定門檻"]
            )
            expect(self.main().locator("#hearing-title")).to_be_hidden()
            self.main().get_by_text("看聽力圖數值與計算公式", exact=True).click()
            # #260: the audiogram's numbers open the 選配 meter; #467: its date is their title.
            expect(
                self.main().get_by_role("heading", name="依您 2026/10/01 的聽力圖")
            ).to_be_visible()
            fitting = self.main().get_by_role("region", name="要不要找聽力師評估")
            expect(fitting).to_contain_text("右耳四頻平均 55 dB HL")
            expect(fitting).to_contain_text("左耳四頻平均 55 dB HL")
            threshold = self.main().get_by_role("region", name="身障鑑定門檻")
            expect(threshold).to_contain_text(
                "雙耳障礙比率約 45.0%，達到身障鑑定門檻（45%）。實際以鑑定醫院為準。"
            )
            # #467: what to do about it waits behind 看完整說明.
            threshold.get_by_text("看完整說明").click()
            threshold.get_by_role("link", name="找鑑定醫院").click()

            expect(self.main().get_by_role("heading", level=1)).to_have_text("身障鑑定與鑑定醫院")
            self.main().get_by_label("選擇您的縣市").select_option(self.COUNTY)
            self.main().get_by_role("button", name="查詢").click()
            expect(self.page).to_have_url(
                re.compile(r"/guide/assessment\?county=.+#hospital-results$")
            )
            hospitals = self.main().get_by_role("list", name=self.COUNTY).get_by_role("listitem")
            expect(hospitals).to_have_text(list(self.HOSPITALS))
            # Guide chapters tidy-up: the search lands on its results, not the top of the page.
            expect(
                self.main().get_by_text(f"{self.COUNTY}：{len(self.HOSPITALS)} 家醫院")
            ).to_be_in_viewport()
            expect(hospitals.first).to_be_in_viewport()

            # #367: the chapter's end leads back too; this is the one at its top.
            self.main().get_by_role("link", name="回到助聽器選配與補助").first.click()
            self.main().get_by_text("看聽力圖數值與計算公式", exact=True).click()
            self.main().get_by_role("region", name="身障鑑定門檻").get_by_text("看完整說明").click()
            self.main().get_by_role("link", name="看九號表的流程").click()
            expect(self.page).to_have_url(f"{self.live_server_url}/guide/form-9")
            expect(self.main().get_by_role("heading", level=1)).to_have_text(
                "九號表：申請助聽器補助"
            )
            expect(self.main()).to_contain_text("沒核定就先買的不補助")

    # #779 (spec #774 acceptance 1, 3, 10): my guide's five 引導卡 in a row that scrolls
    # sideways within itself, and the six 章節磚. Reading 去找聽力師之前 from its card's button and
    # 種類與價格 from its tile stamps those two cards 已完成. Tab reaches every card's button,
    # scrolling the row to it; at 320px and 200% text every card's title, line and button show in
    # full and the page never scrolls sideways.
    def test_the_cards_stamp_the_chapters_read(self):
        self.open(320, 640)
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/guide")
            cards = self.main().locator(".guide-card")
            expect(cards).to_have_count(5)
            titles = ["記錄聽力圖", "申請助聽器補助", "去找聽力師之前", "助聽器的種類與價格"]
            expect(cards.locator(".guide-card-title")).to_have_text([*titles, "配戴與核銷"])
            expect(self.main().locator(".chapter-tile")).to_have_count(6)
            # The setUp audiogram can tell, so 記錄聽力圖 alone is 已完成 so far.
            stamped = self.main().locator(".guide-card:has(.done-stamp) .guide-card-title")
            expect(stamped).to_have_text(["記錄聽力圖"])

            steps = self.main().locator(".guide-split-btn")
            expect(steps).to_have_count(5)
            steps.nth(2).click()
            expect(cards.nth(2)).to_be_visible()
            cards.nth(2).get_by_role("link", name="看要準備什麼").click()
            expect(self.main().get_by_role("heading", level=1)).to_have_text("去找聽力師之前")
            self.page.goto(f"{self.live_server_url}/guide")
            self.main().locator(".chapter-tile", has_text="種類與價格").click()
            expect(self.main().get_by_role("heading", level=1)).to_have_text("助聽器的種類與價格")

            self.page.goto(f"{self.live_server_url}/guide")
            expect(stamped).to_have_text(["記錄聽力圖", "去找聽力師之前", "助聽器的種類與價格"])

            self.assert_fits_a_phone_at_double_text_size("/guide cards")
            for index in range(5):
                steps.nth(index).click()
                card = cards.nth(index)
                expect(card).to_be_visible()
                card.locator(".guide-card-button").scroll_into_view_if_needed()
                with self.subTest(card=index + 1):
                    for part in (".guide-card-title", ".guide-card-point", ".guide-card-button"):
                        box = card.locator(part).bounding_box()
                        self.assertGreaterEqual(box["x"], 0, part)
                        self.assertLessEqual(box["x"] + box["width"], 320, part)
                        cut = card.locator(part).evaluate("el => el.scrollWidth - el.clientWidth")
                        self.assertLessEqual(cut, 0, part)

    def test_split_stepper_switches_panels_by_click_and_keyboard(self):
        self.open(1280)
        with self.saving_artifacts():
            guide = f"{self.live_server_url}/guide"
            self.page.goto(guide)
            steps = self.main().locator(".guide-split-btn")
            cards = self.main().locator(".guide-card")
            expect(steps).to_have_count(5)
            expect(steps.nth(1)).to_have_attribute("aria-current", "step")
            expect(cards.nth(1)).to_be_visible()
            expect(cards.nth(0)).to_be_hidden()

            # Keyboard ArrowDown moves to step 3 and shows its panel.
            steps.nth(1).focus()
            self.page.keyboard.press("ArrowDown")
            expect(steps.nth(2)).to_be_focused()
            expect(steps.nth(2)).to_have_attribute("aria-current", "step")
            expect(cards.nth(2)).to_be_visible()

            # Click step 2 and follow its link to /guide/subsidy.
            steps.nth(1).click()
            expect(cards.nth(1)).to_be_visible()
            cards.nth(1).get_by_role("link").click()
            expect(self.page).to_have_url(f"{guide}/subsidy")

    def test_visible_guide_stamp_plays_when_done_step_is_selected(self):
        self.open(320, 640)
        self.page.emulate_media(reduced_motion="no-preference")
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/guide")
            # Step 1 (記錄聽力圖) is done; default active step is first incomplete (step 2).
            self.main().locator(".guide-split-btn").nth(0).click()
            stamp = self.main().locator(".guide-card").nth(0).locator(".done-stamp")
            expect(stamp).to_be_visible()
            expect(stamp).to_have_css("scale", "1", timeout=2500)

    # #293 (spec #291 e2e, acceptance 6, 7, 18, 27; no JavaScript, story 40): answer the
    # certificate at the foot of its chapter and change it with 修改 there (#777); its button
    # leads back to my guide (#779). The question card fits 320px at 200% text.
    def test_answering_the_certificate_at_its_chapter(self):
        user = User.objects.get(username="guide_e2e")
        GuideChapterView.objects.create(user=user, chapter="before-you-go")
        self.context = self.browser.new_context(
            java_script_enabled=False, viewport={"width": 320, "height": 640}
        )
        self.context.add_cookies([self.cookie])
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        question = "您有聽覺機能的身心障礙證明嗎？"
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/guide/assessment")
            card = self.main().get_by_role("region", name="看完了嗎？")
            expect(card.get_by_role("group", name=question)).to_be_visible()
            self.assert_fits_a_phone_at_double_text_size("/guide/assessment question card")
            card.get_by_role("button", name="正在申請").click()
            expect(self.page).to_have_url(f"{self.live_server_url}/guide/assessment#stop-question")
            expect(self.main().get_by_role("region", name="看完了嗎？")).to_have_count(0)
            # #294: the card says what was kept, and its button goes back to the route.
            kept = self.main().get_by_role("region", name="已記下：打算申請或正在申請鑑定")
            expect(kept).to_be_in_viewport()
            self.assert_fits_a_phone_at_double_text_size("/guide/assessment answered card")
            # #777 (spec #774 acceptance 21): 修改 opens the question on the chapter itself,
            # the current answer ticked, and 不用改了 closes it again.
            kept.get_by_role("link", name="修改身障鑑定與鑑定醫院的回答").click()
            expect(self.page).to_have_url(
                f"{self.live_server_url}/guide/assessment?edit=1#stop-question"
            )
            kept = self.main().get_by_role("region", name="已記下：打算申請或正在申請鑑定")
            group = kept.get_by_role("group", name=question)
            expect(group.get_by_role("button", name="正在申請", pressed=True)).to_be_visible()
            self.assert_fits_a_phone_at_double_text_size("/guide/assessment editing in place")
            kept.get_by_role("link", name="不用改了").click()
            expect(self.page).to_have_url(f"{self.live_server_url}/guide/assessment#stop-question")
            expect(kept.get_by_role("group", name=question)).to_have_count(0)
            kept.get_by_role("link", name="回到助聽器選配與補助").click()

            expect(self.page).to_have_url(f"{self.live_server_url}/guide")
            expect(self.main().locator(".guide-card")).to_have_count(5)

    # #294 (spec #291 e2e, acceptance 8, 9, 27; no JavaScript, story 40): with a certificate,
    # answer 九號表 at the foot of its chapter, then 等待核定公文 one question at a time there
    # (#777; #779: my guide no longer draws the route). The 申請助聽器補助 card is then 已完成.
    def test_answering_form_9_and_the_notice_at_form_9_s_chapter(self):
        user = User.objects.get(username="guide_e2e")
        GuideChapterView.objects.create(user=user, chapter="before-you-go")
        AidAndSubsidy.objects.create(user=user, certificate="yes")
        self.context = self.browser.new_context(
            java_script_enabled=False, viewport={"width": 320, "height": 640}
        )
        self.context.add_cookies([self.cookie])
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/guide/form-9")
            card = self.main().get_by_role("region", name="看完了嗎？")
            card.get_by_role("group", name="九號表完成了嗎？").get_by_role(
                "button", name="完成了"
            ).click()

            expect(self.page).to_have_url(f"{self.live_server_url}/guide/form-9#stop-question")
            card = self.main().get_by_role("region", name="已記下：九號表完成了")
            card.get_by_role("button", name="收到了").click()

            expect(self.page).to_have_url(f"{self.live_server_url}/guide/form-9#stop-notice")
            expect(card.get_by_role("group", name="核定的是單耳還是雙耳？")).to_be_visible()
            self.assert_fits_a_phone_at_double_text_size("/guide/form-9 the notice's ears")
            card.get_by_role("button", name="雙耳").click()
            expect(card.get_by_role("group", name="補助的等級是？")).to_be_visible()
            self.assert_fits_a_phone_at_double_text_size("/guide/form-9 the notice's level")
            card.get_by_role("button", name="中階型").click()
            expect(card.get_by_role("heading", name="核定公文：雙耳、中階型")).to_be_visible()

            self.page.goto(f"{self.live_server_url}/guide")
            subsidy = self.main().locator('.guide-card[data-card="subsidy"]')
            expect(subsidy.locator(".done-stamp")).to_have_text("已完成")

            # #777 (spec #774 acceptance 22): 修改 opens the notice's three questions there;
            # answering comes back to it.
            self.page.goto(f"{self.live_server_url}/guide/form-9")
            card = self.main().get_by_role("region", name="已記下：九號表完成了")
            card.get_by_role("link", name="修改核定公文的回答").click()
            expect(self.page).to_have_url(
                f"{self.live_server_url}/guide/form-9?edit=notice#stop-notice"
            )
            for group in ("收到核定公文了嗎？", "核定的是單耳還是雙耳？", "補助的等級是？"):
                expect(card.get_by_role("group", name=group)).to_be_visible()
            self.assert_fits_a_phone_at_double_text_size("/guide/form-9 editing the notice")
            card.get_by_role("button", name="單耳").click()
            expect(self.page).to_have_url(f"{self.live_server_url}/guide/form-9#stop-notice")
            expect(card.get_by_role("heading", name="核定公文：單耳、中階型")).to_be_visible()

    # #295 (spec #291 e2e, acceptance 11, 12, 18, 27): the latest questionnaire answered
    # wearing hearing aids; 配戴之後's chapter asks the date, the ear and the subsidy too, the
    # level only once 用身障補助 is chosen. Then 修改 and 還沒開始戴 take it back, all at the
    # chapter's foot (#777; #779: my guide no longer draws the route).
    def test_answering_the_fitting_date_at_its_chapter(self):
        Submission.objects.filter(user__username="guide_e2e").update(wearing_hearing_aid=True)
        self.open(320, 640)
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/guide/after-fitting")
            card = self.main().get_by_role("region", name="看完了嗎？")
            expect(card.get_by_role("group", name="有沒有用身障補助買？")).to_be_visible()
            level = card.get_by_role("group", name="補助的等級是？")
            expect(level).to_be_hidden()
            card.get_by_label("這副助聽器哪一天開始戴？").fill("2026-05-01")
            card.get_by_role("radio", name="雙耳").check()
            card.get_by_role("radio", name="自費或其他補助").check()
            expect(level).to_be_hidden()
            card.get_by_role("radio", name="用身障補助").check()
            expect(level).to_be_visible()
            level.get_by_role("radio", name="中階型").check()
            self.assert_fits_a_phone_at_double_text_size("/guide/after-fitting question card")
            self.double_text(False)
            self.click_mid_screen(card.get_by_role("button", name="儲存"))

            expect(self.page).to_have_url(
                f"{self.live_server_url}/guide/after-fitting#stop-question"
            )
            kept = self.main().get_by_role(
                "region", name="已記下：2026/05/01 開始戴、雙耳、用身障補助、中階型"
            )
            kept.get_by_role("link", name="修改配戴助聽器之後的回答").click()

            expect(kept.get_by_label("這副助聽器哪一天開始戴？")).to_have_value("2026-05-01")
            expect(kept.get_by_role("group", name="補助的等級是？")).to_be_visible()
            self.assert_fits_a_phone_at_double_text_size("/guide/after-fitting editing")
            self.double_text(False)
            self.click_mid_screen(kept.get_by_role("button", name="還沒開始戴"))

            card = self.main().get_by_role("region", name="看完了嗎？")
            expect(card.get_by_label("這副助聽器哪一天開始戴？")).to_have_value("")

    # #296 (spec #291 e2e, acceptance 7, 15): not applying for the 身障補助 and paying for the
    # pair. #779 (spec #774 acceptance 5, 7): my guide keeps its five cards, and once fitted
    # with a first IOI-HA, 配戴與核銷 is 已完成, form 25 not applying to a pair paid otherwise.
    def test_not_applying_for_the_subsidy_keeps_the_five_cards(self):
        user = User.objects.get(username="guide_e2e")
        Submission.objects.filter(user=user).update(wearing_hearing_aid=True)
        AidAndSubsidy.objects.create(user=user, certificate="no_subsidy")
        took_ioi_ha(user, timezone.localdate())  # 配戴之後 needs it (ADR 0074)
        self.open(320, 640)
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/guide")
            expect(self.main().locator(".guide-card")).to_have_count(5)
            stamped = self.main().locator(".guide-card:has(.done-stamp) .guide-card-title")
            expect(stamped).to_have_text(["記錄聽力圖"])

            self.page.goto(f"{self.live_server_url}/guide/after-fitting")
            card = self.main().get_by_role("region", name="看完了嗎？")
            fitted_on = timezone.localdate() - timedelta(days=10)
            card.get_by_label("這副助聽器哪一天開始戴？").fill(fitted_on.isoformat())
            card.get_by_role("radio", name="雙耳").check()
            card.get_by_role("radio", name="自費或其他補助").check()
            self.click_mid_screen(card.get_by_role("button", name="儲存"))
            expect(self.page).to_have_url(
                f"{self.live_server_url}/guide/after-fitting#stop-question"
            )

            self.page.goto(f"{self.live_server_url}/guide")
            cards = self.main().locator(".guide-card")
            expect(cards).to_have_count(5)
            stamped = self.main().locator(".guide-card:has(.done-stamp) .guide-card-title")
            expect(stamped).to_have_text(["記錄聽力圖", "配戴與核銷"])
            self.assert_fits_a_phone_at_double_text_size("/guide without the subsidy")

    # #231 (#218 acceptance 共通): my guide and the six chapters, 320px wide at 200% text,
    # with the worked steps open and a county's hospitals listed.
    def test_pages_fit_a_phone_at_double_text_size(self):
        self.open(320, 640)
        paths = [
            "/guide",
            *(f"/guide/{slug}" for slug in self.CHAPTERS),
            f"/guide/assessment?county={self.COUNTY}",
        ]
        with self.saving_artifacts():
            for path in paths:
                with self.subTest(path=path):
                    self.page.goto(f"{self.live_server_url}{path}")
                    for summary in self.main().locator("details > summary").all():
                        summary.click()
                    expect(self.main().locator("details:not([open])")).to_have_count(0)
                    self.assert_fits_a_phone_at_double_text_size(path)
            with self.subTest(path="/guide signed out"):
                self.context.clear_cookies()
                self.page.goto(f"{self.live_server_url}/guide")
                expect(self.main().get_by_role("link", name="登入", exact=True)).to_be_visible()
                self.assert_fits_a_phone_at_double_text_size("/guide signed out")

    # #258: the route's longest stops at 200% text: 您在這裡 with 資料不足 and its button, then
    # 估算未達門檻 with its link (the setUp audiogram reaches the threshold, so it is changed).
    # #260: then a no-response point, so the ratio's meter says 至少約 and hatches on to 100%.
    def test_route_marks_fit_a_phone_at_double_text_size(self):
        self.open(320, 640)
        points = AudiogramPoint.objects.filter(audiogram__user__username="guide_e2e")
        with self.saving_artifacts():
            with self.subTest(state="too little data"):
                # Both ears within 25 and one unknown: the audiogram cannot tell.
                points.update(db=20)
                points.filter(ear="left", frequency=4000).delete()
                self.page.goto(f"{self.live_server_url}/guide")
                open_audiogram_numbers(self.page)  # #780
                expect(self.main().get_by_role("link", name="修改這張聽力圖")).to_have_count(2)
                self.assert_fits_a_phone_at_double_text_size("/guide too little data")
            with self.subTest(state="not reached"):
                points.filter(ear="right").update(db=30)
                AudiogramPoint.objects.create(
                    audiogram=points.first().audiogram, ear="left", conduction="air",
                    frequency=4000, db=20,
                )  # fmt: skip
                self.page.goto(f"{self.live_server_url}/guide")
                open_audiogram_numbers(self.page)  # #780
                self.main().get_by_text("看完整說明").click()
                # #779: in the fold only; the route's stop that linked it too is gone.
                expect(self.main().get_by_role("link", name="看沒有身障證明時")).to_have_count(1)
                self.assert_fits_a_phone_at_double_text_size("/guide not reached")
            with self.subTest(state="no response"):
                # 40 and 80 dB HL, the left unheard at 4000 Hz: at least about 35.0%.
                points.filter(ear="right").update(db=40)
                points.filter(ear="left").update(db=80)
                points.filter(ear="left", frequency=4000).update(db=DB_MAX["air"], no_response=True)
                self.page.goto(f"{self.live_server_url}/guide")
                open_audiogram_numbers(self.page)  # #780
                threshold = self.main().get_by_role("region", name="身障鑑定門檻")
                expect(threshold).to_contain_text("雙耳障礙比率（估算） 至少約 35.0%")
                expect(threshold.locator(".meter-beyond")).to_have_count(1)
                self.assert_fits_a_phone_at_double_text_size("/guide no response")

    # The meters' lines (25 dB HL, 45%) without a white edge: a bar stopping on the line meets it
    # with no gap, and the line sticks out 0.3rem above and below its track onto the page, where
    # it shows even over the dark blue bar. The last line in a meter runs into its label's.
    # #342: the bars are measured where they end, so with reduced motion, which draws them full
    # at once (GuideMeterFillTest watches them grow).
    def test_meter_lines_stick_out_of_their_tracks_without_a_gap(self):
        self.open(390)
        self.page.emulate_media(reduced_motion="reduce")
        points = AudiogramPoint.objects.filter(audiogram__user__username="guide_e2e")
        measure = """el => {
            const box = selector => {
                const r = el.querySelector(selector).getBoundingClientRect();
                return {left: r.left, right: r.right, top: r.top, bottom: r.bottom};
            };
            return {
                track: box(".meter-track"),
                bar: box(".meter-bar"),
                line: box(".meter-line"),
                shadow: getComputedStyle(el.querySelector(".meter-line")).boxShadow,
                rem: parseFloat(getComputedStyle(document.documentElement).fontSize),
            };
        }"""  # fmt: skip
        # Right and left ear in dB HL, whether the left is unheard at 4000 Hz, the ratio's text,
        # and where the right, left and ratio bars end against their lines.
        states = {
            "25 dB": (25, 25, False, "約 0.0%", ("under", "under", "none")),
            "60 dB": (60, 60, False, "約 52.5%", ("past", "past", "past")),
            "no response": (40, 80, True, "至少約 35.0%", ("past", "past", "short")),
        }
        with self.saving_artifacts():
            for state, (right, left, no_response, ratio, ends) in states.items():
                with self.subTest(state=state):
                    points.filter(ear="right").update(db=right)
                    points.filter(ear="left").update(db=left)
                    if no_response:
                        points.filter(ear="left", frequency=4000).update(
                            db=DB_MAX["air"], no_response=True
                        )
                    self.page.goto(f"{self.live_server_url}/guide")
                    open_audiogram_numbers(self.page)  # #780: the meters' fold
                    threshold = self.main().get_by_role("region", name="身障鑑定門檻")
                    expect(threshold).to_contain_text(f"雙耳障礙比率（估算） {ratio}")
                    expect(threshold.locator(".meter-beyond")).to_have_count(int(no_response))
                    drawings = self.main().locator(".meter-drawing")
                    expect(drawings).to_have_count(3)
                    for drawing, end in zip(drawings.all(), ends, strict=True):
                        found = drawing.evaluate(measure)
                        bar, line, track = found["bar"], found["line"], found["track"]
                        self.assertEqual(found["shadow"], "none")
                        for out in (track["top"] - line["top"], line["bottom"] - track["bottom"]):
                            self.assertAlmostEqual(out, 0.3 * found["rem"], delta=0.5)
                        if end == "under":
                            self.assertGreater(bar["right"], bar["left"])
                            self.assertGreaterEqual(bar["right"], line["left"])
                            self.assertLessEqual(bar["right"], line["right"])
                        elif end == "none":
                            self.assertEqual(bar["right"], bar["left"])
                        elif end == "past":
                            self.assertGreater(bar["right"], line["right"])
                        else:
                            self.assertLess(bar["right"], line["left"])
                    for meter in self.main().locator(".meter").all():
                        line = meter.locator(".meter-line").last.bounding_box()
                        scale = meter.locator(".meter-scale").bounding_box()
                        self.assertGreaterEqual(line["y"] + line["height"], scale["y"])
                        self.assertAlmostEqual(line["x"], scale["x"], delta=0.5)

    def my_guide_opened(self):
        """The 照顧旅程's step 4 done (#744), so its 現在這一步 is the route's stop."""
        user = User.objects.get(username="guide_e2e")
        GuideChapterView.objects.create(user=user, chapter="guide")

    # #261 acceptance 8: the home page's 建議您下一步, 390px wide at 200% text; since #459 the
    # 現在這一步's card. The setUp user has answered nothing, so it is the assessment (ADR 0074)
    # once my guide is opened (#744), its answer card since #745; 沒有, 去找聽力師之前; within 25
    # and missing a frequency, nothing can tell.
    def test_home_next_step_fits_a_phone_at_double_text_size(self):
        self.open(390, 640)
        points = AudiogramPoint.objects.filter(audiogram__user__username="guide_e2e")
        self.my_guide_opened()
        with self.saving_artifacts():
            for state, role, name in (
                ("assessment", "button", "正在申請"),
                ("before you go", "link", "了解須知"),
                ("too little data", "link", "修改這張聽力圖"),
            ):
                with self.subTest(state=state):
                    if state == "before you go":
                        user = User.objects.get(username="guide_e2e")
                        AidAndSubsidy.objects.create(user=user, certificate="no_subsidy")
                    if state == "too little data":
                        points.update(db=20)
                        points.filter(ear="left", frequency=4000).delete()
                    self.page.goto(f"{self.live_server_url}/")
                    card = self.main().locator(".journey-card")
                    expect(card.get_by_role(role, name=name)).to_be_visible()
                    self.page.wait_for_load_state("load")
                    self.page.locator("html").evaluate(
                        "html => html.style.setProperty('font-size', '225%', 'important')"
                    )
                    scroll_width = self.page.evaluate("document.documentElement.scrollWidth")
                    self.assertLessEqual(scroll_width, 390, state)

    # #261 self-review: the action cards (#256) on the result pages, 320px wide at 200% text,
    # keep room for four characters a line in their titles. The home page has none since #459.
    def test_action_card_titles_keep_four_characters_a_line_at_double_text_size(self):
        self.open(320, 640)
        submission = Submission.objects.get(user__username="guide_e2e")
        with self.saving_artifacts():
            for path in (f"/submission/{submission.pk}",):
                with self.subTest(path=path):
                    self.page.goto(f"{self.live_server_url}{path}")
                    titles = self.main().locator(".action-card .link-card-title")
                    expect(titles.first).to_be_visible()
                    self.assert_fits_a_phone_at_double_text_size(path)
                    narrow = titles.evaluate_all(
                        "titles => titles.filter(t => t.getBoundingClientRect().width"
                        " < 4 * parseFloat(getComputedStyle(t).fontSize)).map(t => t.textContent)"
                    )
                    self.assertEqual(narrow, [], path)

    # #261 self-review: the 建議您下一步 box at the same size; a reason ending in 「（45%）。」
    # once ran past its white box. This user is at the assessment (ADR 0074), since #745 its
    # answer card (spec #741 acceptance 57): the question keeps four characters a line, and it
    # and each box keep their words inside, the boxes wrapping a row at a time.
    def test_next_step_reason_keeps_four_characters_a_line_at_double_text_size(self):
        self.open(320, 640)
        self.my_guide_opened()
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/")
            card = self.main().locator(".journey-card .answer-card")
            expect(card.locator("legend")).to_have_text("您有身心障礙證明嗎？")
            self.assert_fits_a_phone_at_double_text_size("/ answer card")
            question = card.locator(".answer-card-words")
            parts = [(question, 4), *((box, 2) for box in card.locator(".answer-choice").all())]
            for part, chars in parts:
                room = part.evaluate(
                    "e => ({chars: e.clientWidth / parseFloat(getComputedStyle(e).fontSize),"
                    " overflow: e.scrollWidth - e.clientWidth, words: e.textContent})"
                )
                self.assertGreaterEqual(room["chars"], chars, room["words"])
                self.assertLessEqual(room["overflow"], 0, room["words"])

    # #745 (spec #741 acceptance 12, 14, 58): the certificate answered on the home page's card,
    # with JavaScript and without: the stamp and 接著往下一站, which moves on only when pressed.
    def test_answering_the_certificate_on_the_home_card(self):
        user = User.objects.get(username="guide_e2e")
        self.my_guide_opened()
        answers = ((True, "有", "九號表"), (False, "沒有", "去找聽力師之前"))
        for javascript, answer, next_stop in answers:
            with self.subTest(javascript=javascript):
                AidAndSubsidy.objects.filter(user=user).delete()
                self.context = self.browser.new_context(
                    viewport={"width": 390, "height": 900}, java_script_enabled=javascript
                )
                self.context.add_cookies([self.cookie])
                self.context.tracing.start(screenshots=True, snapshots=True)
                self.page = self.context.new_page()
                self.addCleanup(self.context.close)
                with self.saving_artifacts():
                    self.page.goto(f"{self.live_server_url}/")
                    card = self.main().locator(".journey-card")
                    box = card.get_by_role("button", name=answer, exact=True)
                    box.click()
                    expect(self.page).to_have_url(
                        f"{self.live_server_url}/?done=assessment#journey-now"
                    )
                    expect(card.locator(".done-stamp")).to_have_text("已完成")
                    expect(box).to_have_attribute("aria-pressed", "true")
                    card.get_by_role("link", name=f"接著往下一站：{next_stop}").click()
                    # #751: the card is the hero card on top, its title an h2.
                    expect(card.get_by_role("heading", level=2)).to_contain_text(next_stop)
                    expect(card.locator(".done-stamp")).to_have_count(0)

    # #778 (spec #774 acceptance 23): the notice's three on the home page's card, one at a time
    # without JavaScript on a 320px phone, the focus on each new question, never via my guide.
    def test_answering_the_notice_s_three_on_the_home_card(self):
        user = User.objects.get(username="guide_e2e")
        self.my_guide_opened()
        AidAndSubsidy.objects.create(user=user, certificate="yes", form_9_done=True)
        self.context = self.browser.new_context(
            java_script_enabled=False, viewport={"width": 320, "height": 640}
        )
        self.context.add_cookies([self.cookie])
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.addCleanup(self.context.close)
        self.page = self.context.new_page()
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/")
            card = self.main().locator(".journey-card")
            expect(card.get_by_role("heading", level=2)).to_have_text("等待核定公文")
            card.get_by_role("button", name="是 已經收到").click()

            expect(self.page).to_have_url(f"{self.live_server_url}/#journey-question")
            ears = card.get_by_role("group", name="核定的是單耳還是雙耳？")
            expect(ears).to_be_focused()
            expect(card.locator(".answer-card-so-far")).to_have_text("✓ 已經收到核定公文")
            self.assert_fits_a_phone_at_double_text_size("/ the notice's ears")
            ears.get_by_role("button", name="雙耳", exact=True).click()

            level = card.get_by_role("group", name="補助的等級是？")
            expect(level).to_be_focused()
            expect(card.locator(".answer-card-so-far")).to_have_text("✓ 已經收到核定公文、雙耳")
            self.assert_fits_a_phone_at_double_text_size("/ the notice's level")
            level.get_by_role("button", name="中階型", exact=True).click()

            expect(self.page).to_have_url(f"{self.live_server_url}/?done=notice#journey-now")
            expect(card.locator(".done-stamp")).to_have_text("已完成")
            chosen = card.get_by_role("button", name="中階型", exact=True)
            expect(chosen).to_have_attribute("aria-pressed", "true")
            card.get_by_role("link", name="接著往下一站：去找聽力師之前").click()
            expect(card.get_by_role("heading", level=2)).to_have_text("去找聽力師之前")
        aid = AidAndSubsidy.objects.get(user=user)
        self.assertEqual((aid.notice_received, aid.approved_ears, aid.level), (True, "both", "mid"))

    # #779 (spec #774, ADR 0077): the 引導卡 slide up once as they come into view, only when
    # motion is welcome; nothing turns them by itself.
    def test_the_cards_slide_up_only_without_reduced_motion(self):
        self.open(390)
        with self.saving_artifacts():
            for motion, animation in (("reduce", "none"), ("no-preference", "play-once-slide-up")):
                with self.subTest(motion=motion):
                    self.page.emulate_media(reduced_motion=motion)
                    self.page.goto(f"{self.live_server_url}/guide")
                    cards = self.main().locator(".guide-cards")
                    cards.evaluate(
                        "el => el.scrollIntoView({block: 'center', behavior: 'instant'})"
                    )
                    expect(cards).to_have_attribute("data-in-view", "")
                    first = self.main().locator(".guide-card").first
                    expect(first).to_have_css("animation-name", animation)
                    initial_scroll = cards.evaluate("el => el.scrollLeft")
                    self.page.wait_for_timeout(1500)
                    self.assertEqual(cards.evaluate("el => el.scrollLeft"), initial_scroll)

    # #218 acceptance 章節頁 5: my guide's links into form 9 land on their sections.
    def test_form_9_anchors_jump_to_their_sections(self):
        self.open(390, 640)
        with self.saving_artifacts():
            for anchor, heading in (
                ("reapply", "用了幾年可以換新的？"),
                ("without-certificate", "沒有身障證明怎麼辦？"),
            ):
                with self.subTest(anchor=anchor):
                    self.page.goto(f"{self.live_server_url}/guide/form-9#{anchor}")
                    expect(self.main().get_by_role("heading", name=heading)).to_be_in_viewport()

    def test_form_9_anchor_lands_when_fonts_arrive_after_the_jump(self):
        """On a slow phone the fonts arrive after the jump and rewrap the lines above."""
        self.open(390, 640)
        held = []
        self.context.route(re.compile(r"\.woff2?$"), lambda route: held.append(route))
        with self.saving_artifacts():
            self.page.goto(
                f"{self.live_server_url}/guide/form-9#reapply", wait_until="domcontentloaded"
            )
            wait_until(self.page, "window.scrollY > 0")
            for route in held:
                route.continue_()
            wait_until(self.page, "document.fonts.status === 'loaded'")
            # The heading is on screen for a moment as the scroll passes it; wait until it stops.
            wait_until(
                self.page,
                "() => { const still = scrollY === window.lastY; window.lastY = scrollY; "
                "return still; }",
                polling=200,
            )
            # At the top, where the jump puts it, not just somewhere on screen: just under the
            # header, which stays there since #748 (the target's scroll-margin-top).
            heading = self.main().get_by_role("heading", name="用了幾年可以換新的？")
            margin = self.page.evaluate(
                "parseFloat(getComputedStyle(document.getElementById('reapply')).scrollMarginTop)"
            )
            self.assertGreater(margin, 0)
            self.assertLess(abs(heading.bounding_box()["y"] - margin), 10)
            # Jumps within the page, once loaded, still scroll smoothly.
            expect(self.page.locator("html")).to_have_css("scroll-behavior", "smooth")

    def test_reduced_motion_keeps_jumps_instant_after_loading(self):
        self.open(390, 640)
        with self.saving_artifacts():
            self.page.emulate_media(reduced_motion="reduce")
            self.page.goto(f"{self.live_server_url}/guide/form-9#reapply")
            html = self.page.locator("html")
            expect(html).to_have_class(re.compile(r"\bsmooth-scroll\b"))
            expect(html).to_have_css("scroll-behavior", "auto")


class CountUpTest(SavesFailureArtifacts, OnAPhone, StaticLiveServerTestCase):
    """Spec #741 (ticket #747, ADR 0077, acceptance 54-56): the home page's days to the next
    screening count up from 0 once, in view; a screen reader reads the end value throughout;
    reduced motion shows the end value at once. A score is shown as it is (ADR 0077 since
    2026-11-21). The page's clock stands still, and steps only when told."""

    fixtures = ("questions_fixture.json",)
    START = datetime(2026, 11, 21, 12, tzinfo=ZoneInfo("Asia/Taipei"))
    SHOWN = "n => getComputedStyle(n, '::after').content"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def setUp(self):
        # Every HHIE-S item 4 points: 總分 40.
        user = consented_user(username="count_up_e2e")
        hhie_s = Questionnaire.objects.get(code="hhie-s")
        self.record = Submission.objects.create(
            user=user, questionnaire=hhie_s, wearing_hearing_aid=False
        )
        Answer.objects.bulk_create(
            Answer(submission=self.record, question=question, score=4)
            for question in hhie_s.questions.all()
        )
        self.client.force_login(user)
        self.cookie = {
            "name": settings.SESSION_COOKIE_NAME,
            "value": self.client.cookies[settings.SESSION_COOKIE_NAME].value,
            "url": self.live_server_url,
        }

    def open(self, reduced_motion):
        self.context = self.browser.new_context(
            viewport={"width": 390, "height": 844}, reduced_motion=reduced_motion
        )
        self.context.add_cookies([self.cookie])
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.page = self.context.new_page()
        self.addCleanup(self.context.close)
        self.page.clock.install(time=self.START)
        self.page.clock.pause_at(self.START + timedelta(seconds=1))
        self.page.goto(f"{self.live_server_url}/")
        self.days = self.main().locator(".journey-tiles .countdown-gauge-days")
        self.number = self.days.locator("[data-count-up]")
        self.number.scroll_into_view_if_needed()

    def assert_reads_the_end_value(self):
        today = timezone.localdate()
        days = (add_months(today, 6) - today).days
        expect(self.number).to_have_text(str(days))
        expect(self.days).to_match_aria_snapshot(f"- paragraph: 還有 {days} 天")

    def test_the_days_count_up_once_and_read_as_their_end_value(self):
        with self.saving_artifacts():
            self.open("no-preference")
            expect(self.number).to_have_attribute("data-in-view", "")
            self.assertIn('"0"', self.number.evaluate(self.SHOWN))
            # The text is hidden while the count is drawn over it.
            expect(self.number).to_have_css("-webkit-text-fill-color", "rgba(0, 0, 0, 0)")
            self.assert_reads_the_end_value()

            self.page.clock.run_for(450)
            shown = int(self.number.get_attribute("data-count-now"))
            self.assertTrue(0 < shown < int(self.number.text_content()), shown)
            self.assertIn(f'"{shown}"', self.number.evaluate(self.SHOWN))
            self.assert_reads_the_end_value()

            self.page.clock.run_for(1000)
            expect(self.number).to_have_attribute("data-count-done", "")
            self.assertEqual(self.number.evaluate(self.SHOWN), "none")
            expect(self.number).not_to_have_css("-webkit-text-fill-color", "rgba(0, 0, 0, 0)")
            self.assert_reads_the_end_value()

            # Scrolled away and back: it does not count again.
            self.page.mouse.wheel(0, 3000)
            self.page.clock.run_for(100)
            self.page.mouse.wheel(0, -3000)
            self.page.clock.run_for(100)
            expect(self.number).not_to_have_attribute("data-count-now", re.compile(".*"))
            self.assertEqual(self.number.evaluate(self.SHOWN), "none")

    def test_the_result_page_s_score_does_not_count(self):
        with self.saving_artifacts():
            self.open("no-preference")
            self.page.goto(f"{self.live_server_url}/submission/{self.record.pk}")
            score = self.main().locator("#result-score")
            expect(score).to_match_aria_snapshot("- paragraph: 總分 40 分（滿分 40）")
            expect(self.main().locator("[data-count-up]")).to_have_count(0)

    def test_reduced_motion_shows_the_end_value_at_once(self):
        with self.saving_artifacts():
            self.open("reduce")
            expect(self.number).to_have_attribute("data-count-done", "")
            expect(self.number).not_to_have_attribute("data-count-now", re.compile(".*"))
            self.assertEqual(self.number.evaluate(self.SHOWN), "none")
            expect(self.number).not_to_have_css("-webkit-text-fill-color", "rgba(0, 0, 0, 0)")
            self.assert_reads_the_end_value()


class FamilyZoneHomeTest(SavesFailureArtifacts, OnAPhone, StaticLiveServerTestCase):
    """#427 (spec #426): the way from a new visitor's home page to 家人專區, on a phone."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def setUp(self):
        self.context = self.browser.new_context(viewport={"width": 320, "height": 640})
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.page = self.context.new_page()
        self.addCleanup(self.context.close)

    def test_new_visitor_walks_from_the_home_card_to_the_zone(self):
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/")
            # Spec #655 (#673): the visitor's home has a door to the zone, not a text link.
            self.main().get_by_role("link", name=re.compile("^擔心家人的聽力")).click()
            expect(self.page).to_have_url(f"{self.live_server_url}/family")
            expect(self.main().get_by_role("heading", level=1)).to_have_text("家人專區")
            current = self.page.get_by_role("navigation", name="主要導覽").locator(
                '[aria-current="page"]'
            )
            expect(current).to_have_text("了解")
            # #469: rows to other pages (#487: the hearing loss simulator); readability batch 2
            # moved 陪伴配戴助聽器's fold row to the hearing aids page; spec #655 (#675) put the
            # three family pages in a group of their own on top, so eight.
            zone = self.main().get_by_role("navigation", name="專區內容")
            entries = zone.get_by_role("link")
            expect(entries).to_have_count(8)
            expect(zone.locator("summary")).to_have_count(0)
            for entry in entries.all():
                with self.subTest(entry=entry.inner_text()):
                    self.assertGreaterEqual(entry.bounding_box()["height"], 44)
            # The line under a title is words to read: at least the 18px body text's 1rem.
            note = zone.get_by_text("情境題與溝通重點")
            root = self.page.evaluate(
                "parseFloat(getComputedStyle(document.documentElement).fontSize)"
            )
            size = note.evaluate("el => parseFloat(getComputedStyle(el).fontSize)")
            self.assertGreaterEqual(size, root)

    def test_new_user_home_card_is_big_enough_to_touch_and_read(self):
        client = Client()
        client.force_login(consented_user(username="zone_card_e2e"))
        self.context.add_cookies(
            [
                {
                    "name": settings.SESSION_COOKIE_NAME,
                    "value": client.cookies[settings.SESSION_COOKIE_NAME].value,
                    "url": self.live_server_url,
                }
            ]
        )
        # #459: the 空狀態首頁's text link 我是家人 (mockup #458 A); since the owner's 2026-11-27
        # walkthrough the visitor's door.
        words = "擔心家人的聽力"
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/")
            expect(self.main().get_by_role("link", name="我是家人", exact=True)).to_have_count(0)
            card = self.main().get_by_role("link", name=words, exact=True)
            self.assertGreaterEqual(card.bounding_box()["height"], 44)
            root = self.page.evaluate(
                "parseFloat(getComputedStyle(document.documentElement).fontSize)"
            )
            size = card.get_by_text(words).evaluate(
                "el => parseFloat(getComputedStyle(el).fontSize)"
            )
            self.assertGreaterEqual(size, root)

    def test_old_jump_link_lands_on_its_section(self):
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/family#urgent-title")
            wait_until(self.page, LANDED_UNDER_THE_HEADER, arg="urgent-title")


class LoadingIndicatorTest(SavesFailureArtifacts, OnAPhone, StaticLiveServerTestCase):
    """ADR 0027 (A3 and C1 on the loading comparison page) in a real browser, with the site's
    script and styles (timings and exceptions: page-loading.test.js)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def open(self, reduced_motion="no-preference"):
        self.context = self.browser.new_context(
            viewport={"width": 390, "height": 844}, reduced_motion=reduced_motion
        )
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.page = self.context.new_page()
        self.addCleanup(self.context.close)

    def stay_on_this_page(self):
        # Listeners on window run after page-loading.js's on document: the wait starts, but the
        # browser never leaves, so this page can still be read (a page being left cannot).
        self.page.evaluate(
            """() => {
                addEventListener("click", (event) => {
                    if (event.target.closest("a")) event.preventDefault();
                });
                addEventListener("submit", (event) => event.preventDefault());
            }"""
        )

    def wait_for_learn(self):
        self.page.goto(f"{self.live_server_url}/")
        self.stay_on_this_page()
        nav = self.page.get_by_role("navigation", name="主要導覽")
        nav.get_by_role("link", name="了解").click()
        expect(self.page.locator("html")).to_have_class(re.compile(r"\bpage-loading\b"))
        expect(self.page.get_by_role("status").filter(has_text="載入中…")).to_be_visible()

    def send_login(self):
        self.page.goto(f"{self.live_server_url}/login")
        self.stay_on_this_page()
        self.main().get_by_label("使用者名稱").fill("someone")
        self.main().get_by_label("密碼", exact=True).fill("secret")
        self.main().get_by_role("button", name="登入").click()
        button = self.main().get_by_role("button", name="送出中…")
        expect(button).to_be_disabled()
        return button.locator(".spinner")

    def test_bar_and_spinner_move_while_waiting(self):
        self.open()
        with self.saving_artifacts():
            self.wait_for_learn()
            bar = self.page.locator(".page-loading-bar")
            expect(bar).to_have_css("animation-name", "loading-slide")
            expect(bar).to_have_css("animation-iteration-count", "8")
            spinner = self.send_login()
            expect(spinner).to_be_visible()
            expect(spinner).to_have_css("animation-name", "loading-appear, loading-spin")

    def test_reduced_motion_keeps_the_bar_still_and_drops_the_spinner(self):
        self.open(reduced_motion="reduce")
        with self.saving_artifacts():
            self.wait_for_learn()
            bar = self.page.locator(".page-loading-bar")
            expect(bar).to_be_visible()
            expect(bar).to_have_css("animation-name", "none")
            expect(self.send_login()).to_be_hidden()


class SiteHeaderTest(SavesFailureArtifacts, OnAPhone, StaticLiveServerTestCase):
    """#748 (spec #741 acceptance 35, 38, 39, story 51; ADR 0079): the header's avatar and the
    frosted back button scrolling brings. It took over the home-screen app's 上一頁 (spec
    phase10_pwa_back_refresh.md acceptance 1-4, 12 and 13; gestures are in Vitest)."""

    # Pretends to be the iPhone home-screen app; Chromium cannot emulate display-mode.
    STANDALONE = "Object.defineProperty(Navigator.prototype, 'standalone', { get: () => true });"
    FROSTED_AVATAR = "rgba(238, 243, 250, 0.88)"
    # Questionnaires enough for the list to scroll.
    fixtures = ("questions_fixture.json",)

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def sign_in_as(self, username):
        self.client.force_login(consented_user(username=username))
        self.cookie = {
            "name": settings.SESSION_COOKIE_NAME,
            "value": self.client.cookies[settings.SESSION_COOKIE_NAME].value,
            "url": self.live_server_url,
        }

    def setUp(self):
        self.sign_in_as("header_e2e")

    def open(self, width=390, height=640, javascript=True, standalone=False):
        self.context = self.browser.new_context(
            viewport={"width": width, "height": height}, java_script_enabled=javascript
        )
        self.context.add_cookies([self.cookie])
        if standalone:
            self.context.add_init_script(self.STANDALONE)
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.page = self.context.new_page()
        self.addCleanup(self.context.close)

    def header(self):
        return self.page.get_by_role("banner")

    def brand(self):
        return self.header().get_by_role("link", name="聽伴")

    def avatar(self):
        return self.header().get_by_role("button", name="帳號選單：header_e2e")

    def scroll_to(self, y):
        self.page.evaluate("y => scrollTo({ top: y, behavior: 'instant' })", y)

    # 38, and the owner (2026-11-21): the back button shows from the start before the name;
    # scrolled, the name goes, the button stays where it was and turns frosted.
    def test_back_button_before_the_name_turns_frosted_when_scrolled(self):
        self.open()
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/learn")
            # By class: a role locator skips hidden elements, so it would pass "hidden" unfound.
            back, brand = self.header().locator(".site-back"), self.header().locator(".site-brand")
            expect(brand).to_be_visible()
            expect(back).to_be_visible()
            expect(back).to_have_accessible_name("回首頁")
            at_top = back.bounding_box()
            self.assertLess(at_top["x"] + at_top["width"], brand.bounding_box()["x"])
            expect(back).to_have_css("background-color", "rgb(238, 245, 252)")
            expect(self.avatar()).to_have_text("H")
            expect(self.avatar()).to_have_css("background-color", "rgb(238, 245, 252)")
            # A ring shows where the keyboard is.
            self.page.keyboard.press("Tab")
            self.page.keyboard.press("Tab")
            expect(back).to_be_focused()
            self.assertNotEqual(back.evaluate("el => getComputedStyle(el).outlineStyle"), "none")
            back.blur()
            self.scroll_to(400)
            expect(back).to_be_visible()
            expect(brand).to_be_hidden()
            self.assertEqual(back.bounding_box(), at_top)
            expect(self.avatar()).to_have_css("background-color", self.FROSTED_AVATAR)
            expect(back).to_have_css("backdrop-filter", re.compile("blur"))
            # It floats over the page: the header stays at the top with no white band.
            expect(self.header()).to_have_css("position", "sticky")
            expect(self.header()).to_have_css("background-color", "rgba(0, 0, 0, 0)")
            for button in (back, self.avatar()):
                box = button.bounding_box()
                self.assertGreaterEqual(box["width"], 44)
                self.assertGreaterEqual(box["height"], 44)
                self.assertGreaterEqual(box["y"], 0)
            self.scroll_to(0)
            expect(brand).to_be_visible()
            expect(back).to_be_visible()
            expect(self.avatar()).to_have_css("background-color", "rgb(238, 245, 252)")

    # The owner (2026-11-21): no back button on the home page, at the top or scrolled.
    def test_home_page_has_no_back_button(self):
        self.open()
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/")
            expect(self.brand()).to_be_visible()
            expect(self.header().locator(".site-back")).to_have_count(0)
            self.scroll_to(400)
            expect(self.header()).to_have_attribute("data-scrolled", "")
            expect(self.header().locator(".site-back")).to_have_count(0)
            expect(self.avatar()).to_have_css("background-color", self.FROSTED_AVATAR)

    # Spec #741 at acceptance (2026-11-21, compare-avatar-menu.html A): the avatar opens a small
    # menu of 帳號設定 and 登出.
    def menu(self):
        return self.header().locator("#site-account-menu")

    def test_avatar_menu_opens_closes_and_logs_out(self):
        self.open()
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/learn")
            expect(self.menu()).to_be_hidden()
            self.avatar().click()
            expect(self.menu()).to_be_visible()
            expect(self.avatar()).to_have_attribute("aria-expanded", "true")
            expect(self.menu().locator(".site-account-name")).to_have_text("header_e2e")
            settings_link = self.menu().get_by_role("link", name="帳號設定")
            expect(settings_link).to_be_focused()
            log_out = self.menu().get_by_role("button", name="登出")
            for item in (settings_link, log_out):
                self.assertGreaterEqual(item.bounding_box()["height"], 55.5)
            # The owner's addition to spec #741 (Codex cross review, item 5): 登出 in red, the
            # site's severe colour #8f2a12 (ADR 0007's exception for removal).
            expect(log_out).to_have_css("color", "rgb(143, 42, 18)")
            self.page.keyboard.press("Escape")
            expect(self.menu()).to_be_hidden()
            expect(self.avatar()).to_be_focused()
            self.avatar().click()
            self.page.get_by_role("main").get_by_role("heading", level=1).click()
            expect(self.menu()).to_be_hidden()
            expect(self.avatar()).to_have_attribute("aria-expanded", "false")
            self.avatar().click()
            self.avatar().click()
            expect(self.menu()).to_be_hidden()
            self.avatar().click()
            self.menu().get_by_role("button", name="登出").click()
            expect(self.page).to_have_url(f"{self.live_server_url}/")
            expect(self.page.get_by_role("status").filter(has_text="已登出。")).to_be_visible()
            expect(self.header().get_by_role("link", name="登入")).to_be_visible()
            expect(self.header().locator(".site-avatar")).to_have_count(0)

    def test_avatar_menu_leads_to_account_settings(self):
        self.open()
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/learn")
            self.avatar().click()
            self.menu().get_by_role("link", name="帳號設定").click()
            expect(self.page).to_have_url(f"{self.live_server_url}/account")

    # Scrolled, the avatar is frosted and still opens its menu over the page.
    def test_avatar_menu_opens_from_the_frosted_header(self):
        self.open()
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/learn")
            self.scroll_to(400)
            expect(self.header()).to_have_attribute("data-scrolled", "")
            expect(self.avatar()).to_have_css("background-color", self.FROSTED_AVATAR)
            self.avatar().click()
            expect(self.menu()).to_be_visible()
            self.menu().get_by_role("link", name="帳號設定").click()
            expect(self.page).to_have_url(f"{self.live_server_url}/account")

    # 39: from another page of the site it goes back there, in the browser or the home-screen
    # app (whose own 上一頁 it replaced).
    def test_back_button_returns_to_the_previous_page_of_the_site(self):
        for standalone in (False, True):
            with self.subTest(standalone=standalone):
                self.open(standalone=standalone)
                self.context.add_init_script(REVEAL_WATCH)
                with self.saving_artifacts():
                    self.page.goto(f"{self.live_server_url}/learn")
                    nav = self.page.get_by_role("navigation", name="主要導覽")
                    nav.get_by_role("link", name="問卷").click()
                    expect(self.page).to_have_url(f"{self.live_server_url}/questionnaire_list")
                    # The URL changes as the page starts: scrolled before it has loaded, a slow
                    # machine scrolled a page not all there yet.
                    self.page.wait_for_load_state("load")
                    # load comes while the tab pill still slides (about 0.25s): over the page
                    # the slide takes every press, so the click missed the back button, and
                    # Playwright's retry scrolled it into view: back to the top, where it hides.
                    wait_until(
                        self.page,
                        "window.revealed && (window.revealed !== 'transition' || window.settled)",
                    )
                    self.scroll_to(400)
                    expect(self.header()).to_have_attribute("data-scrolled", "")
                    self.header().get_by_role("link", name="回上一頁").click()
                    expect(self.page).to_have_url(f"{self.live_server_url}/learn")

    # 39: opened straight from outside (LINE, a bookmark), it goes home.
    def test_back_button_goes_home_when_opened_from_outside(self):
        self.open()
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/learn")
            self.scroll_to(400)
            self.header().get_by_role("link", name="回首頁").click()
            expect(self.page).to_have_url(f"{self.live_server_url}/")

    # Spec #741 at acceptance: without JavaScript the avatar stays a link to account settings.
    def test_without_javascript_the_avatar_is_a_link_to_account_settings(self):
        self.open(javascript=False)
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/learn")
            expect(self.header().get_by_role("button", name="帳號選單：header_e2e")).to_be_hidden()
            expect(self.menu()).to_be_hidden()
            self.header().get_by_role("link", name="帳號設定：header_e2e").click()
            expect(self.page).to_have_url(f"{self.live_server_url}/account")
            expect(self.page.get_by_role("main").get_by_role("button", name="登出")).to_be_visible()

    # Story 51: without JavaScript it is a link home, beside the name.
    def test_without_javascript_the_back_button_is_a_link_home(self):
        self.open(javascript=False)
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/learn")
            back = self.header().get_by_role("link", name="回首頁")
            expect(back).to_be_visible()
            expect(self.brand()).to_be_visible()
            # Nothing floats without JavaScript, so the header scrolls away with the page.
            expect(self.header()).to_have_css("position", "static")
            back.click()
            expect(self.page).to_have_url(f"{self.live_server_url}/")

    # Spec phase10 acceptance 12, 13 and #741 acceptance 57: a phone at double text size keeps the
    # name and the avatar on one line inside the screen, scrolled or not. With the back button
    # before the name (the owner, 2026-11-21) the name gives way where the three cannot share the
    # line, as it does scrolled; the home page has no back button and keeps it.
    def test_header_fits_a_phone_at_double_text_size(self):
        self.sign_in_as("family_shared_phone_account_for_grandma_and_grandpa_lin")
        for signed_in, path, has_brand in (
            (True, "/my_hearing", False),
            (True, "/", True),
            (False, "/learn", False),
        ):
            with self.subTest(path=path, signed_in=signed_in):
                self.open(width=320, height=640)
                if not signed_in:
                    self.context.clear_cookies()
                with self.saving_artifacts():
                    self.page.goto(f"{self.live_server_url}{path}")
                    self.double_text()
                    self.assert_header_on_one_line(has_brand)

    def assert_header_on_one_line(self, has_brand):
        start = self.header().locator(".site-header-start > :visible")
        end = self.header().locator(":is(.site-avatar, .site-login):visible")
        for y in (0, 600):
            with self.subTest(scrolled=y):
                self.scroll_to(y)
                if has_brand and y == 0:
                    expect(self.brand()).to_be_visible()
                else:
                    expect(self.brand()).to_be_hidden()
                right = end.bounding_box()
                for left in [item.bounding_box() for item in start.all()]:
                    self.assertGreaterEqual(left["x"], 0)
                    self.assertLessEqual(left["x"] + left["width"], right["x"])
                    self.assertLess(right["y"], left["y"] + left["height"])
                self.assertLessEqual(right["x"] + right["width"], 320)
                self.assertLessEqual(
                    self.page.evaluate("document.documentElement.scrollWidth"), 320
                )


class BottomTabsTest(SavesFailureArtifacts, OnAPhone, StaticLiveServerTestCase):
    """#271 (spec #268): the four signed-in tabs, at 200% text and without JavaScript."""

    # #748 (spec #741 P1): 問卷 for 篩檢.
    TABS = ("首頁", "問卷", "紀錄", "了解")

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def setUp(self):
        self.user = consented_user(username="bottom_tabs_e2e")
        self.client.force_login(self.user)
        self.cookie = {
            "name": settings.SESSION_COOKIE_NAME,
            "value": self.client.cookies[settings.SESSION_COOKIE_NAME].value,
            "url": self.live_server_url,
        }

    def open(self, width, height=900, javascript=True, signed_in=True):
        self.context = self.browser.new_context(
            viewport={"width": width, "height": height}, java_script_enabled=javascript
        )
        if signed_in:
            self.context.add_cookies([self.cookie])
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.page = self.context.new_page()
        self.addCleanup(self.context.close)

    def nav(self):
        return self.page.get_by_role("navigation", name="主要導覽")

    def click_through(self, nav, links):
        for name, path in links:
            with self.subTest(link=name):
                nav.get_by_role("link", name=name, exact=True).click()
                expect(self.page).to_have_url(f"{self.live_server_url}{path}")

    def add_audiogram(self):
        audiogram = Audiogram.objects.create(user=self.user, tested_on=date(2026, 10, 1))
        # Right ear 中重度, left ear 資料不足: the longest level label.
        AudiogramPoint.objects.bulk_create(
            AudiogramPoint(audiogram=audiogram, ear="right", conduction="air", frequency=f, db=60)
            for f in (500, 1000, 2000, 4000)
        )

    # The audiogram card (owner's pick A): at normal text the date sits beside the thumbnail as
    # before; at 200% text it drops under the thumbnail, and the date and levels stay inside the
    # card on both phones.
    def test_audiogram_card_moves_its_thumbnail_up_at_double_text_size(self):
        self.add_audiogram()
        box = (
            "e => { const r = e.getBoundingClientRect(); "
            "return [r.left, r.right, r.top, r.bottom]; }"
        )
        for width in (320, 390):
            self.open(width, 640)
            with self.saving_artifacts():
                self.page.goto(f"{self.live_server_url}/audiograms")
                self.page.wait_for_load_state("load")
                card = self.main().locator(".link-card")
                thumbnail = card.locator(".audiogram-thumbnail")
                date_text = card.locator(".link-card-body strong")
                with self.subTest(width=width, text="normal"):
                    self.assertLessEqual(thumbnail.evaluate(box)[1], date_text.evaluate(box)[0])
                # 2 x the site's 112.5% base, as in assert_fits_a_phone_at_double_text_size.
                self.page.locator("html").evaluate(
                    "html => html.style.setProperty('font-size', '225%', 'important')"
                )
                with self.subTest(width=width, text="200%"):
                    self.assertLessEqual(
                        self.page.evaluate("document.documentElement.scrollWidth"), width
                    )
                    self.assertLessEqual(thumbnail.evaluate(box)[3], date_text.evaluate(box)[2])
                    left, right, _, _ = card.evaluate(box)
                    for part in (date_text, *card.locator(".level-badge").all()):
                        part_left, part_right, _, _ = part.evaluate(box)
                        self.assertGreaterEqual(part_left, left, part.inner_text())
                        self.assertLessEqual(part_right, right, part.inner_text())

    # Acceptance: at 390px and 200% text each tab's words take one line and stay on the screen.
    # Not 320px: there a tab is about 62px wide and two characters at 200% need about 63px.
    def test_tabs_stay_on_one_line_at_double_text_size(self):
        self.open(390)
        with self.saving_artifacts():
            for path in ("/my_hearing", "/audiograms", "/learn"):
                with self.subTest(path=path):
                    self.page.goto(f"{self.live_server_url}{path}")
                    self.page.wait_for_load_state("load")
                    # 2 x the site's 112.5% base, as in assert_fits_a_phone_at_double_text_size.
                    self.page.locator("html").evaluate(
                        "html => html.style.setProperty('font-size', '225%', 'important')"
                    )
                    # A range has one client rect per line its words take.
                    labels = (
                        self.nav()
                        .locator("a span")
                        .evaluate_all(
                            """spans => spans.map(span => {
                            const range = document.createRange();
                            range.selectNodeContents(span);
                            const box = span.getBoundingClientRect();
                            return [span.textContent, range.getClientRects().length,
                                    box.left >= 0 && box.right <= innerWidth];
                        })"""
                        )
                    )
                    self.assertEqual(labels, [[tab, 1, True] for tab in self.TABS])

    def test_tabs_change_page_without_javascript(self):
        tabs = (
            ("問卷", "/questionnaire_list", None),
            ("紀錄", "/my_hearing", "我的紀錄"),
            ("了解", "/learn", "了解聽伴"),
            ("首頁", "/", None),
        )
        self.open(390, javascript=False)
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/learn")
            for name, path, heading in tabs:
                with self.subTest(tab=name):
                    self.nav().get_by_role("link", name=name, exact=True).click()
                    expect(self.page).to_have_url(f"{self.live_server_url}{path}")
                    if heading:
                        expect(self.main().get_by_role("heading", level=1)).to_have_text(heading)

    # #748 (spec #741 P9): the same four signed out; 紀錄 asks to log in first.
    def test_signed_out_tabs_change_page_without_javascript(self):
        self.open(390, javascript=False, signed_in=False)
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/")
            self.click_through(
                self.nav(),
                (
                    ("問卷", "/questionnaire_list"),
                    ("了解", "/learn"),
                    ("紀錄", "/login?next=/my_hearing"),
                    ("首頁", "/"),
                ),
            )


class MoreYouCanDoTest(SavesFailureArtifacts, StaticLiveServerTestCase):
    """Ticket #160 acceptance 2 and 3: what was the home page's "您還可以", since #459 a row of
    text links under the 照顧旅程 (spec #453 acceptance 18), in and out of the app."""

    fixtures = ("questions_fixture.json",)
    LINKS = ("印聽力報告", "分享給家人", "加到手機主畫面")

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def setUp(self):
        user = consented_user(username="more_e2e")
        hhie_s = Questionnaire.objects.get(code="hhie-s")
        submission = Submission.objects.create(
            user=user, questionnaire=hhie_s, wearing_hearing_aid=False
        )
        Answer.objects.bulk_create(
            Answer(submission=submission, question=question, score=2)
            for question in hhie_s.questions.all()
        )
        self.client.force_login(user)
        self.cookie = {
            "name": settings.SESSION_COOKIE_NAME,
            "value": self.client.cookies[settings.SESSION_COOKIE_NAME].value,
            "url": self.live_server_url,
        }

    def open_home(self, standalone, javascript=True):
        self.context = self.browser.new_context(
            viewport={"width": 412, "height": 900}, java_script_enabled=javascript
        )
        self.context.add_cookies([self.cookie])
        if standalone:
            self.context.add_init_script(SiteHeaderTest.STANDALONE)
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.page = self.context.new_page()
        self.addCleanup(self.context.close)
        self.page.goto(f"{self.live_server_url}/")
        return self.page.locator("main .home-links").get_by_role("link")

    def test_home_screen_app_hides_add_to_home(self):
        links = self.open_home(standalone=True)
        with self.saving_artifacts():
            # Role locators skip hidden elements, so the last link is gone.
            expect(links).to_have_text(list(self.LINKS[:-1]))
            expect(self.page.locator("main [data-hide-in-app]")).to_be_hidden()

    # #195: the account page's "加到手機主畫面" row hides in the app the same way.
    def test_home_screen_app_hides_add_to_home_on_account_settings(self):
        self.open_home(standalone=True)
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/account")
            # #471 (mockup #470 account A): one group with the data rows since.
            rows = self.page.get_by_role("region", name="家人與資料").get_by_role("link")
            expect(rows.locator(".link-card-title")).to_have_text(
                ["分享報告給家人", "家人專區：溝通與陪伴", "下載我的資料", "隱私權說明"]
            )

    def test_browser_tab_and_no_javascript_show_every_card(self):
        for standalone, javascript in ((False, True), (True, False)):
            with self.subTest(standalone=standalone, javascript=javascript):
                links = self.open_home(standalone=standalone, javascript=javascript)
                with self.saving_artifacts():
                    expect(links).to_have_text(list(self.LINKS))


class GettingOnTheHomeScreenTest(SavesFailureArtifacts, StaticLiveServerTestCase):
    """The first-time home page's way to the add-to-home steps, and the icon the phone then
    shows. #471 (mockup #458 ⑪): a text link in the visitor's 空狀態首頁, as for a signed-in user
    without records, so on every width; still not in the home-screen app."""

    TITLE = "加到手機主畫面"
    # Share of the icon's width and height the white bird takes, and how far from the middle it
    # reaches. icon.svg says how each file is exported; re-exporting apple-touch-icon.png at the
    # scale in the drawing itself would shrink the bird without changing the image's size.
    MEASURE_BIRD = """async (src) => {
      const image = new Image();
      image.src = src;
      await image.decode();
      const size = image.width;
      const canvas = document.createElement("canvas");
      canvas.width = canvas.height = size;
      const context = canvas.getContext("2d");
      context.drawImage(image, 0, 0);
      const { data } = context.getImageData(0, 0, size, size);
      let left = size, right = 0, reach = 0;
      for (let y = 0; y < size; y++) {
        for (let x = 0; x < size; x++) {
          const i = (y * size + x) * 4;
          if (data[i] > 240 && data[i + 1] > 240 && data[i + 2] > 240) {
            left = Math.min(left, x);
            right = Math.max(right, x);
            reach = Math.max(reach, Math.hypot(x + 0.5 - size / 2, y + 0.5 - size / 2));
          }
        }
      }
      return { width: (right - left + 1) / size, reach: reach / size };
    }"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def open_home(self, width, standalone=False):
        self.context = self.browser.new_context(viewport={"width": width, "height": 800})
        if standalone:
            self.context.add_init_script(SiteHeaderTest.STANDALONE)
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.page = self.context.new_page()
        self.addCleanup(self.context.close)
        self.page.goto(f"{self.live_server_url}/")
        return self.page.locator("main .home-links").get_by_role("link", name=self.TITLE)

    def test_phone_browser_shows_it_under_the_doors_and_it_opens_the_steps(self):
        card = self.open_home(390)
        with self.saving_artifacts():
            expect(card).to_be_visible()
            # Spec #655 (#673): under the two doors, which took 開始篩檢's place.
            last_door = self.page.locator("main .home-door").last
            self.assertGreater(card.bounding_box()["y"], last_door.bounding_box()["y"])
            card.click()
            expect(self.page).to_have_url(f"{self.live_server_url}/add_to_home")

    def test_home_screen_app_hides_it(self):
        for width, standalone in ((390, True),):
            with self.subTest(width=width, standalone=standalone):
                card = self.open_home(width, standalone=standalone)
                with self.saving_artifacts():
                    expect(self.page.locator("main .home-door").first).to_be_visible()
                    expect(card).to_have_count(0)

    def measure_bird(self, name):
        return self.page.evaluate(
            self.MEASURE_BIRD, f"{self.live_server_url}/static/screening/pwa/{name}"
        )

    def test_iphone_icon_fills_more_than_android_and_android_stays_in_its_safe_zone(self):
        self.open_home(390)
        with self.saving_artifacts():
            iphone = self.measure_bird("apple-touch-icon.png")
            self.assertGreater(iphone["width"], 0.7)
            for name in ("icon-192.png", "icon-512.png"):
                with self.subTest(name=name):
                    android = self.measure_bird(name)
                    self.assertGreater(android["width"], 0.6)
                    # Android's maskable safe zone: a circle 80% of the icon wide.
                    self.assertLessEqual(android["reach"], 0.4)


class StyleInBrowserTest(SavesFailureArtifacts, StaticLiveServerTestCase):
    """#123: style rules measured as the browser computes them, whatever produced the CSS."""

    fixtures = ("questions_fixture.json",)
    TEXT = "rgb(29, 29, 31)"  # Primary ink, #1d1d1f
    PRIMARY = "rgb(0, 102, 204)"
    PRIMARY_HOVER = "rgb(0, 82, 163)"
    PRIMARY_ACTIVE = "rgb(0, 68, 136)"
    ERROR = "rgb(143, 42, 18)"  # #149: the severe level colour, darkened to 7:1
    # ADR 0043: a white page, P3's pale grey footer, thin grey lines in place of boxes.
    WHITE = "rgb(255, 255, 255)"
    SURFACE = "rgb(245, 245, 247)"
    LINE = "rgb(224, 224, 224)"
    FOCUS_RING = "rgba(0, 113, 227, 0.45) 0px 0px 0px 4.5px"
    # S1 (ADR 0043): a rounded square, 0.7778rem at the 18px base.
    BUTTON_RADIUS = "9999px"
    # (level, scores, background, text colour)
    BANNERS = (
        ("normal", (0,) * 10, "rgb(227, 244, 236)", "rgb(20, 87, 60)"),
        ("mild_to_moderate", (2,) * 6 + (0,) * 4, "rgb(255, 244, 214)", "rgb(112, 72, 0)"),
        ("severe", (4,) * 10, "rgb(254, 236, 231)", ERROR),
        ("unknown", (2,) * 10, "rgb(245, 245, 247)", TEXT),
    )

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def setUp(self):
        self.user = consented_user(username="style_e2e", password="style-e2e-pass")
        self.hhie_s = Questionnaire.objects.get(code="hhie-s")
        self.client.force_login(self.user)
        self.cookie = {
            "name": settings.SESSION_COOKIE_NAME,
            "value": self.client.cookies[settings.SESSION_COOKIE_NAME].value,
            "url": self.live_server_url,
        }

    def open(self, signed_in=True, width=1024, javascript=True, motion=False, touch=False):
        # Reduced motion turns off colour transitions, so a style is read at its final value; the
        # header wave tests turn motion back on. Touch is a phone without a mouse.
        self.context = self.browser.new_context(
            viewport={"width": width, "height": 900},
            java_script_enabled=javascript,
            reduced_motion="no-preference" if motion else "reduce",
            has_touch=touch,
            is_mobile=touch,
        )
        if signed_in:
            self.context.add_cookies([self.cookie])
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.page = self.context.new_page()
        self.addCleanup(self.context.close)

    def style(self, locator, prop):
        return locator.evaluate("(el, prop) => getComputedStyle(el)[prop]", prop)

    def submission(self, questionnaire, scores, wearing=False):
        record = Submission.objects.create(
            user=self.user, questionnaire=questionnaire, wearing_hearing_aid=wearing
        )
        Answer.objects.bulk_create(
            Answer(submission=record, question=question, score=score)
            for question, score in zip(questionnaire.questions.all(), scores, strict=True)
        )
        return record

    LOAD_FONT_WEIGHTS = """async () => {
        const loads = [400, 700].map(
            (weight) => document.fonts.load(`${weight} 18px "Noto Sans TC"`, "聽力"),
        );
        // A missing weight would load the nearest one instead, so each face's weight is checked.
        const faces = await Promise.all(loads);
        return faces.map((list) => list.map((face) => face.weight));
    }"""

    def test_body_font_comes_from_our_own_host(self):
        # #181, ADR 0014, ADR 0080: Noto Sans TC in 400 and 700, and no request leaves for Google
        # Fonts or cdnjs (the privacy notice lists neither).
        own_host = urlparse(self.live_server_url).netloc
        for signed_in, path in ((False, "/"), (False, "/register"), (True, "/my_hearing")):
            with self.subTest(path=path):
                self.open(signed_in=signed_in)
                requests = []
                self.page.on("request", lambda request, seen=requests: seen.append(request))
                self.page.goto(f"{self.live_server_url}{path}")
                loaded = self.page.evaluate(self.LOAD_FONT_WEIGHTS)
                for weight, faces in zip(("400", "700"), loaded, strict=True):
                    self.assertTrue(faces)
                    self.assertEqual(set(faces), {weight})
                self.assertTrue(
                    self.style(self.page.locator("body"), "fontFamily").startswith('"Noto Sans TC"')
                )
                hosts = {urlparse(r.url).netloc for r in requests if r.url.startswith("http")}
                self.assertEqual(hosts, {own_host})
                font_files = [r for r in requests if r.url.endswith(".woff2")]
                self.assertTrue(font_files)
                for request in font_files:
                    self.assertEqual(request.response().status, 200)

    def test_tailwind_theme_preserves_original_design_values(self):
        # Independent values from pre-migration styles.css (#124); inspect built CSS in a browser.
        self.open(signed_in=False)
        self.page.goto(f"{self.live_server_url}/privacy")
        expected = {
            "--color-primary": "#0066cc",
            "--color-primary-hover": "#0052a3",
            "--color-primary-active": "#004488",
            "--color-body": "#1d1d1f",
            "--color-heading": "#1d1d1f",
            "--color-footer": "#333333",
            # #149: the three level colours darkened to 7:1; their backgrounds unchanged.
            "--color-normal": "#14573c",
            "--color-normal-bg": "#e3f4ec",
            "--color-mild": "#704800",
            "--color-mild-bg": "#fff4d6",
            "--color-severe": "#8f2a12",
            "--color-severe-bg": "#feece7",
            "--color-surface": "#f5f5f7",
            "--color-brand-soft": "#eef5fc",
            "--color-brand-selected": "#e6f0fb",
            "--color-pull": "#e6f0fb",
            "--color-border": "#d2d2d7",
            "--color-border-subtle": "#e0e0e0",
            "--color-border-strong": "#8a94a3",
            "--color-input-border": "#6c757d",
            "--container-content": "40rem",
            "--container-form": "30rem",
            "--root-font-size": "112.5%",
            "--spacing-touch": "2.75rem",
            "--radius-button": "9999px",
            "--radius-badge": "1rem",
            "--radius-tab": "9999px",
            "--shadow-input-focus": "0 0 0 0.25rem rgba(0, 113, 227, 0.25)",
            "--color-focus-ring": "rgba(0, 113, 227, 0.45)",
            "--color-muted": "#4a5460",
            "--color-line": "#e0e0e0",
            "--color-line-strong": "#8a94a3",
            "--shadow-lifted": "none",
            "--radius-large": "1rem",
            "--radius-medium": "0.6111rem",
            "--radius-pill": "9999px",
            "--color-gradient-start": "#0066cc",
            "--color-gradient-end": "#0071e3",
        }
        # The CSS minifier rewrites .5rem and rgba() to shorter equivalent values. Let the
        # browser resolve both independent literals and tokens through the same CSS property.
        pairs = self.page.evaluate(
            """expected => Object.entries(expected).map(([name, value]) => {
                const property = name.startsWith('--color-') ? 'color'
                    : name.startsWith('--shadow-') ? 'boxShadow'
                    : name.startsWith('--radius-') ? 'borderTopLeftRadius'
                    : name === '--root-font-size' ? 'fontSize' : 'maxWidth';
                const el = document.createElement('div');
                document.body.append(el);
                el.style[property] = value;
                const literal = getComputedStyle(el)[property];
                el.style[property] = `var(${name})`;
                const token = getComputedStyle(el)[property];
                el.remove();
                return [name, literal, token];
            })""",
            expected,
        )
        for name, literal, token in pairs:
            with self.subTest(token=name):
                self.assertEqual(token, literal)
        self.assertEqual(self.style(self.page.locator("html"), "fontSize"), "18px")
        self.assertEqual(self.style(self.page.locator("main > article"), "maxWidth"), "1008px")

    def test_heading_classes_and_muted_text_look_as_before(self):
        # T1 (#454, ADR 0043): a page title is 28px and a section title (.h4) 22px at any width,
        # bold and dark, with no bar beside them; .text-body (the body text colour) as before
        # (#124). Since #749 the page title is the bird's bubble's: line height 1.35, no margin.
        self.open(javascript=False)
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/questionnaire_list")
            title = self.page.locator("h1.bird-title")
            self.assertGreaterEqual(float(self.style(title, "fontSize").removesuffix("px")), 21.9)
            self.assertEqual(self.style(title, "marginBottom"), "0px")
            self.assertIn(self.style(title, "fontWeight"), ("600", "700"))
            self.assertEqual(
                self.styles(title, "color", "borderLeftWidth", "paddingLeft"),
                {
                    "color": self.TEXT,
                    "borderLeftWidth": "0px",
                    "paddingLeft": "0px",
                },
            )
            self.page.goto(f"{self.live_server_url}/privacy")
            self.assertEqual(self.style(self.page.locator("p.text-body"), "color"), self.TEXT)
            # #471: the open 先看重點's title, the other sections being folded rows.
            section = self.page.locator("h2.h4", has_text="先看重點")
            self.assertEqual(
                self.styles(section, "fontSize", "fontWeight", "color", "borderLeftWidth"),
                {
                    "fontSize": "21.9996px",
                    "fontWeight": "700",
                    "color": "rgb(29, 29, 31)",
                    "borderLeftWidth": "0px",
                },
            )

    def styles(self, locator, *props):
        return {prop: self.style(locator, prop) for prop in props}

    def size(self, locator):
        box = locator.bounding_box()
        return box["width"], box["height"]

    def audiogram(self, tested_on):
        audiogram = Audiogram.objects.create(user=self.user, tested_on=tested_on)
        AudiogramPoint.objects.bulk_create(
            AudiogramPoint(audiogram=audiogram, ear=ear, conduction="air", frequency=f, db=40)
            for ear in ("right", "left")
            for f in (500, 1000, 2000, 4000)
        )
        return audiogram

    def test_buttons_keep_their_colours_size_and_focus_ring(self):
        # S1 (#454, ADR 0043) on the 18px root: a rounded square, bold, a large button's words
        # 20px; a solid button's border is clear, an outline button white inside its blue line.
        large = {
            "padding": "9px 22.5px",
            "fontSize": "19.9998px",
            "borderTopLeftRadius": self.BUTTON_RADIUS,
        }
        regular = {
            "padding": "6.75px 18px",
            "fontSize": "18px",
            "borderTopLeftRadius": self.BUTTON_RADIUS,
        }
        clear = "rgba(0, 0, 0, 0)"
        white = "rgb(255, 255, 255)"
        cases = (
            # (path, signed in, button role, name, expected styles, focus ring colour)
            (
                "/login",
                False,
                "button",
                "登入",
                {
                    **large,
                    "backgroundColor": self.PRIMARY,
                    "color": white,
                    "borderTopColor": clear,
                },
                "rgba(0, 113, 227, 0.45)",
            ),
            (
                "/login",
                False,
                "link",
                "註冊新帳號",
                {
                    **large,
                    "backgroundColor": white,
                    "color": self.PRIMARY,
                    "borderTopColor": self.PRIMARY,
                },
                "rgba(0, 113, 227, 0.45)",
            ),
            (
                "/account",
                True,
                "button",
                "登出",
                # A blue outline on the white header since the brand refresh.
                {
                    **regular,
                    "backgroundColor": white,
                    "color": self.PRIMARY,
                    "borderTopColor": self.PRIMARY,
                },
                "rgba(0, 113, 227, 0.45)",
            ),
            (
                "/account/delete",
                True,
                "button",
                "刪除帳號",
                # #471 (mockup #470 D4): the level red, white on it at 8.4:1.
                {
                    **large,
                    "backgroundColor": "rgb(143, 42, 18)",
                    "color": white,
                    "borderTopColor": "rgb(143, 42, 18)",
                },
                "rgba(143, 42, 18, 0.5)",
            ),
            (
                "/audiograms/new",
                True,
                "button",
                "清除剛標的點",
                {
                    **large,
                    "backgroundColor": clear,
                    "color": "rgb(74, 84, 96)",
                    "borderTopColor": "rgb(74, 84, 96)",
                    "opacity": "0.65",
                    "pointerEvents": "none",
                },
                None,
            ),
        )
        with self.saving_artifacts():
            for path, signed_in, role, name, expected, ring in cases:
                with self.subTest(button=name):
                    self.open(signed_in=signed_in)
                    if path == "/audiograms/new":
                        audiogram_step(self.page, self.live_server_url, 2)
                    else:
                        self.page.goto(f"{self.live_server_url}{path}")
                    area = self.page if name == "登出" else self.page.get_by_role("main")
                    button = area.get_by_role(role, name=name, exact=True)
                    self.assertEqual(self.styles(button, *expected), expected)
                    width, height = self.size(button)
                    self.assertGreaterEqual(width, 44)
                    # #453 acceptance 32: a button is at least 56px tall.
                    self.assertGreaterEqual(height, 55.5)
                    if ring:
                        button.focus()
                        self.assertTrue(button.evaluate("el => el.matches(':focus-visible')"))
                        self.assertEqual(
                            self.style(button, "boxShadow"), f"{ring} 0px 0px 0px 4.5px"
                        )
            # Pages tidy-up: a link inside a sentence reads as plain text, yet its tap area is
            # still 44px tall and its line no taller than the paragraph's other lines.
            with self.subTest(link="下載我的資料"):
                self.open(signed_in=True)
                self.page.goto(f"{self.live_server_url}/account/delete")
                link = self.page.get_by_role("main").get_by_role(
                    "link", name="下載我的資料", exact=True
                )
                self.assertEqual(
                    self.styles(link, "color", "textDecorationLine", "backgroundColor"),
                    {
                        "color": self.PRIMARY,
                        "textDecorationLine": "underline",
                        "backgroundColor": clear,
                    },
                )
                self.assertGreaterEqual(self.size(link)[1], 44)
                # A stretched line would make the paragraph no whole number of lines tall (#471:
                # it is a 提示框, so its padding is left out).
                lines = link.locator("..").evaluate(
                    "p => (p.clientHeight - parseFloat(getComputedStyle(p).paddingTop)"
                    " - parseFloat(getComputedStyle(p).paddingBottom))"
                    " / parseFloat(getComputedStyle(p).lineHeight)"
                )
                self.assertAlmostEqual(lines, round(lines), delta=0.05)

    def test_button_hover_and_press_colours(self):
        # The outline variant whose hover and press colours the site set itself; the primary
        # button's states are in test_primary_button_states_follow_choice_c (#139).
        cases = (("link", "註冊新帳號", self.PRIMARY, self.PRIMARY_HOVER),)
        self.open(signed_in=False)
        with self.saving_artifacts():
            for role, name, hover, pressed in cases:
                with self.subTest(button=name):
                    self.page.goto(f"{self.live_server_url}/login")
                    button = self.page.get_by_role("main").get_by_role(role, name=name)
                    button.hover()
                    self.assertEqual(self.style(button, "backgroundColor"), hover)
                    self.assertEqual(self.style(button, "color"), "rgb(255, 255, 255)")
                    self.page.mouse.down()
                    self.assertEqual(self.style(button, "backgroundColor"), pressed)
                    self.assertEqual(self.style(button, "borderTopColor"), pressed)
                    self.page.mouse.up()

    def test_form_fields_keep_their_size_and_focus_ring(self):
        # Regular fields meet --spacing-touch (2.75rem = 49.5px at 18px root, Batch 2 a11y fix),
        # so every input and select clears the 44px touch target on phones.
        # The login and register pages chose thicker, taller fields (2026-10-23), so the regular
        # field is measured on the delete-account page.
        primary_ring = "rgba(0, 113, 227, 0.25) 0px 0px 0px 4.5px"
        # #272: every field edge is --color-input-border (4.7:1 on white); min-height meets the
        # 44px touch target (--spacing-touch = 2.75rem = 49.5px).
        border = "rgb(108, 117, 125)"
        self.audiogram(date(2026, 9, 28))
        with self.saving_artifacts():
            self.open()
            self.page.goto(f"{self.live_server_url}/account/delete")
            password = self.page.get_by_label("請輸入密碼確認")
            self.assertEqual(self.size(password)[1], 49.5)
            self.assertEqual(
                self.styles(
                    password,
                    "padding",
                    "borderTopWidth",
                    "borderTopColor",
                    "borderTopLeftRadius",
                    "color",
                ),
                {
                    "padding": "6.75px 13.5px",
                    "borderTopWidth": "1px",
                    "borderTopColor": border,
                    "borderTopLeftRadius": "10.9998px",  # --radius-medium (0.6111rem)
                    "color": self.TEXT,
                },
            )
            self.assertEqual(
                self.style(self.page.locator("label.form-label").first, "marginBottom"), "9px"
            )
            password.focus()
            self.assertEqual(self.style(password, "borderTopColor"), self.PRIMARY)
            self.assertEqual(self.style(password, "boxShadow"), primary_ring)

            # Login and register: 3.25rem tall, a 2px dark edge, room on the left for the icon.
            self.open(signed_in=False)
            self.page.goto(f"{self.live_server_url}/login")
            username = self.page.get_by_label("使用者名稱")
            self.assertEqual(self.size(username)[1], 58.5)
            self.assertEqual(
                self.styles(
                    username,
                    "padding",
                    "borderTopWidth",
                    "borderTopColor",
                    "borderTopLeftRadius",
                    "fontSize",
                    "color",
                ),
                {
                    "padding": "6.75px 13.5px 6.75px 54px",
                    "borderTopWidth": "2px",
                    "borderTopColor": border,
                    "borderTopLeftRadius": "10.9998px",
                    "fontSize": "22.5px",
                    "color": self.TEXT,
                },
            )
            username.focus()
            self.assertEqual(self.style(username, "borderTopColor"), self.PRIMARY)
            self.assertEqual(self.style(username, "boxShadow"), primary_ring)

            self.page.goto(f"{self.live_server_url}/register")
            group = self.page.locator(".input-group")
            year, field, unit = group.locator("> *").all()
            self.assertEqual(self.style(group, "display"), "flex")
            self.assertEqual(
                self.styles(
                    year,
                    "backgroundColor",
                    "borderTopColor",
                    "padding",
                    "borderTopLeftRadius",
                    "borderTopRightRadius",
                ),
                {
                    "backgroundColor": "rgb(248, 249, 250)",
                    "borderTopColor": border,
                    "padding": "6.75px 13.5px",
                    "borderTopLeftRadius": "10.9998px",
                    "borderTopRightRadius": "0px",
                },
            )
            # The 2px edges overlap by 2px, so the joins are no thicker than the outside.
            self.assertEqual(
                self.styles(field, "borderTopLeftRadius", "borderTopRightRadius", "marginLeft"),
                {"borderTopLeftRadius": "0px", "borderTopRightRadius": "0px", "marginLeft": "-2px"},
            )
            self.assertEqual(
                self.styles(unit, "borderTopLeftRadius", "borderTopRightRadius", "marginLeft"),
                {
                    "borderTopLeftRadius": "0px",
                    "borderTopRightRadius": "10.9998px",
                    "marginLeft": "-2px",
                },
            )
            self.assertEqual({self.size(part)[1] for part in (year, field, unit)}, {58.5})

            self.open()
            audiogram_step(self.page, self.live_server_url, 2)
            self.page.get_by_text("用數值輸入").click()
            select = self.page.get_by_label("右耳氣導 500 Hz", exact=True)
            self.assertEqual(self.size(select)[1], 49.5)
            self.assertEqual(
                self.styles(select, "borderTopWidth", "borderTopColor"),
                {
                    "borderTopWidth": "1px",
                    "borderTopColor": border,
                },
            )
            self.assertEqual(self.style(select, "padding"), "6.75px 40.5px 6.75px 13.5px")
            self.assertIn("svg", self.style(select, "backgroundImage"))
            select.focus()
            self.assertEqual(self.style(select, "borderTopColor"), self.PRIMARY)
            self.assertEqual(self.style(select, "boxShadow"), primary_ring)
            mask = self.page.get_by_label("右耳氣導 500 Hz 遮蔽")
            self.assertEqual(self.size(mask), (27, 27))
            self.assertEqual(self.style(mask, "opacity"), "0.5")
            self.assertEqual(self.style(mask, "borderTopColor"), border)
            self.assertEqual(
                self.styles(mask.locator(".."), "minHeight", "paddingLeft"),
                {"minHeight": "49.5px", "paddingLeft": "0px"},
            )
            select.select_option("20")
            mask.focus()
            self.assertEqual(self.style(mask, "borderTopColor"), self.PRIMARY)
            self.assertEqual(self.style(mask, "boxShadow"), primary_ring)
            mask.check()
            self.assertEqual(self.style(mask, "backgroundColor"), self.PRIMARY)
            # #199: the date is step 1.
            self.page.get_by_role("button", name="上一步").click()
            # The 2026-11-14 walkthrough (mockup 12A): the 民國 year box, inside 民國…年, so its
            # corners are the group's.
            date_field = self.page.get_by_label("民國年")
            self.assertEqual(
                self.styles(date_field, "padding", "fontSize", "borderTopWidth", "borderTopColor"),
                {
                    # Half an em each side, so three digits fit a narrow box.
                    "padding": "9px 11.25px",
                    "fontSize": "22.5px",
                    "borderTopWidth": "1px",
                    "borderTopColor": border,
                },
            )
            self.assertGreaterEqual(self.size(date_field)[1], 44)

            # #272: the guide's county picker, the one large select.
            self.page.goto(f"{self.live_server_url}/guide/assessment")
            self.assertEqual(
                self.styles(self.page.locator("#county"), "borderTopWidth", "borderTopColor"),
                {"borderTopWidth": "1px", "borderTopColor": border},
            )

            # #202: the compare page picks with radio cards in 舊 and 新 rows, not selects; each
            # row is a full touch target.
            self.audiogram(date(2026, 10, 5))
            self.page.goto(f"{self.live_server_url}/audiograms/compare")
            for row in self.page.locator(".compare-pick > summary").all():
                self.assertGreaterEqual(self.size(row)[1], 44)

    def test_cards_tables_alerts_and_lists_look_as_before(self):
        first = self.audiogram(date(2026, 9, 28))
        self.audiogram(date(2026, 10, 5))
        with self.saving_artifacts():
            self.open()
            self.page.goto(f"{self.live_server_url}/audiograms/{first.pk}")
            table = self.page.locator("table.table").first
            self.assertEqual(self.style(table, "marginBottom"), "18px")
            # Inside a fold since #465 (a box dropdown since the pages tidy-up): as wide as the
            # fold's content.
            self.page.get_by_role("main").locator("summary", has_text="標記的數值").click()
            inner = table.locator("..").evaluate(
                "el => { const s = getComputedStyle(el);"
                " return el.clientWidth - parseFloat(s.paddingLeft) - parseFloat(s.paddingRight); }"
            )
            self.assertEqual(self.size(table)[0], inner)
            cell = table.locator("th").first
            self.assertEqual(
                self.styles(cell, "padding", "borderBottomWidth", "borderBottomColor", "color"),
                {
                    "padding": "9px",
                    "borderBottomWidth": "1px",
                    "borderBottomColor": "rgb(224, 224, 224)",
                    "color": "rgb(0, 0, 0)",
                },
            )

            self.page.goto(f"{self.live_server_url}/audiograms/compare?a={first.pk}&b={first.pk}")
            warning = self.page.get_by_role("alert").filter(has_text="請選兩張不同的聽力圖")
            self.assertEqual(
                self.styles(
                    warning,
                    "color",
                    "backgroundColor",
                    "borderTopColor",
                    "padding",
                    "borderTopLeftRadius",
                    "marginBottom",
                ),
                {
                    "color": "rgb(112, 72, 0)",
                    "backgroundColor": "rgb(255, 244, 214)",
                    "borderTopColor": "rgb(249, 221, 150)",
                    "padding": "18px 18px 18px 49.5px",
                    "borderTopLeftRadius": "10.9998px",
                    "marginBottom": "18px",
                },
            )

            audiogram_step(self.page, self.live_server_url, 4)
            self.page.get_by_role("button", name="存檔").click()
            danger = self.page.get_by_role("alert").filter(has_text="請至少標記一個點")
            self.assertEqual(
                self.styles(danger, "color", "backgroundColor", "borderTopColor"),
                {
                    "color": "rgb(143, 42, 18)",
                    "backgroundColor": "rgb(254, 236, 231)",
                    "borderTopColor": "rgb(246, 195, 179)",
                },
            )

            self.open(javascript=False)
            self.page.goto(f"{self.live_server_url}/questionnaire/{self.hhie_s.pk}")
            # Skip the browser's required check to reach the server's list of unanswered questions.
            self.page.evaluate("document.getElementById('answer-form').noValidate = true")
            self.page.get_by_role("button", name="送出").click()
            unanswered = self.page.locator("#error-summary ul")
            self.assertEqual(
                self.styles(unanswered, "paddingLeft", "listStyleType"),
                {"paddingLeft": "0px", "listStyleType": "none"},
            )
            # #272: each question's own error has the warning mark too, not the red alone.
            question_error = self.page.locator(".field-error").first
            self.assertEqual(self.style(question_error, "fontWeight"), "700")
            self.assertIn(
                "data:image/svg+xml",
                question_error.evaluate("el => getComputedStyle(el, '::before').maskImage"),
            )

    def test_screen_reader_only_text_is_hidden_but_read(self):
        self.open(signed_in=False)
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/login")
            skip = self.page.get_by_role("link", name="跳到主要內容")
            self.assertEqual(self.size(skip), (1, 1))
            self.assertEqual(self.style(skip, "clip"), "rect(0px, 0px, 0px, 0px)")
            self.page.keyboard.press("Tab")
            expect(skip).to_be_focused()
            width, height = self.size(skip)
            self.assertGreater(width, 44)
            self.assertGreater(height, 44)
            self.assertEqual(self.style(skip, "clip"), "auto")

    def test_text_primary_and_error_colours(self):
        self.open(signed_in=False)
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/privacy")
            self.assertEqual(self.style(self.page.locator("body"), "color"), self.TEXT)
            muted = self.page.get_by_text(re.compile(r"^第 \d+ 版，.*更新$"))
            self.assertEqual(self.style(muted, "color"), self.TEXT)
            self.page.goto(f"{self.live_server_url}/login")
            submit = self.page.get_by_role("button", name="登入")
            self.assertEqual(self.style(submit, "backgroundColor"), self.PRIMARY)
            self.page.get_by_label("使用者名稱").fill("nobody")
            # exact: the 顯示 button's name, 顯示密碼, holds 密碼 as well.
            self.page.get_by_label("密碼", exact=True).fill("not-the-password")
            submit.click()
            error = self.page.locator("#login_error")
            expect(error).to_be_visible()
            self.assertEqual(self.style(error, "color"), self.ERROR)

    def test_a_wrong_entry_turns_the_field_red_and_marks_the_message(self):
        # #272: the field shows the error too, and the message has a warning mark, so neither
        # rests on the red alone. The field keeps its size.
        self.open()
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/account/delete")
            self.page.get_by_label("請輸入密碼確認").fill("not-the-password")
            self.page.get_by_role("main").get_by_role("button", name="刪除帳號").click()
            error = self.page.locator("#id_password_error p")
            expect(error).to_have_text("密碼不正確")
            # Focused again by autofocus; the red stays while the person types.
            password = self.page.get_by_label("請輸入密碼確認")
            self.assertEqual(
                self.styles(password, "borderTopColor", "backgroundColor"),
                {"borderTopColor": self.ERROR, "backgroundColor": "rgb(254, 236, 231)"},
            )
            self.assertEqual(self.size(password)[1], 49.5)
            self.assertEqual(self.style(error, "fontWeight"), "700")
            self.assertIn(
                "data:image/svg+xml",
                error.evaluate("el => getComputedStyle(el, '::before').maskImage"),
            )

    def test_result_banner_colours(self):
        unconfigured = Questionnaire.objects.create(
            questionnaire_name="Unknown", code="unconfigured"
        )
        Question.objects.bulk_create(
            Question(
                questionnaire=unconfigured,
                question_text=f"題目{n}",
                question_number=n,
                category=Category.EMOTIONAL,
            )
            for n in range(1, 11)
        )
        self.enterContext(register(fake_definition("unconfigured")))
        self.open()
        with self.saving_artifacts():
            for level, scores, _background, colour in self.BANNERS:
                with self.subTest(level=level):
                    unknown = level == "unknown"
                    record = self.submission(unconfigured if unknown else self.hhie_s, scores)
                    logs = (
                        self.assertLogs("screening.scoring", "ERROR") if unknown else nullcontext()
                    )
                    with logs:
                        self.page.goto(f"{self.live_server_url}/submission/{record.pk}")
                    banner = self.page.locator(f".result-banner-{level}")
                    expect(banner).to_be_visible()
                    self.assertEqual(self.style(banner, "color"), colour)
                    self.assertEqual(self.style(banner, "backgroundColor"), "rgba(0, 0, 0, 0)")

    # #756 (ADR 0078, canvas TrendA): the trend chart writes each level's short name in its
    # band, in the level's text colour on the band's pale colour.
    def test_trend_level_names_keep_their_colours(self):
        self.submission(self.hhie_s, (2,) * 10)
        self.open()
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/my_hearing?questionnaire=hhie-s")
            names = self.page.locator("#trend-plot .trend-band-name")
            expect(names).to_have_text(["極輕微", "輕到中度", "顯著"])
            bands = self.page.locator("#trend-plot .recharts-reference-area-rect")
            for i, (level, _, background, colour) in enumerate(self.BANNERS[:3]):
                with self.subTest(level=level):
                    self.assertEqual(self.style(names.nth(i), "fill"), colour)
                    self.assertEqual(self.style(bands.nth(i), "fill"), background)
                    self.assertEqual(self.style(names.nth(i), "fontWeight"), "700")

    # Without JavaScript the score block (#465, its 最近一次 was the trend summary's) stays and
    # the chart's box, which would stay empty, hides.
    def test_trend_summary_shows_without_javascript(self):
        self.submission(self.hhie_s, (2,) * 10)
        self.open(javascript=False)
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/my_hearing?questionnaire=hhie-s")
            expect(self.page.locator(".records-score")).to_be_visible()
            expect(self.page.locator("#trend-plot")).to_be_hidden()

    # #126: the badge's class is built from the level code, as the banner's is.
    def test_level_badge_colours(self):
        for _, scores, _, _ in self.BANNERS[:3]:
            self.submission(self.hhie_s, scores)
        Audiogram.objects.create(user=self.user, tested_on=date(2026, 9, 28))
        self.open()
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/my_hearing?questionnaire=hhie-s")
            for level, _, background, colour in self.BANNERS:
                if level == "unknown":
                    # An audiogram with no points has no degree on either ear; #465: its badges
                    # are on the list, the audiogram page shows ear blocks.
                    self.page.goto(f"{self.live_server_url}/audiograms")
                with self.subTest(level=level):
                    badge = self.page.locator(f".level-badge-{level}").first
                    expect(badge).to_be_visible()
                    self.assertEqual(self.style(badge, "color"), colour)
                    self.assertEqual(self.style(badge, "backgroundColor"), background)
                    # Spec #741 (the owner at acceptance): a level's tag has no frame.
                    self.assertEqual(self.style(badge, "borderTopWidth"), "0px")

    # Spec #741 (the owner at acceptance; Codex cross review, item 4): an audiogram's source tag
    # (a self test's) has no frame either.
    def test_the_audiogram_source_tag_has_no_frame(self):
        audiogram = Audiogram.objects.create(
            user=self.user, tested_on=date(2026, 10, 1), source="self_test"
        )
        AudiogramPoint.objects.bulk_create(
            AudiogramPoint(audiogram=audiogram, ear=ear, conduction="air", frequency=f, db=30)
            for ear in ("right", "left")
            for f in (500, 1000, 2000, 4000)
        )
        self.open()
        with self.saving_artifacts():
            for path in ("/audiograms", f"/audiograms/{audiogram.pk}"):
                with self.subTest(path=path):
                    self.page.goto(f"{self.live_server_url}{path}")
                    tag = self.page.get_by_role("main").locator(".source-tag").first
                    expect(tag).to_have_text("自我測試")
                    sides = ("Top", "Right", "Bottom", "Left")
                    widths = [self.style(tag, f"border{side}Width") for side in sides]
                    self.assertEqual(widths, ["0px"] * 4)

    # #149: each level's text reaches 7:1 on its soft background and on white.
    def test_level_text_reaches_7_to_1_on_its_soft_background_and_on_white(self):
        records = {
            level: self.submission(self.hhie_s, scores) for level, scores, _, _ in self.BANNERS[:3]
        }
        self.open()
        with self.saving_artifacts():
            for level, record in records.items():
                self.page.goto(f"{self.live_server_url}/submission/{record.pk}")
                banner = self.page.locator(f".result-banner-{level}")
                expect(banner).to_be_visible()
                with self.subTest(page="result", level=level):
                    # #750: the level's short name, large.
                    text = self.style(banner.locator(".result-level-short"), "color")
                    self.assertGreaterEqual(self.lowest_contrast(text, self.SURFACE), 7)
                    self.assertGreaterEqual(self.lowest_contrast(text, self.WHITE), 7)
            self.page.goto(f"{self.live_server_url}/my_hearing?questionnaire=hhie-s")
            names = self.page.locator("#trend-plot .trend-band-name")
            expect(names).to_have_count(3)
            bands = self.page.locator("#trend-plot .recharts-reference-area-rect")
            # #756: the chart's level names sit in their bands, bottom band first, as records.
            for i, level in enumerate(records):
                badge = self.page.locator(f".level-badge-{level}").first
                expect(badge).to_be_visible()
                with self.subTest(page="my_hearing badge", level=level):
                    text = self.style(badge, "color")
                    self.assertGreaterEqual(
                        self.lowest_contrast(text, self.style(badge, "backgroundColor")), 7
                    )
                    self.assertGreaterEqual(self.lowest_contrast(text, self.WHITE), 7)
                with self.subTest(page="my_hearing chart", level=level):
                    text = self.style(names.nth(i), "fill")
                    band = self.style(bands.nth(i), "fill")
                    self.assertGreaterEqual(self.lowest_contrast(text, band), 7)

    def assert_framed_in_its_text_colour(self, element):
        colour = self.style(element, "color")
        for side in ("Top", "Right", "Bottom", "Left"):
            with self.subTest(side=side):
                self.assertEqual(self.style(element, f"border{side}Style"), "solid")
                self.assertEqual(self.style(element, f"border{side}Width"), "2px")
                self.assertEqual(self.style(element, f"border{side}Color"), colour)

    # L1 (ADR 0043): the result banner is a whole block of the level's pale colour, no frame;
    # spec #741 (the owner at acceptance, 2026-11-21): on screen a level badge has no frame
    # either (#149's frame stays on paper, test_printed_report_writes_the_level_in_a_frame).
    def test_result_banner_is_a_level_block_and_level_badges_have_no_frame(self):
        records = {
            level: self.submission(self.hhie_s, scores) for level, scores, _, _ in self.BANNERS[:3]
        }
        self.open()
        with self.saving_artifacts():
            for level, record in records.items():
                self.page.goto(f"{self.live_server_url}/submission/{record.pk}")
                banner = self.page.locator(f".result-banner-{level}")
                expect(banner).to_be_visible()
                with self.subTest(page="result", level=level):
                    for side in ("Top", "Right", "Bottom", "Left"):
                        self.assertEqual(self.style(banner, f"border{side}Width"), "0px")
            self.page.goto(f"{self.live_server_url}/my_hearing?questionnaire=hhie-s")
            for level in records:
                badge = self.page.locator(f".level-badge-{level}").first
                expect(badge).to_be_visible()
                with self.subTest(page="my_hearing", level=level):
                    for side in ("Top", "Right", "Bottom", "Left"):
                        self.assertEqual(self.style(badge, f"border{side}Width"), "0px")

    # #149: on paper, often black and white, the level stays written out in a frame.
    def test_printed_report_writes_the_level_in_a_frame(self):
        self.submission(self.hhie_s, (4,) * 10)
        self.open()
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/report")
            self.page.emulate_media(media="print")
            levels = self.page.locator(f"#report-{self.hhie_s.code} .level-badge")
            expect(levels).to_have_count(1)
            expect(levels).to_be_visible()
            expect(levels).to_have_text("顯著影響")
            self.assert_framed_in_its_text_colour(levels)

    # Answer page tidy-up: one option per row, each as wide as the others.
    def test_answer_choices_are_large_buttons_one_per_row(self):
        self.open(javascript=False)
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/questionnaire/{self.hhie_s.pk}")
            labels = self.page.locator("#id_form-0-score label")
            first, second = labels.nth(0).bounding_box(), labels.nth(1).bounding_box()
            self.assertGreaterEqual(first["height"], 3 * 18)  # 3rem at the 18px base
            self.assertGreaterEqual(first["width"], 44)  # #119 acceptance 6
            self.assertEqual(first["x"], second["x"])
            self.assertEqual(first["width"], second["width"])
            self.assertGreater(second["y"], first["y"])

    # #119 acceptance 6: link cards and navigation items, like buttons, are at least 44 x 44.
    def test_link_cards_and_navigation_items_are_large_enough_to_tap(self):
        self.submission(self.hhie_s, [2] * 10)
        for width in (390, 1024):
            self.open(width=width)
            with self.saving_artifacts():
                for path in ("/questionnaire_list?choose=self", "/my_hearing"):
                    self.page.goto(f"{self.live_server_url}{path}")
                    cards = self.page.get_by_role("main").locator("a.link-card")
                    items = self.page.get_by_role("navigation", name="主要導覽").locator("a")
                    self.assertGreater(cards.count(), 0)
                    self.assertGreater(items.count(), 1)
                    for target in cards.all() + items.all():
                        href = target.get_attribute("href")
                        with self.subTest(width=width, path=path, target=href):
                            self.assertGreaterEqual(min(self.size(target)), 44)

    def test_answer_form_hides_only_while_loading(self):
        self.open(javascript=False)
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/questionnaire/{self.hhie_s.pk}")
            form = self.page.locator("#answer-form")
            expect(form).to_be_visible()
            self.assertEqual(self.style(self.page.locator("#answer-loading"), "display"), "none")
            self.page.evaluate("document.documentElement.classList.add('answer-loading')")
            self.assertEqual(self.style(form, "display"), "none")

    def test_printed_report_has_no_site_chrome_or_shadows(self):
        self.submission(self.hhie_s, [2] * 10)
        self.audiogram(date(2026, 9, 28))
        self.open()
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/report")
            chrome = (
                self.page.get_by_role("banner"),
                self.page.get_by_role("navigation", name="主要導覽"),
                self.page.get_by_role("contentinfo"),
                self.page.get_by_role("button", name="列印或存成 PDF"),
            )
            # Seen on screen first, so a renamed or missing part cannot pass as hidden.
            for part in chrome:
                expect(part).to_be_visible()
            expect(self.page.locator(".health-report")).to_have_count(1)
            self.page.emulate_media(media="print")
            for part in chrome:
                expect(part).to_be_hidden()
            shadows = self.page.evaluate(
                "[...document.querySelectorAll('.health-report, .health-report *')]"
                ".map(el => getComputedStyle(el).boxShadow).filter(s => s !== 'none')"
            )
            self.assertEqual(shadows, [])
            # White paper behind the whole report, with no gradient anywhere in it (#137).
            self.assertEqual(self.style(self.page.locator("body"), "backgroundColor"), self.WHITE)
            # Only what prints: a hidden print button may carry a gradient on screen.
            gradients = self.page.evaluate(
                """() => [document.documentElement, document.body,
                    ...document.querySelectorAll('.health-report, .health-report *')]
                    .filter(el => el.checkVisibility())
                    .flatMap(el => [null, '::before', '::after']
                        .map(part => getComputedStyle(el, part).backgroundImage))
                    .filter(image => image !== 'none')"""
            )
            self.assertEqual(gradients, [])
            # A section, and the table in it, stays on one page; a part holding several
            # sections may break between them, but not right after its heading (#130).
            section = self.page.locator(f"#report-{self.hhie_s.code}")
            expect(section.locator("table")).to_have_count(1)
            for whole in (self.page.locator("#report-summary"), section):
                self.assertEqual(self.style(whole, "breakInside"), "avoid")
            part = self.page.locator("#report-life-impact")
            self.assertEqual(self.style(part, "breakInside"), "auto")
            self.assertEqual(self.style(part.locator("> h2"), "breakAfter"), "avoid")

    # #137 (2a): a warm page with white surfaces, and three radius levels.
    def warm_shell_records(self):
        """A history, an IOI-HA answer below the norm and an audiogram: every surface shows."""
        basis = self.submission(self.hhie_s, [2] * 10)
        # #161: the comparison card only shows with both an aided and an unaided record.
        self.submission(self.hhie_s, [0] * 10, wearing=True)
        ioi_ha = Questionnaire.objects.get(code="ioi-ha")
        ioi = Submission.objects.create(
            user=self.user,
            questionnaire=ioi_ha,
            norm_group=NormGroup.MILD_MODERATE,
            norm_basis=basis,
            wearing_hearing_aid=True,
        )
        Answer.objects.bulk_create(
            Answer(submission=ioi, question=question, score=1)
            for question in ioi_ha.questions.all()
        )
        return basis, ioi, self.audiogram(date(2026, 9, 28))

    # ADR 0043: the page is white (no warm beige), the footer P3's pale grey.
    def test_page_is_white_and_surfaces_are_white(self):
        audiogram = self.warm_shell_records()[2]
        # #159: these are the new-user home's own elements, so check them signed out.
        home_cases = (
            ("/", "body", self.WHITE),
            ("/", ".site-footer", self.SURFACE),
        )
        cases = (
            ("/questionnaire_list?choose=self", "main a.link-card", self.WHITE),
            ("/my_hearing?questionnaire=hhie-s", "#trend-chart .chart-canvas", self.WHITE),
            ("/my_hearing?questionnaire=ioi-ha", ".ioi-chart", self.WHITE),
            (f"/audiograms/{audiogram.pk}", ".audiogram-chart", self.WHITE),
            ("/audiograms/new", "#tested-on", self.WHITE),
            ("/audiograms/new", ".audiogram-table .form-select", self.WHITE),
            ("/audiograms/new", ".audiogram-chart", self.WHITE),
            (f"/questionnaire/{self.hhie_s.pk}", "#id_form-0-score label", self.WHITE),
        )
        with self.saving_artifacts():
            for path, selector, colour in home_cases:
                with self.subTest(path=path, selector=selector):
                    self.open(signed_in=False)
                    self.page.goto(f"{self.live_server_url}{path}")
                    found = self.page.locator(selector).first
                    expect(found).to_be_attached()
                    self.assertEqual(self.style(found, "backgroundColor"), colour)
            for path, selector, colour in cases:
                with self.subTest(path=path, selector=selector):
                    self.open(javascript=not path.startswith("/questionnaire/"))
                    if path == "/audiograms/new" and selector != "#tested-on":
                        audiogram_step(self.page, self.live_server_url, 2)
                    else:
                        self.page.goto(f"{self.live_server_url}{path}")
                    found = self.page.locator(selector).first
                    expect(found).to_be_attached()
                    self.assertEqual(self.style(found, "backgroundColor"), colour)

    def test_text_on_the_page_keeps_its_contrast(self):
        self.open()
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/")
            # Colours as the browser resolves them, against the page and footer backgrounds.
            ratios = self.page.evaluate(
                """() => {
                    const rgb = (colour) => {
                        const probe = document.createElement("span");
                        probe.style.color = colour;
                        document.body.append(probe);
                        const [r, g, b] = getComputedStyle(probe).color.match(/\\d+/g).map(Number);
                        probe.remove();
                        return [r, g, b];
                    };
                    const lum = (c) => c.map((v) => v / 255)
                        .map((v) => (v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4))
                        .reduce((sum, v, i) => sum + v * [0.2126, 0.7152, 0.0722][i], 0);
                    const ratio = (a, b) => {
                        const [hi, lo] = [lum(rgb(a)), lum(rgb(b))].sort((x, y) => y - x);
                        return (hi + 0.05) / (lo + 0.05);
                    };
                    const root = getComputedStyle(document.documentElement);
                    const token = (name) => root.getPropertyValue(name).trim();
                    const page = getComputedStyle(document.body).backgroundColor;
                    const footer = document.querySelector(".site-footer");
                    const out = {};
                    for (const name of ["--color-body", "--color-heading", "--color-primary",
                        "--color-normal", "--color-mild", "--color-severe"]) {
                        out[name] = ratio(token(name), page);
                    }
                    out.body = ratio(getComputedStyle(document.body).color, page);
                    out.footer = ratio(getComputedStyle(footer).color,
                        getComputedStyle(footer).backgroundColor);
                    return out;
                }"""
            )
            self.assertEqual(len(ratios), 8)
            for name, value in ratios.items():
                with self.subTest(text=name):
                    self.assertGreaterEqual(value, 4.5)

    def test_three_radius_levels(self):
        basis, ioi, audiogram = self.warm_shell_records()
        large = "18px"  # --radius-large (1rem)
        medium = "10.9998px"  # --radius-medium (0.6111rem)
        small = "7.9992px"  # --radius-small (0.4444rem)
        cases = (
            # Band gallery: clickable cards use the large radius (18px).
            ("/questionnaire_list?choose=self", "main a.link-card", large),
            ("/questionnaire_list?wizard=1&from=consent", ".questionnaire-guide", medium),
            ("/my_hearing?questionnaire=hhie-s", ".records-score", "0px"),
            (f"/submission/{basis.pk}", ".result-banner", "0px"),
            (f"/submission/{ioi.pk}", ".ioi-note", medium),
            ("/audiograms/new", "#tested-on", medium),
            ("/audiograms/new", ".audiogram-table .form-select", medium),
            ("/audiograms/new", ".audiogram-symbol", medium),
            ("/my_hearing?questionnaire=hhie-s", "#trend-chart .chart-canvas", small),
            ("/my_hearing?questionnaire=ioi-ha", ".ioi-chart", small),
            (f"/audiograms/{audiogram.pk}", ".audiogram-chart", large),
            ("/my_hearing?questionnaire=hhie-s", ".level-badge", large),
            ("/audiograms", ".audiogram-thumbnail", small),
            (f"/audiograms/{audiogram.pk}", ".audiogram-svg", "0px"),
        )
        with self.saving_artifacts():
            self.open()
            for path, selector, radius in cases:
                with self.subTest(path=path, selector=selector):
                    if path == "/audiograms/new" and selector != "#tested-on":
                        audiogram_step(self.page, self.live_server_url, 2)
                    else:
                        self.page.goto(f"{self.live_server_url}{path}")
                    found = self.page.locator(selector).first
                    expect(found).to_be_attached()
                    self.assertEqual(self.style(found, "borderTopRightRadius"), radius)
                    self.assertEqual(self.style(found, "borderTopLeftRadius"), radius)

    # Brand refresh: a white header, see-through over the page's glow since the owner's
    # 2026-11-28 pick (ADR 0087); #748 (spec #741 P8): no wave, the avatar on the right; the
    # owner at #741's acceptance: no bird beside the name.
    def mask(self, locator, pseudo):
        return locator.evaluate(f"el => getComputedStyle(el, '{pseudo}').maskImage")

    # The glow's deepest blue (--color-home-glow), the darkest the header's words can sit on.
    GLOW = "rgb(207, 227, 251)"

    def test_header_is_see_through_with_the_logo_and_the_avatar(self):
        self.open()
        with self.saving_artifacts():
            for path in ("/", "/questionnaire_list"):
                with self.subTest(path=path):
                    self.page.goto(f"{self.live_server_url}{path}")
                    header = self.page.locator(".site-header")
                    self.assertEqual(
                        self.style(header, "backgroundColor"), "rgba(255, 255, 255, 0.55)"
                    )
                    self.assertEqual(self.style(header, "backgroundImage"), "none")
                    brand = header.locator(".site-brand a")
                    self.assertEqual(self.style(brand, "color"), self.PRIMARY)
                    tint = brand.locator(".site-wordmark-tint")
                    self.assertEqual(self.style(tint, "color"), "rgb(0, 113, 227)")
                    # Spec #741 (the owner at acceptance): no bird in the header, the
                    # dialogue's is the page's one.
                    expect(brand.locator(".site-logo")).to_have_count(0)
                    avatar = header.get_by_role("button", name="帳號選單：style_e2e")
                    expect(avatar).to_have_text("S")
                    # The wordmark is large bold text (3:1) over the glow; the avatar keeps its own
                    # near-white circle.
                    self.assertGreaterEqual(
                        self.lowest_contrast(self.style(tint, "color"), self.GLOW), 3
                    )
                    self.assertGreaterEqual(
                        self.lowest_contrast(self.style(avatar, "color"), self.WHITE), 4.5
                    )
                    expect(header.locator(".site-wave")).to_have_count(0)

    # Brand refresh: the first-visit home's start button sends out one ring, inside ADR 0006's
    # four seconds. #471 (mockup #458 ⑪): the swaying illustration went with the old visitor
    # home. Reduced motion keeps it still (test_reduced_motion_keeps_the_header_still counts
    # every animation on "/"). Since spec #655 (#673) the button is only on a signed-in user's
    # 空狀態首頁 (this user has no records); a visitor has the two doors, which do not move, and
    # since spec #741 (#752) the blue hero card's sound wave.
    def test_first_visit_home_start_button_rings_once(self):
        self.open(motion=True)
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/")
            main = self.page.get_by_role("main")
            animations = self.page.evaluate(
                """() => document.getAnimations()
                    .filter(a => a.effect.target.closest('main'))
                    .map(a => ({ name: a.animationName, pseudo: a.effect.pseudoElement,
                                 iterations: a.effect.getComputedTiming().iterations,
                                 end: a.effect.getComputedTiming().endTime }))"""
            )
            self.assertEqual(
                [(a["name"], a["pseudo"]) for a in animations], [("start-ring", "::after")]
            )
            for animation in animations:
                with self.subTest(animation=animation["name"]):
                    self.assertEqual(animation["iterations"], 1)
                    self.assertLessEqual(animation["end"], 4000)

            start = main.get_by_role("link", name="開始篩檢")
            self.assertEqual(self.style(start, "borderTopLeftRadius"), self.BUTTON_RADIUS)
            self.assertIn("data:image/svg+xml", self.mask(start, "::before"))
            self.assertGreaterEqual(self.text_contrast(start), 4.5)

    def test_visitor_home_doors_stay_still_and_only_the_hero_wave_plays_once(self):
        # Spec #741 (#752, the canvas's ProGuest, ADR 0077): the hero card's 14 sound wave bars
        # fade in once, one after another, within 2 seconds; nothing else in the page moves.
        self.open(signed_in=False, motion=True)
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/")
            main = self.page.get_by_role("main")
            animations = self.page.evaluate(
                """() => document.getAnimations()
                    .filter(a => a.effect.target.closest('main'))
                    .map(a => ({ name: a.animationName,
                                 wave: !!a.effect.target.closest('.hero-wave'),
                                 iterations: a.effect.getComputedTiming().iterations,
                                 end: a.effect.getComputedTiming().endTime }))"""
            )
            self.assertEqual(len(animations), 14)
            for animation in animations:
                with self.subTest(animation=animation):
                    self.assertEqual(
                        (animation["name"], animation["wave"]), ("play-once-fade", True)
                    )
                    self.assertEqual(animation["iterations"], 1)
                    self.assertLessEqual(animation["end"], 2000)
            # Spec #741 acceptance 42 (grill P15): no login link in the page body.
            expect(main.get_by_role("link", name="我已經有帳號，登入")).to_have_count(0)

    # Nothing anywhere on the page loops for ever (ADR 0006); this was checked beside the
    # header wave, which #748 took away.
    def test_nothing_loops_for_ever(self):
        self.open(motion=True)
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/questionnaire_list")
            loops = self.page.evaluate(
                "document.getAnimations()"
                ".filter(a => a.effect.getTiming().iterations === Infinity).length"
            )
            self.assertEqual(loops, 0)

    # #459 I2 (ADR 0028's 2026-11-12 exception, replacing ADR 0026's welcome back): the
    # 照顧旅程's ticks, blue line and ring play once in a tab, inside ADR 0006's four seconds,
    # then rest at the end; a later visit in the tab and reduced motion show the end at once.
    JOURNEY_ANIMATIONS = """() => document.getAnimations()
        .filter(a => a.effect.target.closest('.journey-steps'))
        .map(a => ({ name: a.animationName, state: a.playState,
                     iterations: a.effect.getComputedTiming().iterations,
                     end: a.effect.getComputedTiming().endTime }))"""
    JOURNEY_END = """() => {
        const tick = document.querySelector('.journey-step.is-done .journey-dot path');
        const line = getComputedStyle(document.querySelector('.journey-step.is-walked'), '::after');
        const grown = ['none', 'matrix(1, 0, 0, 1, 0, 0)'].includes(line.transform);
        return [getComputedStyle(tick).strokeDashoffset, line.backgroundColor, grown];
    }"""

    def test_care_journey_plays_once_a_tab_and_rests_at_the_end(self):
        self.submission(self.hhie_s, (2,) * 10)  # step 1 done, step 2 the 現在這一步
        self.open(motion=False, width=390)
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/")
            pills = self.page.locator(".journey-pills .guide-split-btn")
            expect(pills).to_have_count(7)
            expect(pills.nth(0)).to_have_attribute("data-done", "")
            expect(pills.nth(1)).to_have_attribute("aria-current", "step")
            pills.nth(1).focus()
            self.page.keyboard.press("ArrowRight")
            expect(pills.nth(2)).to_be_focused()
            expect(pills.nth(2)).to_have_attribute("aria-current", "step")

    # #459 I1: a step opens in place, one at a time; the 現在這一步's card stays as it is.
    # #744 (spec #741): seven steps, a done one opening to its stamp, step 3 to its sources.
    # #751: the 現在這一步's card is on top, so its row opens too.
    def test_care_journey_steps_open_one_at_a_time(self):
        self.submission(self.hhie_s, (2,) * 10)
        self.open(width=390)
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/")
            pills = self.page.locator(".journey-pills .guide-split-btn")
            expect(pills).to_have_count(7)
            self.assertGreaterEqual(pills.first.bounding_box()["height"], 44)
            pills.nth(0).click()
            stamp = self.page.locator(".journey-about").nth(0).locator(".done-stamp")
            expect(stamp).to_have_text("已完成")
            expect(stamp).to_be_visible()
            pills.nth(2).click()
            expect(stamp).to_be_hidden()
            expect(self.page.locator(".journey-about[open]")).to_have_count(1)
            sources = self.page.locator(".journey-about").nth(2).locator(".entry-card")
            expect(sources).to_have_text(["醫院檢查報告", "AirPods 自我檢測"])
            expect(self.page.locator(".journey-card")).to_be_visible()
            expect(self.page.locator(".journey-card .entry-card")).to_have_text("查詢醫療院所")
            main = self.page.get_by_role("main")
            expect(main.locator(".btn-primary, .btn-hero")).to_have_count(0)

    # Spec #741 acceptance 21 (Codex cross review, item 3): 配戴之後's two cards are the same size.
    def test_after_fitting_s_two_cards_are_the_same_size(self):
        self.submission(self.hhie_s, (2,) * 10)
        audiogram = Audiogram.objects.create(user=self.user, tested_on=date(2026, 10, 1))
        AudiogramPoint.objects.bulk_create(
            AudiogramPoint(audiogram=audiogram, ear=ear, conduction="air", frequency=f, db=55)
            for ear in ("right", "left")
            for f in (500, 1000, 2000, 4000)
        )
        GuideChapterView.objects.create(user=self.user, chapter="guide")
        GuideChapterView.objects.create(user=self.user, chapter="before-you-go")
        AidAndSubsidy.objects.create(user=self.user, certificate="no_subsidy")
        self.open(width=390)
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/")
            cards = self.page.locator(".journey-card .entry-card")
            expect(cards).to_have_text(["記下開始配戴的日期", "填問卷建議先戴一週再寫"])
            date_card, form_card = (cards.nth(n).bounding_box() for n in (0, 1))
            self.assertEqual(
                (date_card["width"], date_card["height"]),
                (form_card["width"], form_card["height"]),
            )

    # Spec #741 acceptance 27 (ADR 0075, 0077): the 已完成 stamp presses down when its step first
    # opens, once; opening it again, and reduced motion, show it at rest.
    STAMP_ANIMATIONS = """() => document.getAnimations()
        .filter(a => a.effect.target.classList.contains('done-stamp'))
        .map(a => a.animationName)"""

    def test_the_done_stamp_presses_down_once(self):
        self.submission(self.hhie_s, (2,) * 10)
        for motion in (True, False):
            with self.subTest(motion=motion):
                self.open(motion=motion, width=390)
                with self.saving_artifacts():
                    self.page.goto(f"{self.live_server_url}/")
                    pills = self.page.locator(".journey-pills .guide-split-btn")
                    stamp = self.page.locator(".done-stamp")
                    expect(stamp).to_be_hidden()
                    self.assertEqual(self.page.evaluate(self.STAMP_ANIMATIONS), [])
                    pills.nth(0).click()
                    expect(stamp).to_be_visible()
                    # #751: the hero card and tiles on top leave the opened step low on the
                    # screen; brought wholly into view, the stamp plays (ADR 0029).
                    stamp.evaluate(
                        "el => el.scrollIntoView({block: 'center', behavior: 'instant'})"
                    )
                    played = self.page.evaluate(self.STAMP_ANIMATIONS)
                    self.assertEqual(played, ["play-once-stamp"] if motion else [])
                    # Its tilt and colour at rest, the vermilion #b3261e.
                    self.page.wait_for_timeout(900)
                    self.assertEqual(self.style(stamp, "color"), "rgb(179, 38, 30)")
                    pills.nth(1).click()
                    pills.nth(0).click()
                    expect(stamp).to_be_visible()
                    self.assertEqual(self.page.evaluate(self.STAMP_ANIMATIONS), [])

    # #746 (spec #741, ADR 0075, 0077): step 7's countdown semicircle draws when its step first
    # opens, once, the days counting up; reduced motion shows both at rest. A screen reader hears
    # 還有 N 天, the drawing itself hidden.
    # #751: the 離下次篩檢 tile's semicircle is another, outside the journey.
    ARC_ANIMATIONS = """() => document.getAnimations()
        .filter(a => a.effect.target.classList.contains('countdown-gauge-arc')
                     && a.effect.target.closest('.journey-steps'))
        .map(a => a.animationName)"""

    def test_the_countdown_semicircle_draws_once_and_says_the_days(self):
        self.submission(self.hhie_s, (2,) * 10)  # the next screening 6 months from today
        today = timezone.localdate()
        days = (add_months(today, 6) - today).days
        for motion in (True, False):
            with self.subTest(motion=motion):
                self.open(motion=motion, width=390)
                with self.saving_artifacts():
                    self.page.goto(f"{self.live_server_url}/")
                    pills = self.page.locator(".journey-pills .guide-split-btn")
                    semicircle = self.page.locator(".journey-steps .countdown-gauge")
                    expect(semicircle).to_be_hidden()
                    pills.last.click()
                    expect(semicircle).to_be_visible()
                    semicircle.evaluate(
                        "el => el.scrollIntoView({block: 'center', behavior: 'instant'})"
                    )
                    played = self.page.evaluate(self.ARC_ANIMATIONS)
                    self.assertEqual(played, ["play-once-draw"] if motion else [])
                    expect(semicircle).to_match_aria_snapshot(f"- paragraph: 還有 {days} 天")
                    expect(semicircle.locator("[data-count-up]")).to_have_attribute(
                        "data-count-done", ""
                    )
                    self.page.wait_for_timeout(1300)
                    pills.first.click()
                    pills.last.click()
                    expect(semicircle).to_be_visible()
                    self.assertEqual(self.page.evaluate(self.ARC_ANIMATIONS), [])

    def test_reduced_motion_keeps_the_header_still(self):
        self.open()  # reduced motion
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/")
            expect(self.page.get_by_role("banner")).to_be_visible()
            self.assertEqual(self.page.evaluate(f"{TIMED_ANIMATIONS}.length"), 0)

    # Spec #741 acceptance 54 (#758; ADR 0006, 0028, 0077): with reduced motion nothing on the
    # redesigned pages moves, scrolled through to the foot and with every 照顧旅程 step opened:
    # no animation runs, no colour or size fades in on a hover or a press (it changes at once),
    # and a number that would count up shows its end value. Two HHIE-S records, an audiogram
    # reaching the assessment threshold and my guide opened: the home page has its hero card at
    # the 身障鑑定 answer card and its tiles, the result 和上一次比, and 紀錄 its trend chart.
    STILL_PAGE = """() => ({
        animations: TIMED_ANIMATIONS.map(a => a.animationName ?? a.transitionProperty),
        fading: [...new Set([...document.querySelectorAll('*')]
            .filter(e => getComputedStyle(e).transitionDuration.split(',')
                .some(d => parseFloat(d) > 0))
            .map(e => `${e.className} ${getComputedStyle(e).transitionProperty}`))],
        counting: [...document.querySelectorAll('[data-count-up]')]
            .filter(n => !n.hasAttribute('data-count-done')
                         || getComputedStyle(n, '::after').content !== 'none')
            .map(n => n.textContent),
    })""".replace("TIMED_ANIMATIONS", TIMED_ANIMATIONS)

    def test_reduced_motion_nothing_moves_on_the_redesigned_pages(self):
        self.submission(self.hhie_s, [4] * 5 + [0] * 5)
        latest = self.submission(self.hhie_s, [4] * 3 + [0] * 7)
        audiogram = Audiogram.objects.create(user=self.user, tested_on=date(2026, 10, 1))
        AudiogramPoint.objects.bulk_create(
            AudiogramPoint(audiogram=audiogram, ear=ear, conduction="air", frequency=f, db=55)
            for ear in ("right", "left")
            for f in (500, 1000, 2000, 4000)
        )
        GuideChapterView.objects.create(user=self.user, chapter="guide")
        self.open(width=390)  # reduced motion
        still = {"animations": [], "fading": [], "counting": []}

        def assert_still(where):
            self.assertEqual(self.page.evaluate(self.STILL_PAGE), still, where)

        with self.saving_artifacts():
            for path in (
                "/",
                f"/submission/{latest.pk}",
                "/my_hearing",
                "/learn",
                "/questionnaire_list",
            ):
                with self.subTest(path=path):
                    self.page.goto(f"{self.live_server_url}{path}")
                    self.page.wait_for_load_state("load")
                    if path == "/":
                        card = self.page.get_by_role("main").locator(".journey-card .answer-card")
                        expect(card.locator("legend")).to_have_text("您有身心障礙證明嗎？")
                        days = self.page.get_by_role("main").locator(
                            ".journey-tiles [data-count-up]"
                        )
                        expect(days).to_have_text(re.compile(r"^\d+$"))
                    if path == "/my_hearing":
                        expect(self.page.locator("#trend-plot .recharts-surface")).to_be_visible()
                    height = self.page.evaluate("document.documentElement.scrollHeight")
                    for y in range(0, height + 400, 400):
                        self.page.evaluate("y => scrollTo({ top: y, behavior: 'instant' })", y)
                        assert_still(f"scrolled to {y}")
                    if path == "/":
                        pills = self.page.locator(".journey-pills .guide-split-btn")
                        expect(pills).to_have_count(7)
                        for number, pill in enumerate(pills.all(), start=1):
                            pill.click()
                            pill.evaluate("el => el.scrollIntoView({ block: 'start' })")
                            assert_still(f"step {number} open")

    # #139 (2a): primary buttons follow choice C in #136 (docs/verification/issue-136.md); every
    # button is a pill and only changes colour.
    @staticmethod
    def lowest_contrast(text, background):
        """Lowest WCAG ratio of a text colour against every colour in a background value."""

        def luminance(rgb):
            channels = [c / 255 for c in rgb]
            linear = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
            return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

        def colours(value):
            return [tuple(map(int, m)) for m in re.findall(r"rgb\((\d+), (\d+), (\d+)\)", value)]

        light = luminance(colours(text)[0])
        ratios = []
        for colour in colours(background):
            pair = sorted((light, luminance(colour)), reverse=True)
            ratios.append((pair[0] + 0.05) / (pair[1] + 0.05))
        return min(ratios)

    def text_contrast(self, element, text="color"):
        """Lowest contrast of an element's text (or icon stroke) against its own background."""
        background = self.style(element, "backgroundImage")
        if background == "none":
            background = self.style(element, "backgroundColor")
        return self.lowest_contrast(self.style(element, text), background)

    # S1 (ADR 0043): the solid primary button is the brand blue, darker under a mouse and darker
    # still when pressed, colour only (no gradient or glow since ADR 0043).
    def test_primary_button_states_are_solid_blues(self):
        self.open(signed_in=False)
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/login")
            button = self.page.get_by_role("main").get_by_role("button", name="登入")
            self.assertEqual(self.style(button, "backgroundImage"), "none")
            self.assertEqual(self.style(button, "backgroundColor"), self.PRIMARY)
            self.assertEqual(self.style(button, "color"), self.WHITE)
            self.assertGreaterEqual(self.text_contrast(button), 4.5)
            button.hover()
            self.assertEqual(self.style(button, "backgroundColor"), self.PRIMARY_HOVER)
            self.assertEqual(self.style(button, "boxShadow"), "none")
            self.page.mouse.down()
            self.assertEqual(self.style(button, "backgroundColor"), self.PRIMARY_ACTIVE)
            self.assertEqual(self.style(button, "boxShadow"), "none")
            self.assertGreaterEqual(self.text_contrast(button), 4.5)
            self.page.mouse.up()
            self.page.mouse.move(0, 0)
            button.evaluate("el => { el.disabled = true; }")
            disabled = self.styles(
                button,
                "backgroundImage",
                "backgroundColor",
                "color",
                "borderTopColor",
                "boxShadow",
                "opacity",
            )
            self.assertEqual(
                disabled,
                {
                    "backgroundImage": "none",
                    "backgroundColor": self.WHITE,
                    "color": "rgb(77, 95, 120)",
                    "borderTopColor": "rgb(141, 162, 191)",  # its 2px edge
                    "boxShadow": "none",
                    "opacity": "1",
                },
            )
            self.assertGreaterEqual(self.lowest_contrast(disabled["color"], self.WHITE), 4.5)

    # S1 (ADR 0043): every button a rounded square; pressing one changes colour only.
    def test_buttons_are_rounded_squares_and_only_change_colour(self):
        # Except the audiogram symbol buttons, which #120 lists at the medium radius
        # (test_three_radius_levels).
        cases = (
            (False, "/login", "button", "登入"),
            (False, "/login", "link", "註冊新帳號"),
            (True, "/account", "button", "登出"),
            (True, "/account/delete", "button", "刪除帳號"),
        )
        with self.saving_artifacts():
            for signed_in, path, role, name in cases:
                with self.subTest(button=name):
                    self.open(signed_in=signed_in)
                    self.page.goto(f"{self.live_server_url}{path}")
                    area = self.page if name == "登出" else self.page.get_by_role("main")
                    button = area.get_by_role(role, name=name, exact=True)
                    self.assertEqual(self.style(button, "borderTopLeftRadius"), self.BUTTON_RADIUS)
                    button.scroll_into_view_if_needed()
                    before = button.bounding_box()
                    button.hover()
                    self.assertEqual(button.bounding_box(), before)
                    self.page.mouse.down()
                    self.assertEqual(button.bounding_box(), before)
                    self.assertEqual(self.style(button, "transform"), "none")
                    # Let go elsewhere, so logout and delete are never actually clicked.
                    self.page.mouse.move(0, 0)
                    self.page.mouse.up()

    def test_delete_buttons_stay_red(self):
        audiogram = self.audiogram(date(2026, 9, 28))
        self.submission(self.hhie_s, [2] * 10)
        ReportShare.objects.create(user=self.user, token="red-button-share")
        # #471 (mockup #470 D4): the level red, white on it at 8.4:1; 取消分享 a red text link.
        red = self.ERROR
        cases = (
            ("/account/delete", "button", "刪除帳號", ("backgroundColor", "borderTopColor")),
            (f"/audiograms/{audiogram.pk}/delete", "button", "確定刪除", ("backgroundColor",)),
            ("/share", "button", "取消分享", ("color", "textDecorationColor")),
        )
        self.open()
        with self.saving_artifacts():
            for path, role, name, props in cases:
                with self.subTest(button=name):
                    self.page.goto(f"{self.live_server_url}{path}")
                    button = self.page.get_by_role(role, name=name, exact=True)
                    for prop in props:
                        self.assertEqual(self.style(button, prop), red)
                    self.assertGreaterEqual(self.size(button)[1], 44)
            # #201: the result page's delete is a red text link on the page, darker than the
            # button red to keep 4.5:1, and still a full touch target.
            with self.subTest(button="刪除這張"):
                self.page.goto(f"{self.live_server_url}/audiograms/{audiogram.pk}")
                link = self.page.get_by_role("link", name="刪除這張", exact=True)
                self.assertEqual(self.style(link, "color"), self.ERROR)
                self.assertGreaterEqual(self.lowest_contrast(self.ERROR, self.WHITE), 4.5)
                self.assertGreaterEqual(self.size(link)[1], 44)
                edit = self.page.get_by_role("link", name="修改這張", exact=True)
                self.assertGreaterEqual(self.size(edit)[1], 44)

    # The keyboard ring is the only shadow a button gets: a mouse changes its colour only
    # (S1, ADR 0043, without the glow).
    def test_keyboard_focus_ring_stays_beside_the_button(self):
        self.open(signed_in=False)
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/login")
            button = self.page.get_by_role("main").get_by_role("button", name="登入")
            button.hover()
            self.assertEqual(self.style(button, "boxShadow"), "none")
            self.page.mouse.move(0, 0)
            button.focus()
            self.assertTrue(button.evaluate("el => el.matches(':focus-visible')"))
            self.assertEqual(self.style(button, "boxShadow"), self.FOCUS_RING)
            # Hovered as well: the ring stays next to the button.
            button.hover()
            self.assertEqual(self.style(button, "boxShadow"), self.FOCUS_RING)
            # Pressed from the keyboard: no glow, the ring stays.
            self.page.keyboard.down("Space")
            self.assertTrue(button.evaluate("el => el.matches(':active')"))
            self.assertEqual(self.style(button, "boxShadow"), self.FOCUS_RING)

    # #140 (2a): the gradient marks where you are, and the questionnaire icons.
    # W1 and N3 (ADR 0043): the current page is a pale blue pill with bold blue words, a
    # questionnaire tab the solid brand blue; step numbers are white circles in a blue frame and
    # a questionnaire's icon is blue on a pale blue circle (E). No gradient anywhere.
    BRAND_SELECTED = "rgb(230, 240, 251)"
    BRAND_SOFT = "rgb(238, 245, 252)"

    def test_current_place_and_icons_use_the_brand_blue(self):
        # Two questionnaires answered, so my hearing shows its tabs.
        self.submission(self.hhie_s, [2] * 10)
        self.submission(Questionnaire.objects.get(code="ioi-ha"), [3] * 7)
        self.open()  # 1024 wide: the top navigation bar
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/my_hearing?questionnaire=hhie-s")
            nav = self.page.get_by_role("navigation", name="主要導覽")
            current = nav.locator('a[aria-current="page"]')
            others = nav.locator("a:not([aria-current])")
            self.assertGreater(others.count(), 0)
            # #748 (spec #741 P9): the current tab is a solid blue pill with white words.
            self.assertEqual(
                self.styles(current, "backgroundColor", "backgroundImage", "color", "fontWeight"),
                {
                    "backgroundColor": self.PRIMARY,
                    "backgroundImage": "none",
                    "color": self.WHITE,
                    "fontWeight": "700",
                },
            )
            self.assertGreaterEqual(self.text_contrast(current), 4.5)
            # #465 (the #464 mockup D1 A): a questionnaire tab is the same pale blue pill as the
            # bar's current page, framed in 2px blue.
            tab = self.page.locator('.history-tabs a[aria-current="page"]')
            self.assertEqual(self.style(tab, "backgroundColor"), self.TEXT)
            self.assertEqual(self.style(tab, "backgroundImage"), "none")
            self.assertEqual(self.style(tab, "color"), self.WHITE)
            self.assertEqual(self.style(tab, "boxShadow"), "none")
            # Shape as well as colour: only the current page is a pill.
            self.assertEqual(self.style(current, "borderTopLeftRadius"), "9999px")
            self.assertEqual(self.style(current, "boxShadow"), "none")
            # A thin grey line parts the unified header from the page, and the pill sits inside it.
            header = self.page.locator(".site-header")
            self.assertEqual(self.style(header, "borderBottomColor"), self.LINE)
            bar, pill = header.bounding_box(), current.bounding_box()
            self.assertGreaterEqual(pill["y"] - bar["y"], 4)
            self.assertGreaterEqual(bar["y"] + bar["height"] - pill["y"] - pill["height"], 4)
            self.assertGreaterEqual(pill["height"], 44)
            for other in others.all():
                self.assertEqual(self.style(other, "backgroundColor"), "rgba(0, 0, 0, 0)")

            # #159: the step numbers are the new-user home's own elements (#471: in the 空狀態首頁's
            # dashed box), a signed-in user's without records since spec #655's two doors.
            self.cookie = signed_in_without_records(self, "step_numbers_e2e")
            self.open()
            self.page.goto(f"{self.live_server_url}/")
            number = self.page.locator(".empty-preview .step-list-number").first
            self.assertEqual(
                self.styles(number, "backgroundColor", "color", "borderTopColor", "borderTopWidth"),
                {
                    "backgroundColor": self.PRIMARY,
                    "color": self.WHITE,
                    "borderTopColor": self.PRIMARY,
                    "borderTopWidth": "2px",
                },
            )

            self.open()
            self.page.goto(f"{self.live_server_url}/questionnaire_list?choose=self")
            icon = self.page.locator(".questionnaire-card .questionnaire-icon").first
            self.assertEqual(self.style(icon, "backgroundColor"), self.BRAND_SOFT)
            self.assertEqual(self.style(icon, "borderTopLeftRadius"), "50%")
            stroke = self.style(icon.locator("svg"), "stroke")
            self.assertEqual(stroke, self.PRIMARY)
            self.assertGreaterEqual(self.lowest_contrast(stroke, self.BRAND_SOFT), 3)

    # W1 (ADR 0043; its frosted glass, #457, is TabBarHidesOnScrollT457Test's): on a phone the
    # tab bar is a capsule of 88% white floating over the foot of the screen; the current tab is
    # a solid blue pill, its words bold white (#748, spec #741 P9), the others grey.
    def test_phone_tab_bar_is_a_capsule_with_the_current_tab_in_a_pill(self):
        self.open(width=390)
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/questionnaire_list")
            nav = self.page.get_by_role("navigation", name="主要導覽")
            capsule = nav.locator("ul")
            self.assertEqual(self.style(capsule, "backgroundColor"), "rgba(255, 255, 255, 0.88)")
            self.assertNotEqual(self.style(capsule, "boxShadow"), "none")
            self.assertEqual(self.style(nav, "backgroundColor"), "rgba(0, 0, 0, 0)")
            box = capsule.bounding_box()
            self.assertGreater(box["x"], 0)
            self.assertLess(box["x"] + box["width"], 390)
            self.assertLess(box["y"] + box["height"], 900)
            current = nav.locator('a[aria-current="page"]')
            self.assertEqual(self.style(current, "backgroundColor"), self.PRIMARY)
            self.assertEqual(self.style(current.locator("svg"), "stroke"), self.WHITE)
            self.assertEqual(
                self.styles(current.locator("span"), "color", "fontWeight"),
                {"color": self.WHITE, "fontWeight": "700"},
            )
            self.assertGreaterEqual(min(self.size(current)), 44)
            for other in nav.locator("a:not([aria-current])").all():
                self.assertEqual(self.style(other, "backgroundColor"), "rgba(0, 0, 0, 0)")
                self.assertEqual(self.style(other, "color"), "rgb(74, 84, 96)")

    def test_navigation_items_only_change_colour(self):
        self.open()
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/questionnaire_list")
            item = self.page.get_by_role("navigation", name="主要導覽").get_by_role(
                "link", name="紀錄"
            )
            before = (item.bounding_box(), self.style(item, "color"))
            item.hover()
            self.assertEqual(item.bounding_box(), before[0])
            self.assertNotEqual(self.style(item, "color"), before[1])
            self.page.mouse.down()
            self.assertEqual(item.bounding_box(), before[0])
            self.assertEqual(self.style(item, "transform"), "none")
            self.page.mouse.move(0, 0)
            self.page.mouse.up()

    def test_answer_choices_only_change_colour(self):
        # #120 acceptance 11: like buttons and navigation items, answer choices turn blue on
        # hover and never move.
        self.open(motion=True)
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/questionnaire/{self.hhie_s.pk}")
            # The React page's own choice: the hidden Django form below it has the same markup,
            # and is all there is until React has loaded the questions.
            choice = self.page.locator("#answer-app div.choice-group label").first
            choice.scroll_into_view_if_needed()
            before = choice.bounding_box()
            self.assertEqual(self.style(choice, "borderTopColor"), "rgb(108, 117, 125)")
            choice.hover()
            self.assertEqual(self.settled(choice).bounding_box(), before)
            self.assertEqual(self.style(choice, "borderTopColor"), self.PRIMARY)
            self.page.mouse.down()
            self.assertEqual(self.settled(choice).bounding_box(), before)
            self.assertEqual(self.style(choice, "transform"), "none")
            self.page.mouse.move(0, 0)
            self.page.mouse.up()

    def test_comparison_radio_cards_only_change_colour(self):
        # #190 (ADR 0006): the comparison page's radio cards turn blue on hover and when chosen,
        # and never move.
        # Two unaided records, so that side starts with none chosen (a lone one is, F2).
        self.submission(self.hhie_s, [2] * 10)
        self.submission(self.hhie_s, [4] * 10)
        self.submission(self.hhie_s, [0] * 10, wearing=True)
        self.open(motion=True)
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/comparisons/{self.hhie_s.pk}")
            card = self.page.locator("div.choice-group label").first
            card.scroll_into_view_if_needed()
            before = card.bounding_box()
            # The fields' darker edge (4.7:1), as the owner chose for every choice after #463.
            self.assertEqual(self.style(card, "borderTopColor"), "rgb(108, 117, 125)")
            card.hover()
            self.assertEqual(self.settled(card).bounding_box(), before)
            self.assertEqual(self.style(card, "borderTopColor"), self.PRIMARY)
            self.page.mouse.down()
            self.assertEqual(self.settled(card).bounding_box(), before)
            self.assertEqual(self.style(card, "transform"), "none")
            self.page.mouse.up()
            self.page.mouse.move(0, 0)
            # Chosen: #759, the answer page's soft blue (was #328 C1's dark blue), same place and
            # size.
            self.assertEqual(self.settled(card).bounding_box(), before)
            self.assertEqual(self.style(card, "backgroundColor"), self.BRAND_SELECTED)
            self.assertEqual(self.style(card, "transform"), "none")

    # Band gallery: clickable cards change colour (no lift/shadow/sink); pressed they also
    # shrink to 97% (#815, ADR 0091).
    CARD_PAGES = ("/questionnaire_list?choose=self", "/my_hearing", "/audiograms")
    LIFTED = "none"
    LIFTED_SHADOW = "none"
    REST_SHADOW = "none"
    HOVERED_CARD = "rgb(250, 250, 252)"  # --color-pearl
    PRESSED_CARD = "rgb(238, 245, 252)"  # --color-brand-soft

    @staticmethod
    def settled(locator):
        """Wait for the element's own transitions to finish, then hand it back."""
        locator.evaluate("el => Promise.all(el.getAnimations().map(a => a.finished))")
        return locator

    def first_card(self, path):
        """The page's first clickable card."""
        self.page.goto(f"{self.live_server_url}{path}")
        # No wait for my hearing's trend chart: its box keeps its height, so the cards stay put.
        card = self.page.locator("a.link-card").first
        card.scroll_into_view_if_needed()
        return card

    def test_clickable_cards_lift_on_hover(self):
        self.submission(self.hhie_s, [2] * 10)
        self.audiogram(date(2026, 9, 28))
        self.open(motion=True)
        with self.saving_artifacts():
            for path in self.CARD_PAGES:
                with self.subTest(path=path):
                    card = self.first_card(path)
                    before = card.bounding_box()
                    card.hover()
                    self.settled(card)
                    self.assertEqual(
                        self.styles(card, "transform", "boxShadow", "backgroundColor"),
                        {
                            "transform": self.LIFTED,
                            "boxShadow": self.LIFTED_SHADOW,
                            "backgroundColor": self.HOVERED_CARD,
                        },
                    )
                    self.assertAlmostEqual(card.bounding_box()["y"], before["y"], delta=0.5)
                    self.page.mouse.move(0, 0)

            # The questionnaire card's icon sends out one ripple.
            self.page.goto(f"{self.live_server_url}/questionnaire_list?choose=self")
            card = self.page.locator("a.link-card").first
            card.hover()
            ripples = card.locator(".questionnaire-icon").evaluate(
                """icon => document.getAnimations()
                    .filter(a => a.effect.target === icon && a.effect.pseudoElement === '::after')
                    .map(a => a.effect.getComputedTiming())"""
            )
            self.assertEqual(len(ripples), 1)
            self.assertEqual(ripples[0]["iterations"], 1)
            self.assertLessEqual(ripples[0]["endTime"], 1000)

    def test_pressed_cards_shrink_on_a_touch_screen(self):
        # Headless Chromium on Linux never sets :active from simulated touch (CI probe,
        # 2026-10-22), so the states are forced the way DevTools does. Whether a finger sets
        # them is the phone browser's job, checked by hand on a real phone.
        self.submission(self.hhie_s, [2] * 10)
        self.audiogram(date(2026, 9, 28))
        pressed = {
            "transform": "none",
            "scale": "0.97",
            "backgroundColor": self.PRESSED_CARD,
        }
        rest = {
            "transform": "none",
            "scale": "none",
            "boxShadow": self.REST_SHADOW,
            "borderTopColor": self.LINE,
            "backgroundColor": self.WHITE,
        }
        self.open(width=390, motion=True, touch=True)
        self.assertFalse(self.page.evaluate("matchMedia('(hover: hover)').matches"))
        devtools = self.context.new_cdp_session(self.page)
        with self.saving_artifacts():
            for path in self.CARD_PAGES:
                with self.subTest(path=path):
                    card = self.first_card(path)
                    devtools.send("DOM.enable")
                    devtools.send("CSS.enable")
                    root = devtools.send("DOM.getDocument")["root"]["nodeId"]
                    node = devtools.send(
                        "DOM.querySelector", {"nodeId": root, "selector": "a.link-card"}
                    )["nodeId"]

                    def force(*states, node=node):
                        devtools.send(
                            "CSS.forcePseudoState", {"nodeId": node, "forcedPseudoClasses": states}
                        )

                    # Pressed: a little smaller and darker, not sunk.
                    force("active", "hover")
                    self.assertEqual(self.styles(self.settled(card), *pressed), pressed)
                    # Let go: a phone still counts the tapped card as hovered; it looks at rest.
                    force("hover")
                    self.assertEqual(self.styles(self.settled(card), *rest), rest)

    def test_reduced_motion_cards_only_change_colour(self):
        self.open()  # reduced motion
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/questionnaire_list?choose=self")
            card = self.page.locator("a.link-card").first
            before = card.bounding_box()
            card.hover()
            self.assertEqual(card.bounding_box(), before)
            self.assertEqual(
                self.styles(card, "transform", "boxShadow", "backgroundColor"),
                {
                    "transform": "none",
                    "boxShadow": self.REST_SHADOW,
                    "backgroundColor": self.HOVERED_CARD,
                },
            )
            self.page.mouse.down()
            self.assertEqual(card.bounding_box(), before)
            self.assertEqual(
                self.styles(card, "transform", "boxShadow", "backgroundColor"),
                {
                    "transform": "none",
                    "boxShadow": self.REST_SHADOW,
                    "backgroundColor": self.PRESSED_CARD,
                },
            )
            # No ripple, and nothing else animates either.
            self.assertEqual(self.page.evaluate(f"{TIMED_ANIMATIONS}.length"), 0)
            self.page.mouse.move(0, 0)
            self.page.mouse.up()

    def test_boxes_that_cannot_be_clicked_stay_still(self):
        record = self.submission(self.hhie_s, [2] * 10)
        aided = self.submission(self.hhie_s, [0] * 10, wearing=True)
        ioi = self.submission(Questionnaire.objects.get(code="ioi-ha"), [3] * 7, wearing=True)
        Submission.objects.filter(pk=ioi.pk).update(norm_group=NormGroup.UNGROUPED)
        # #159: the step cards are the new-user home's own elements, so check them signed out.
        # #471: the 空狀態首頁's dashed box of steps since.
        home_cases = (("/", ".empty-preview"),)
        cases = (
            ("/my_hearing?questionnaire=hhie-s", ".records-score"),
            (f"/submission/{record.pk}", ".result-banner"),
            # #192: batch 1's new boxes, an IOI-HA item and the comparison page's result card.
            (f"/submission/{ioi.pk}", ".ioi-item"),
            (
                f"/comparisons/{self.hhie_s.pk}?unaided={record.pk}&aided={aided.pk}"
                "&action=preview",
                '[aria-labelledby="preview-title"]',
            ),
        )
        every_style = """el => Object.fromEntries(
            [...getComputedStyle(el)].map(p => [p, getComputedStyle(el).getPropertyValue(p)])
        )"""

        def check(path, selector):
            self.page.goto(f"{self.live_server_url}{path}")
            if selector == ".ioi-item":  # #461: behind 看完整說明
                self.page.locator(".result-details > summary").click()
                self.page.mouse.move(0, 0)
            box = self.page.locator(selector).first
            box.scroll_into_view_if_needed()
            before = (box.bounding_box(), box.evaluate(every_style))
            box.hover()
            self.settled(box)
            self.assertEqual((box.bounding_box(), box.evaluate(every_style)), before)
            self.page.mouse.down()
            self.settled(box)
            self.assertEqual((box.bounding_box(), box.evaluate(every_style)), before)
            self.page.mouse.up()

        with self.saving_artifacts():
            # Spec #655 (#673): the dashed box is a signed-in user's without records now.
            with_records = self.cookie
            self.cookie = signed_in_without_records(self, "boxes_still_e2e")
            self.open(motion=True)
            for path, selector in home_cases:
                with self.subTest(box=selector):
                    check(path, selector)
            self.cookie = with_records
            self.open(motion=True)
            for path, selector in cases:
                with self.subTest(box=selector):
                    check(path, selector)

    # #750 (spec #741, ADR 0077): at 0 and full marks the knob sits on the arc's feet, inside
    # the gauge; the score's arc draws itself once, and stands still with reduced motion.
    def test_gauge_knob_stays_inside_and_the_arc_draws_once(self):
        records = {
            0: self.submission(self.hhie_s, [0] * 10),
            40: self.submission(self.hhie_s, [4] * 10),
        }
        for motion in (False, True):
            self.open(motion=motion)
            with self.saving_artifacts():
                for total, record in records.items():
                    with self.subTest(total=total, motion=motion):
                        self.page.goto(f"{self.live_server_url}/submission/{record.pk}")
                        track = self.page.locator(".score-ruler-track").bounding_box()
                        dot = self.page.locator(".score-ruler-dot").bounding_box()
                        centre = dot["x"] + dot["width"] / 2
                        self.assertGreaterEqual(centre, track["x"] - 1)
                        self.assertLessEqual(centre, track["x"] + track["width"] + 1)
                with self.subTest(page="home gauge", motion=motion):
                    self.page.goto(f"{self.live_server_url}/")
                    gauge = self.page.locator(".gauge").bounding_box()
                    knob = self.page.locator(".gauge-knob").bounding_box()
                    self.assertGreaterEqual(knob["x"], gauge["x"])
                    self.assertLessEqual(knob["x"] + knob["width"], gauge["x"] + gauge["width"])
                    arc = self.page.locator(".gauge-arc-current")
                    if motion:
                        self.assertEqual(self.style(arc, "animationName"), "play-once-draw")
                        self.assertEqual(self.style(arc, "animationIterationCount"), "1")
                        arc.evaluate("el => Promise.all(el.getAnimations().map(a => a.finished))")
                    else:
                        self.assertEqual(self.style(arc, "animationName"), "none")
                    self.assertEqual(self.style(arc, "strokeDashoffset"), "0px")

    # #756 (spec #741, ADR 0077, canvas TrendA): the trend chart's line and points draw from the
    # left once, then the scores fade in; with reduced motion they are simply there. The dates
    # under it are month/day.
    def test_trend_line_draws_once_or_is_simply_there(self):
        taipei = ZoneInfo("Asia/Taipei")
        earlier = self.submission(self.hhie_s, [4] * 5 + [0] * 5)
        moment = datetime(2026, 5, 22, 10, tzinfo=taipei)
        Submission.objects.filter(pk=earlier.pk).update(created_at=moment)
        self.submission(self.hhie_s, [4] * 3 + [0] * 7)
        today = timezone.localdate()
        for motion in (False, True):
            self.open(motion=motion, width=390)
            with self.saving_artifacts(), self.subTest(motion=motion):
                self.page.goto(f"{self.live_server_url}/my_hearing?questionnaire=hhie-s")
                ticks = self.page.locator("#trend-plot .recharts-cartesian-axis-tick-value")
                expect(ticks).to_have_text(["5/22", f"{today.month}/{today.day}"])
                plot = self.page.locator("#trend-plot")
                # Clear of the tab bar fixed over the foot of a phone's screen.
                plot.evaluate("el => el.scrollIntoView({ block: 'center' })")
                expect(plot).to_have_attribute("data-in-view", "")
                parts = {
                    "line": (plot.locator(".recharts-zIndex-layer_400"), "play-once-trace"),
                    "points": (plot.locator(".recharts-zIndex-layer_600"), "play-once-trace"),
                    "scores": (plot.locator(".recharts-label-list").first, "play-once-fade"),
                }
                for name, (part, animation) in parts.items():
                    with self.subTest(part=name):
                        self.assertEqual(
                            self.style(part, "animationName"), animation if motion else "none"
                        )
                        if motion:
                            self.assertEqual(self.style(part, "animationIterationCount"), "1")
                            part.evaluate(
                                "el => Promise.all(el.getAnimations().map(a => a.finished))"
                            )
                        # Whole at the end, or from the start.
                        self.assertEqual(self.style(part, "clipPath"), "none")
                        self.assertEqual(self.style(part, "opacity"), "1")
                # The bands and their names never move.
                for still in (".recharts-reference-area", ".trend-band-name"):
                    self.assertEqual(self.style(plot.locator(still).first, "animationName"), "none")

    # #756 follow-up: halfway through, the line and points are partly uncovered, a wipe from the
    # left. A clip-path ending at none cannot be tweened, so they popped in all at once instead.
    def test_trend_line_is_half_drawn_halfway(self):
        earlier = self.submission(self.hhie_s, [4] * 5 + [0] * 5)
        Submission.objects.filter(pk=earlier.pk).update(
            created_at=timezone.now() - timedelta(days=40)
        )
        self.submission(self.hhie_s, [4] * 3 + [0] * 7)
        self.open(motion=True, width=390)
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/my_hearing?questionnaire=hhie-s")
            plot = self.page.locator("#trend-plot")
            expect(plot.locator(".trend-dot")).to_have_count(2)
            for name, layer in (("line", "_400"), ("points", "_600")):
                with self.subTest(part=name):
                    # Frozen 0.3 s delay + 0.5 s of the 1 s wipe in.
                    clip = plot.locator(f".recharts-zIndex-layer{layer}").evaluate(
                        "el => { const a = el.getAnimations()[0]; a.pause();"
                        " a.currentTime = 800; return getComputedStyle(el).clipPath; }"
                    )
                    self.assertRegex(clip, r"^inset\(0px [1-9]\d?(\.\d+)?% 0px 0px\)$")

    # Result pages tidy-up: THI's five levels in three colours draw five gauge arcs (#750; score
    # bar segments before), the higher of two in one colour deeper; every dropdown on the page is
    # a full touch target.
    def test_thi_bar_and_legend_shade_levels_sharing_a_colour(self):
        call_command("seed_questionnaires", verbosity=0)
        thi = Questionnaire.objects.get(code="thi")
        record = self.submission(thi, [4] * 12 + [0] * 13)  # 48: 中度障礙
        # Each level's colour on the horizontal score ruler; the score's band is full opacity.
        bands_expected = [
            ("rgb(20, 87, 60)", "0.3"),
            ("rgb(112, 72, 0)", "0.3"),
            ("rgb(112, 72, 0)", "1"),
            ("rgb(143, 42, 18)", "0.3"),
            ("rgb(143, 42, 18)", "0.52"),
        ]
        # The trend chart's bands: each level's pale colour, the higher of two deeper.
        fills = [
            "rgb(227, 244, 236)",
            "rgb(255, 244, 214)",
            "rgb(249, 221, 150)",
            "rgb(254, 236, 231)",
            "rgb(246, 195, 179)",
        ]
        self.open(width=390)
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/submission/{record.pk}")
            ruler_bands = self.page.locator(".score-ruler-band").all()
            self.assertEqual(
                [(self.style(b, "backgroundColor"), self.style(b, "opacity")) for b in ruler_bands],
                bands_expected,
            )
            # 看每一題的回答, and since 2026-11-21 這個分數怎麼算's 看各級的分數 (its 看完整建議
            # gone since the owner's acceptance that day), open on the page.
            for row in self.page.locator(".result-details > summary").all():
                row.click()
            summaries = self.page.locator("main details > summary").all()
            self.assertEqual(len(summaries), 2)
            for summary in summaries:
                self.assertGreaterEqual(summary.bounding_box()["height"], 44)
            self.page.goto(f"{self.live_server_url}/my_hearing?questionnaire=thi")
            # #756: the chart's own bands, bottom first; their names are in them.
            bands = self.page.locator("#trend-plot .recharts-reference-area-rect")
            expect(bands).to_have_count(5)
            self.assertEqual([self.style(b, "fill") for b in bands.all()], fills)

    def test_keyboard_focus_keeps_cards_still_with_a_ring(self):
        self.open(motion=True)
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/questionnaire_list?choose=self")
            card = self.page.locator("a.link-card").first
            before = card.bounding_box()
            for _ in range(30):
                self.page.keyboard.press("Tab")
                if card.evaluate("el => el === document.activeElement"):
                    break
            else:
                self.fail("Tab never reached the first questionnaire card")
            self.assertTrue(card.evaluate("el => el.matches(':focus-visible')"))
            self.settled(card)
            self.assertEqual(card.bounding_box(), before)
            self.assertEqual(
                self.styles(card, "transform", "outline", "outlineOffset"),
                {
                    "transform": "none",
                    "outline": f"{self.PRIMARY} solid 4px",  # 0.25rem, drawn in whole pixels
                    "outlineOffset": "2px",  # 0.125rem
                },
            )


class ColourOnlyFeedbackTest(SavesFailureArtifacts, OnAPhone, StaticLiveServerTestCase):
    """#328 (spec #326 A2, A3, A4, C1, C2, D1; ADR 0028): pressing, and hovering with a mouse,
    changes colour only; nothing moves or changes size. Presses are forced the way DevTools does:
    headless Chromium on Linux never sets :active from simulated touch (CI probe, 2026-10-22)."""

    fixtures = ("questions_fixture.json",)
    PRIMARY = "rgb(0, 102, 204)"
    WHITE = "rgb(255, 255, 255)"
    CLEAR = "rgba(0, 0, 0, 0)"
    GREY_EDGE = "rgb(210, 210, 215)"
    # The light blues the dropdowns' title bars already use, and the deeper one beside them.
    BRAND_SOFT = "rgb(238, 245, 252)"
    SURFACE = "rgb(245, 245, 247)"
    BRAND_SELECTED = "rgb(230, 240, 251)"
    BRAND_SOFT_DEEP = "rgb(214, 231, 250)"
    HEADING = "rgb(29, 29, 31)"
    # #759: a chosen option's second blue edge, inside its border.
    DOUBLE_EDGE = "rgb(0, 102, 204) 0px 0px 0px 2px inset"
    # D1: the thick blue edge on an open dropdown's left, 0.3rem at the 18px base, painted on its
    # background (a 並列區塊 keeps no shadow, ADR 0024).
    OPEN_EDGE = "linear-gradient(to right, rgb(0, 102, 204) 5.4px, rgba(0, 0, 0, 0) 5.4px)"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def setUp(self):
        self.user = consented_user(username="colour_feedback_e2e")
        self.hhie_s = Questionnaire.objects.get(code="hhie-s")
        self.client.force_login(self.user)
        self.cookie = {
            "name": settings.SESSION_COOKIE_NAME,
            "value": self.client.cookies[settings.SESSION_COOKIE_NAME].value,
            "url": self.live_server_url,
        }

    def open(self, width=1024, javascript=True, touch=False):
        # Reduced motion, so a colour is read at its final value; touch is a phone without a mouse.
        self.context = self.browser.new_context(
            viewport={"width": width, "height": 900},
            java_script_enabled=javascript,
            reduced_motion="reduce",
            has_touch=touch,
            is_mobile=touch,
        )
        self.context.add_cookies([self.cookie])
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.page = self.context.new_page()
        self.addCleanup(self.context.close)

    def style(self, locator, prop, pseudo=None):
        return locator.evaluate(
            "(el, [prop, pseudo]) => getComputedStyle(el, pseudo)[prop]", [prop, pseudo]
        )

    def submission(self, questionnaire, scores, wearing=False):
        record = Submission.objects.create(
            user=self.user, questionnaire=questionnaire, wearing_hearing_aid=wearing
        )
        Answer.objects.bulk_create(
            Answer(submission=record, question=question, score=score)
            for question, score in zip(questionnaire.questions.all(), scores, strict=True)
        )
        return record

    def audiogram(self, tested_on):
        audiogram = Audiogram.objects.create(user=self.user, tested_on=tested_on)
        AudiogramPoint.objects.bulk_create(
            AudiogramPoint(audiogram=audiogram, ear=ear, conduction="air", frequency=f, db=40)
            for ear in ("right", "left")
            for f in (500, 1000, 2000, 4000)
        )
        return audiogram

    def under(self, target, *states, props=("backgroundColor",), of=None):
        """The props of `of` (the target itself by default) while `states` are forced on the
        target; neither moves nor changes size meanwhile."""
        of = of or target
        before = (target.bounding_box(), of.bounding_box())
        devtools = self.context.new_cdp_session(self.page)
        devtools.send("DOM.enable")
        devtools.send("CSS.enable")
        target.evaluate("el => el.setAttribute('data-e2e-forced', '')")
        root = devtools.send("DOM.getDocument")["root"]["nodeId"]
        node = devtools.send("DOM.querySelector", {"nodeId": root, "selector": "[data-e2e-forced]"})
        target.evaluate("el => el.removeAttribute('data-e2e-forced')")
        devtools.send(
            "CSS.forcePseudoState", {"nodeId": node["nodeId"], "forcedPseudoClasses": list(states)}
        )
        try:
            values = {prop: self.style(of, prop) for prop in props}
            self.assertEqual((target.bounding_box(), of.bounding_box()), before)
            self.assertEqual(self.style(target, "transform"), "none")
        finally:
            devtools.send(
                "CSS.forcePseudoState", {"nodeId": node["nodeId"], "forcedPseudoClasses": []}
            )
            devtools.detach()
        return values if len(props) > 1 else values[props[0]]

    # A2: the tab or half not chosen turns light blue under a mouse and a step deeper pressed;
    # the chosen one, #465's framed pale blue pill (the #464 mockup D1 A), stays as it is.
    def test_tabs_and_switches_change_colour_when_hovered_or_pressed(self):
        self.submission(self.hhie_s, [2] * 10)
        self.submission(Questionnaire.objects.get(code="ioi-ha"), [3] * 7)
        self.audiogram(date(2026, 9, 1))
        self.audiogram(date(2026, 9, 28))
        cases = (
            # (name, page, navigation, the other one at rest, hovered, pressed)
            (
                "questionnaire tabs",
                "/my_hearing?questionnaire=hhie-s",
                "問卷",
                self.SURFACE,
                self.BRAND_SOFT,
                self.BRAND_SELECTED,
            ),
            # The two halves sit on a pale grey track (#465): hovered pale blue, pressed deeper.
            (
                "records switch",
                "/audiograms",
                "紀錄種類",
                self.CLEAR,
                self.BRAND_SOFT,
                self.BRAND_SOFT_DEEP,
            ),
            (
                "ear switch",
                "/audiograms/compare",
                "選耳朵",
                self.CLEAR,
                self.BRAND_SOFT,
                self.BRAND_SOFT_DEEP,
            ),
        )
        self.open()
        with self.saving_artifacts():
            for name, path, label, rest, hovered, pressed in cases:
                with self.subTest(name):
                    self.page.goto(f"{self.live_server_url}{path}")
                    nav = self.main().get_by_role("navigation", name=label)
                    other = nav.locator("a:not([aria-current])").first
                    track = self.style(nav, "backgroundColor")
                    expected_rest = self.WHITE if name == "questionnaire tabs" else rest
                    expected_pressed = (
                        self.BRAND_SELECTED if name == "questionnaire tabs" else pressed
                    )
                    self.assertEqual(self.style(other, "backgroundColor"), expected_rest)
                    self.assertEqual(self.under(other, "hover"), hovered)
                    self.assertEqual(self.under(other, "hover", "active"), expected_pressed)
                    for colour in (hovered, expected_pressed):
                        self.assertNotIn(colour, (expected_rest, track))
                    current = nav.locator("[aria-current]")
                    props = ("backgroundColor", "backgroundImage", "color")
                    at_rest = {prop: self.style(current, prop) for prop in props}
                    if name == "questionnaire tabs":
                        self.assertEqual(at_rest["backgroundColor"], self.HEADING)
                        self.assertEqual(at_rest["color"], self.WHITE)
                    else:
                        self.assertEqual(at_rest["backgroundColor"], self.WHITE)
                        self.assertEqual(at_rest["color"], self.HEADING)
                    self.assertEqual(at_rest["backgroundImage"], "none")
                    for states in (("hover",), ("hover", "active")):
                        self.assertEqual(self.under(current, *states, props=props), at_rest)

    # #441: the speech banana page's ear switch is buttons, not links, and answers the same.
    def test_speech_banana_ear_switch_changes_colour_when_hovered_or_pressed(self):
        audiogram = self.audiogram(date(2026, 9, 1))
        self.open()
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/audiograms/{audiogram.pk}/speech-banana")
            ears = self.main().get_by_role("group", name="選耳朵")
            other = ears.get_by_role("button", name="左耳")
            self.assertEqual(self.style(other, "backgroundColor"), self.CLEAR)
            self.assertEqual(self.under(other, "hover"), self.BRAND_SOFT)
            self.assertEqual(self.under(other, "hover", "active"), self.BRAND_SOFT_DEEP)
            current = ears.get_by_role("button", name="右耳")
            props = ("backgroundColor", "backgroundImage", "color")
            at_rest = {prop: self.style(current, prop) for prop in props}
            self.assertEqual(at_rest["backgroundColor"], self.WHITE)
            self.assertEqual(at_rest["color"], self.HEADING)
            self.assertEqual(at_rest["backgroundImage"], "none")
            for states in (("hover",), ("hover", "active")):
                self.assertEqual(self.under(current, *states, props=props), at_rest)

    # A3 with W1 (ADR 0043): under the finger a tab turns pale blue, the current tab's solid blue
    # pill (#748) a step deeper; the wide screens' top bar does the same. Colour only.
    def test_navigation_items_change_colour_when_pressed(self):
        self.open(width=390, touch=True)
        self.assertFalse(self.page.evaluate("matchMedia('(hover: hover)').matches"))
        with self.saving_artifacts():
            for width in (390, 1024):
                with self.subTest(width=width):
                    if width == 1024:
                        self.open()
                    self.page.goto(f"{self.live_server_url}/questionnaire_list")
                    nav = self.page.get_by_role("navigation", name="主要導覽")
                    other = nav.get_by_role("link", name="紀錄")
                    self.assertEqual(self.style(other, "backgroundColor"), self.CLEAR)
                    self.assertEqual(self.under(other, "hover", "active"), self.BRAND_SOFT)
                    current = nav.locator('a[aria-current="page"]')
                    self.assertEqual(self.style(current, "backgroundColor"), self.PRIMARY)
                    self.assertEqual(self.under(current, "hover", "active"), "rgb(0, 68, 136)")

    # A4: a text link's underline thickens under a mouse, and a light blue shows behind its
    # words while it is pressed.
    def test_text_links_thicken_when_hovered_and_tint_when_pressed(self):
        # A link inside a sentence on the privacy page, its closing 有問題或要刪除資料？. It was a
        # result page's step link until the owner's acceptance (2026-11-21) took 看完整建議, the
        # last of them, away.
        self.open()
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/privacy")
            page_link = self.main().get_by_role("link", name="hearwellweb@gmail.com").last
            footer_link = self.page.get_by_role("contentinfo").get_by_role(
                "link", name="隱私權說明"
            )
            for name, link in (("in a sentence", page_link), ("footer", footer_link)):
                with self.subTest(name):
                    link.scroll_into_view_if_needed()
                    rest = self.style(link, "textDecorationThickness")
                    self.assertNotEqual(rest, "3px")
                    self.assertEqual(self.style(link, "backgroundColor"), self.CLEAR)
                    hovered = self.under(
                        link, "hover", props=("textDecorationLine", "textDecorationThickness")
                    )
                    self.assertEqual(
                        hovered,
                        {"textDecorationLine": "underline", "textDecorationThickness": "3px"},
                    )
                    self.assertEqual(self.under(link, "hover", "active"), self.BRAND_SELECTED)

    def choices(self, scope):
        return scope.locator("div.choice-group label")

    def choose_one(self, scope):
        """Chooses the first answer not yet chosen and gives back its label."""
        choices = self.choices(scope)
        expect(choices.first).to_be_visible()
        checked = choices.evaluate_all("labels => labels.map((l) => l.control.checked)")
        choice = choices.nth(checked.index(False))
        # Where each answer is on the page, whatever the click scrolls.
        on_page = """labels => labels.map((label) => {
            const box = label.getBoundingClientRect();
            return [box.x + scrollX, box.y + scrollY, box.width, box.height];
        })"""
        boxes = choices.evaluate_all(on_page)
        choice.click()
        self.page.mouse.move(0, 0)
        expect(choice.get_by_role("radio")).to_be_checked()
        # Every answer keeps the tick's room, so choosing one moves nothing.
        self.assertEqual(choices.evaluate_all(on_page), boxes)
        return choice

    def answer_pages(self):
        """Each kind of answer choice: the React page, the web form without JavaScript, the
        comparison pages' cards, and since #759 a route stop's question and the family pages'
        點選看說明. (name, JavaScript, path, where the choices are, an opener)."""
        self.submission(self.hhie_s, [2] * 10)
        self.submission(self.hhie_s, [4] * 10)
        self.submission(self.hhie_s, [0] * 10, wearing=True)
        self.audiogram(date(2026, 9, 1))
        self.audiogram(date(2026, 9, 28))

        def open_first_pick(page):
            page.get_by_role("main").locator("details summary").first.click()

        return (
            ("React answer page", True, f"/questionnaire/{self.hhie_s.pk}", "#answer-app", None),
            ("web form", False, f"/questionnaire/{self.hhie_s.pk}", "#answer-form", None),
            ("comparison page", True, f"/comparisons/{self.hhie_s.pk}", "main", None),
            ("audiogram comparison", True, "/audiograms/compare", "main", open_first_pick),
            # 戴哪一耳？ only: the question has others, hidden till the fitting needs them.
            (
                "route stop question",
                True,
                "/guide/after-fitting",
                "#stop-question fieldset:has(input[name=ear])",
                None,
            ),
            ("family pick", True, "/family/reluctant", "[data-pick-explain]", None),
        )

    # C1: the chosen answer has a tick on its right; the others stay white. #759: everywhere
    # it is #755's (canvas ProAnswer, spec #741 P10), the soft blue with the heading's dark
    # words, a double blue edge and a solid blue tick, where it was dark blue with white words.
    def test_chosen_answers_turn_soft_blue_with_a_double_edge_and_a_tick(self):
        with self.saving_artifacts():
            for name, javascript, path, where, opener in self.answer_pages():
                with self.subTest(name):
                    self.open(javascript=javascript)
                    self.page.goto(f"{self.live_server_url}{path}")
                    if opener:
                        opener(self.page)
                    scope = self.page.locator(where)
                    choice = self.choose_one(scope)
                    props = ("backgroundColor", "color", "borderTopColor", "boxShadow")
                    self.assertEqual(
                        {prop: self.style(choice, prop) for prop in props},
                        {
                            "backgroundColor": self.BRAND_SELECTED,
                            "color": self.HEADING,
                            "borderTopColor": self.PRIMARY,
                            "boxShadow": self.DOUBLE_EDGE,
                        },
                    )
                    tick = {
                        prop: self.style(choice, prop, "::after")
                        for prop in ("content", "backgroundColor", "backgroundImage", "width")
                    }
                    self.assertNotEqual(tick["content"], "none")
                    self.assertEqual(tick["backgroundColor"], self.PRIMARY)
                    self.assertIn("svg", tick["backgroundImage"])
                    self.assertGreater(float(tick["width"].removesuffix("px")), 0)
                    if where not in self.ANSWER_PAGE:
                        # #759 (the owner's addition): off the answer page only the chosen look
                        # changes; the round radio button shows at its size, the answer too.
                        radio = choice.get_by_role("radio")
                        self.assertEqual(
                            [self.style(radio, prop) for prop in ("opacity", "width")],
                            ["1", "27px"],  # 1.5rem
                        )
                        self.assertEqual(self.style(choice, "minHeight"), "63px")  # 3.5rem
                    group = choice.locator(
                        "xpath=ancestor::div[contains(@class, 'choice-group')][1]"
                    )
                    others = group.locator("label").filter(
                        has=self.page.locator("input:not(:checked)")
                    )
                    self.assertGreater(others.count(), 0)
                    for other in others.all():
                        self.assertEqual(self.style(other, "backgroundColor"), self.WHITE)
                        # Only the tick's empty room: no colour, no tick.
                        room = [
                            self.style(other, prop, "::after")
                            for prop in ("backgroundColor", "backgroundImage")
                        ]
                        self.assertEqual(room, [self.CLEAR, "none"])

    ANSWER_PAGE = ("#answer-app", "#answer-form")

    # #759 acceptance 2: off the answer page, which #755 covers, the keyboard still chooses an
    # answer, and it is still a radio button named by its words and checked.
    def test_a_keyboard_chooses_and_a_screen_reader_hears_it_chosen(self):
        with self.saving_artifacts():
            for name, javascript, path, where, opener in self.answer_pages():
                if where in self.ANSWER_PAGE:
                    continue
                with self.subTest(name):
                    self.open(javascript=javascript)
                    self.page.goto(f"{self.live_server_url}{path}")
                    if opener:
                        opener(self.page)
                    choices = self.choices(self.page.locator(where))
                    expect(choices.first).to_be_visible()
                    checked = choices.evaluate_all("ls => ls.map((l) => l.control.checked)")
                    choice = choices.nth(checked.index(False))
                    words = choice.inner_text().strip()
                    radio = choice.get_by_role("radio")
                    radio.focus()
                    self.page.keyboard.press("Space")
                    expect(radio).to_be_checked()
                    expect(
                        self.page.locator(where).get_by_role(
                            "radio", name=words, checked=True, exact=True
                        )
                    ).to_have_count(1)
                    # The keyboard's ring around the whole answer, over the chosen look.
                    self.assertEqual(self.style(choice, "outlineStyle"), "solid")
                    self.assertEqual(self.style(choice, "backgroundColor"), self.BRAND_SELECTED)

    # C1: at 200% text on a 320px phone the chosen answer, tick and all, stays on the screen.
    def test_chosen_answer_fits_a_phone_at_double_text_size(self):
        with self.saving_artifacts():
            for name, javascript, path, where, opener in self.answer_pages():
                with self.subTest(name):
                    self.open(width=320, javascript=javascript)
                    self.page.goto(f"{self.live_server_url}{path}")
                    if opener:
                        opener(self.page)
                    choice = self.choose_one(self.page.locator(where))
                    self.assert_fits_a_phone_at_double_text_size(name)
                    widths = choice.evaluate("el => [el.scrollWidth, el.clientWidth]")
                    self.assertLessEqual(widths[0], widths[1])
                    box = choice.bounding_box()
                    self.assertLessEqual(box["x"] + box["width"], 320)

    # C2: an answer under the finger turns light blue with a blue edge before it is let go.
    def test_answers_turn_light_blue_while_pressed(self):
        self.open(width=390, touch=True)
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/questionnaire/{self.hhie_s.pk}")
            choice = self.choices(self.page.locator("#answer-app")).first
            expect(choice).to_be_visible()
            props = ("backgroundColor", "borderTopColor")
            self.assertEqual(
                {prop: self.style(choice, prop) for prop in props},
                {"backgroundColor": self.WHITE, "borderTopColor": "rgb(108, 117, 125)"},
            )
            self.assertEqual(
                self.under(choice, "active", props=props),
                {"backgroundColor": self.BRAND_SOFT, "borderTopColor": self.PRIMARY},
            )

    # D1: an open box dropdown has a thick blue edge on its left and its title bar stays light
    # blue; closed again, it is as before. A line dropdown gets neither. The report's folds are
    # list rows since #471, with almost no inner space, so the edge ran over their words and
    # pictures; the owner had it taken off them (2026-11-12, no side bars, ADR 0043): their title
    # bar alone stays light blue.
    def test_open_dropdowns_get_a_blue_edge_and_keep_their_bar_tinted(self):
        self.submission(self.hhie_s, [2] * 10)
        self.open()

        def check(name, path, fold, edges, edge=True):
            with self.subTest(name):
                if path:
                    self.page.goto(f"{self.live_server_url}{path}")
                details = self.main().locator(fold).first
                summary = details.locator("> summary")
                parts = [details.locator(edge) for edge in edges]
                closed = [self.style(part, "backgroundImage") for part in parts]
                bar = self.style(summary, "backgroundColor")
                self.assertNotIn(self.OPEN_EDGE, closed)
                place = summary.bounding_box()
                summary.click()
                self.page.mouse.move(0, 0)
                expect(details).to_have_attribute("open", "")
                self.assertEqual(summary.bounding_box(), place)
                self.assertEqual(self.style(summary, "backgroundColor"), self.BRAND_SOFT)
                for part in parts:
                    self.assertEqual(
                        self.style(part, "backgroundImage"), self.OPEN_EDGE if edge else "none"
                    )
                summary.click()
                self.page.mouse.move(0, 0)
                expect(details).not_to_have_attribute("open", "")
                self.assertEqual([self.style(part, "backgroundImage") for part in parts], closed)
                self.assertEqual(self.style(summary, "backgroundColor"), bar)

        with self.saving_artifacts():
            check(
                "report fold",
                "/report",
                "details.report-fold",
                ("> summary", "> summary + *"),
                edge=False,
            )
            # #471: add_to_home's phones became list rows that open (mockup #470), so the box
            # checked is the report's answers, inside its open fold.
            self.main().locator("details.report-fold > summary").first.click()
            check(
                "box dropdown",
                None,
                "details.report-answers",
                ("xpath=.", "> summary"),
            )
            with self.subTest("answer page's row"):
                # #463: "這份問卷在問什麼？" is a list row that folds open (E), as the line
                # dropdown: it stays where it was, with no blue edge.
                self.page.goto(f"{self.live_server_url}/questionnaire/{self.hhie_s.pk}")
                about = self.main().get_by_role("button", name="這份問卷在問什麼？")
                place = about.bounding_box()
                about.click()
                self.page.mouse.move(0, 0)
                expect(about).to_have_attribute("aria-expanded", "true")
                self.assertEqual(about.bounding_box(), place)
                self.assertEqual(self.style(about, "backgroundColor"), self.CLEAR)
                for part in (about.locator(".."), about):
                    self.assertEqual(self.style(part, "backgroundImage"), "none")
            with self.subTest("line dropdown"):
                self.page.goto(f"{self.live_server_url}/guide/assessment")
                details = self.main().locator("details").first
                summary = details.locator("> summary")
                summary.click()
                self.page.mouse.move(0, 0)
                expect(details).to_have_attribute("open", "")
                self.assertEqual(self.style(summary, "backgroundColor"), self.BRAND_SOFT)
                for part in (details, summary):
                    self.assertEqual(self.style(part, "backgroundImage"), "none")


# White card rule (ADR 0022, spec #297): the pages WhiteCardRuleTest walks, one tuple per ticket
# so each ticket adds only its own pages. Each entry: (name, signed in, path, or a function that
# takes the test, makes the records the page needs and returns its path).
WHITE_CARD_PAGES_HOME_RESULT = (
    ("home, signed out", False, "/"),
    ("home, returning", True, lambda test: test.returning_home()),
    ("HHIE-S result", True, lambda test: test.result("hhie-s", 2)),
    ("HHIA-S result", True, lambda test: test.result("hhia-s", 2)),
    ("THI result", True, lambda test: test.result("thi", 4)),
)

# #300: the answering pages, and login and register, whose form card is the rule's one exception.
WHITE_CARD_PAGES_ANSWERING = (
    ("answering", True, lambda test: test.answering("hhie-s")),
    (
        "questionnaire list, suggested",
        True,
        "/questionnaire_list?concern=hearing_aid&age_group=older",
    ),
    ("questionnaire list, choose yourself", True, "/questionnaire_list?choose=self"),
    ("login", False, "/login"),
    ("register", False, "/register"),
)

# #301: the records pages, and the IOI-HA, SADL and SSQ12-TW result pages (their item cards
# are #301's).
WHITE_CARD_PAGES_RECORDS = (
    ("my records, questionnaires", True, lambda test: test.trend_records()),
    ("my records, IOI-HA", True, lambda test: test.ioi_ha_records()),
    ("my records, audiograms", True, lambda test: test.audiogram_records()),
    ("audiogram", True, lambda test: test.audiogram_detail()),
    ("new audiogram", True, "/audiograms/new"),
    ("aided and unaided comparison", True, lambda test: test.hhi_comparison()),
    ("IOI-HA result", True, lambda test: test.ioi_ha_result()),
    ("SADL result", True, lambda test: test.result("sadl", 4)),
    ("SSQ12-TW result", True, lambda test: test.result("ssq12-tw", 5)),
)

# #302: the learn pages. Signed in, each chapter that asks its stop's question ends with it.
WHITE_CARD_PAGES_LEARN = (
    ("guide, signed out", False, "/guide"),
    ("guide, with records", True, lambda test: test.guide_with_records()),
    ("guide, without an audiogram", True, lambda test: test.guide_without_audiogram()),
    *((f"guide chapter {slug}", True, f"/guide/{slug}") for slug in HearingAidGuideTest.CHAPTERS),
    *(
        (f"guide chapter {slug}, signed out", False, f"/guide/{slug}")
        for slug in HearingAidGuideTest.CHAPTERS
    ),
    ("guide chapter answered", True, lambda test: test.answered_chapter()),
    ("guide, below the threshold", True, lambda test: test.guide_below_and_not_applicable()),
    ("family guide", False, "/family"),
    ("family guide, signed in", True, "/family"),
    ("learn", False, "/learn"),
    # #397: the Q&A assistant's home and an answer, signed in and out.
    ("Q&A home", False, "/qa"),
    ("Q&A home, signed in", True, "/qa"),
    ("Q&A answer", False, "/qa/brands-and-shops"),
    ("Q&A answer, signed in", True, "/qa/sudden-hearing-loss"),
    # #398: a topic page, signed in and out.
    ("Q&A topic", False, "/qa/topic/hearing-aids"),
    ("Q&A topic, signed in", True, "/qa/topic/hearing-health"),
    # #399: a typed question's results, found and not.
    ("Q&A results", False, lambda test: test.qa_results("耳機補助")),
    ("Q&A results, nothing found", True, lambda test: test.qa_results("今天天氣如何")),
    ("privacy", False, "/privacy"),
)

# The consent page. undecided() deletes the user's consent, so every page checked after it in the
# same test would be sent on to /consent instead (#369): always put it last.
WHITE_CARD_PAGE_CONSENT = (("consent", True, lambda test: test.undecided()),)

# #303: the sharing and account pages.
WHITE_CARD_PAGES_SHARING = (
    ("health report", True, lambda test: test.report()),
    ("share settings", True, lambda test: test.share_settings()),
    ("family's shared report", False, lambda test: test.shared_report()),
    ("account settings", True, "/account"),
)


class WhiteCardRuleTest(SavesFailureArtifacts, OnAPhone, StaticLiveServerTestCase):
    """ADR 0043 (#456): a white page without beige boxes; tappable cards are list rows (E), the
    other blocks flat on the page under their titles (T1). Replaces ADR 0022, 0024 and 0025."""

    fixtures = ("questions_fixture.json",)
    PAGES = (
        WHITE_CARD_PAGES_HOME_RESULT
        + WHITE_CARD_PAGES_ANSWERING
        + WHITE_CARD_PAGES_RECORDS
        + WHITE_CARD_PAGES_LEARN
        + WHITE_CARD_PAGES_SHARING
    )
    WHITE = "rgb(255, 255, 255)"
    CLEAR = "rgba(0, 0, 0, 0)"
    # ADR 0043: thin grey lines part rows; the strong grey is for an edge that must show (3:1).
    LINE = "rgb(224, 224, 224)"
    LINE_STRONG = "rgb(138, 148, 163)"
    SURFACE = "rgb(245, 245, 247)"  # P3's 提示框 grey
    HEADING = "rgb(29, 29, 31)"
    # T1: a section title is 22px on the 18px body text.
    SECTION_TITLE_RATIO = 22 / 18
    # The beiges ADR 0043 took off: the page, the footer, the 並列區塊, the 段落框 and its bar.
    OLD_BEIGES = (
        "rgb(250, 247, 242)",
        "rgb(243, 237, 227)",
        "rgb(236, 227, 212)",
        "rgb(245, 239, 229)",
        "rgb(224, 210, 184)",
    )
    # #316: what is not white inside a pale blue box (119's line, 建議您下一步's icon tile and
    # reason) is this deeper light blue, so it still stands out.
    BLUE_SOFT = "rgb(238, 245, 252)"
    # Every colour of text in an element: its own and its descendants' that hold words directly.
    # Given true, text on a colour of its own inside the element (a filled button, a level badge,
    # a step's number circle) is left out: only what sits on the element's own background.
    TEXT_COLOURS = """(el, skipOwnBackgrounds) => [el, ...el.querySelectorAll("*")]
        .filter((node) => [...node.childNodes]
            .some((child) => child.nodeType === Node.TEXT_NODE && child.textContent.trim()))
        .filter((node) => {
            if (!skipOwnBackgrounds) return true;
            for (let at = node; at !== el; at = at.parentElement) {
                const style = getComputedStyle(at);
                if (style.backgroundColor !== "rgba(0, 0, 0, 0)"
                    || style.backgroundImage !== "none") return false;
            }
            return true;
        })
        .map((node) => getComputedStyle(node).color)"""
    PRIMARY = "rgb(0, 102, 204)"
    # What ADR 0043 took off, anywhere on the page: a beige background, or a coloured bar down
    # one side of a block (a border on the left only, thicker than a line). The meter's limit
    # line (.meter-scale) is part of its drawing, not a block's bar.
    BEIGE_OR_SIDE_BARS = """(beiges) => [...document.querySelectorAll("body, body *")]
        .filter((el) => {
            const style = getComputedStyle(el);
            const sideBar = parseFloat(style.borderLeftWidth) > 2
                && parseFloat(style.borderRightWidth) === 0
                && !el.matches(".meter-scale");
            return beiges.includes(style.backgroundColor) || sideBar;
        })
        .map((el) => el.outerHTML.slice(0, 120))"""
    # Spec #297 acceptance 12: a block in main that runs past the screen's right edge, or hides
    # part of what it holds sideways. The page's own width misses both when a block clips.
    # Visually hidden text (1px wide on purpose) is left out.
    # My guide's 引導卡 (#779) scroll sideways within their own row, by design: the row and the
    # cards past its edge are left out here; HearingAidGuideTest checks each card scrolled to.
    CUT_OFF = """() => [...document.querySelectorAll("main *")]
        .filter((el) => !el.closest(".guide-cards"))
        .filter((el) => el.clientWidth > 1 || getComputedStyle(el).display === "inline")
        .filter((el) => el.getBoundingClientRect().right > document.documentElement.clientWidth
            || (getComputedStyle(el).overflowX !== "visible" && el.scrollWidth > el.clientWidth))
        .map((el) => el.outerHTML.slice(0, 120))"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def setUp(self):
        call_command("seed_questionnaires", verbosity=0)
        self.user = consented_user(username="white_card_e2e")
        self.client.force_login(self.user)
        self.cookie = {
            "name": settings.SESSION_COOKIE_NAME,
            "value": self.client.cookies[settings.SESSION_COOKIE_NAME].value,
            "url": self.live_server_url,
        }

    def open(self, signed_in, width=1024, javascript=True):
        self.context = self.browser.new_context(
            viewport={"width": width, "height": 900},
            reduced_motion="reduce",
            java_script_enabled=javascript,
        )
        if signed_in:
            self.context.add_cookies([self.cookie])
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.page = self.context.new_page()
        self.addCleanup(self.context.close)

    def answered(self, code, score):
        """A record of code with every item scored score."""
        questionnaire = Questionnaire.objects.get(code=code)
        record = Submission.objects.create(
            user=self.user, questionnaire=questionnaire, wearing_hearing_aid=False
        )
        Answer.objects.bulk_create(
            Answer(submission=record, question=question, score=score)
            for question in questionnaire.questions.all()
        )
        return record

    def result(self, code, score):
        return f"/submission/{self.answered(code, score).pk}"

    def returning_home(self):
        self.answered("hhie-s", 2)
        return "/"

    # #302: the learn pages' records.
    def guide_with_records(self):
        """My guide with all its parts: a life impact result and 55 dB in both ears (45.0%),
        so 記錄聽力圖 is a done stop above 您在這裡."""
        self.answered("hhie-s", 2)
        audiogram = Audiogram.objects.create(user=self.user, tested_on=date(2026, 10, 1))
        AudiogramPoint.objects.bulk_create(
            AudiogramPoint(audiogram=audiogram, ear=ear, conduction="air", frequency=f, db=55)
            for ear in ("right", "left")
            for f in (500, 1000, 2000, 4000)
        )
        return "/guide"

    def guide_without_audiogram(self):
        """My guide with a life impact result and no audiogram: 聽力圖 asks for one."""
        self.answered("hhie-s", 2)
        return "/guide"

    def guide_below_and_not_applicable(self):
        """My guide whose route has every kind of stop (#321): 已完成 (記錄聽力圖), 您在這裡,
        估算未達門檻 (30 and 20 dB, about 0%) and 不適用 (bought paying otherwise: form 25 and
        the payout), the 補助站 shown by 正在申請 (#596), which keeps the assessment undone so
        its estimate is marked; it is the 您在這裡 too, the stop after the audiogram (ADR
        0074). After the chapter answered (in the white card rule's pages), its
        answer is set again and this audiogram is the newer one."""
        self.answered("hhie-s", 2)
        audiogram = Audiogram.objects.create(user=self.user, tested_on=date(2026, 10, 2))
        AudiogramPoint.objects.bulk_create(
            AudiogramPoint(audiogram=audiogram, ear=ear, conduction="air", frequency=f, db=db)
            for ear, db in (("right", 30), ("left", 20))
            for f in (500, 1000, 2000, 4000)
        )
        AidAndSubsidy.objects.update_or_create(
            user=self.user, defaults={"certificate": "applying", "subsidy": "other"}
        )
        return "/guide"

    def qa_results(self, question):
        """#399: a question typed on the Q&A home, so the session has its results."""
        self.page.goto(f"{self.live_server_url}/qa")
        self.page.get_by_label("請輸入您想問的事").fill(question)
        self.page.get_by_role("button", name="找答案").click()
        self.page.wait_for_url("**/qa/results")
        return "/qa/results"

    def answered_chapter(self):
        """The assessment chapter after its question: 已記下 and the button back to my guide."""
        AidAndSubsidy.objects.create(user=self.user, certificate="yes")
        return "/guide/assessment"

    def undecided(self):
        """The consent page, shown only to someone who has not agreed yet."""
        self.user.consents.all().delete()
        return "/consent"

    def assert_titled(self, heading):
        """Display/section title: semibold/bold in heading colour, with no bar beside it."""
        self.assertEqual(self.style(heading, "borderLeftWidth"), "0px")
        self.assertEqual(self.style(heading, "color"), self.HEADING)
        self.assertIn(self.style(heading, "fontWeight"), ("600", "700"))

    # #303: the report with a questionnaire's part and the audiogram, the share page with a live
    # link (all three steps filled in), and the family's copy through that link.
    def report(self):
        self.answered("hhie-s", 2)
        self.audiogram()
        return "/report"

    def share_settings(self):
        self.report()
        ReportShare.objects.create(user=self.user)
        return "/share"

    def shared_report(self):
        self.report()
        return f"/shared/{ReportShare.objects.create(user=self.user).token}/report"

    # #300's helpers.
    def answering(self, code):
        return f"/questionnaire/{Questionnaire.objects.get(code=code).pk}"

    # #301: the records the records pages show.
    def trend_records(self):
        self.answered("hhie-s", 2)
        self.answered("hhie-s", 4)
        return "/my_hearing?questionnaire=hhie-s"

    def ioi_ha(self):
        """An IOI-HA record below the norm on every item, grouped by an unaided HHIE-S."""
        questionnaire = Questionnaire.objects.get(code="ioi-ha")
        record = Submission.objects.create(
            user=self.user,
            questionnaire=questionnaire,
            norm_group=NormGroup.MILD_MODERATE,
            norm_basis=self.answered("hhie-s", 2),
            wearing_hearing_aid=True,
        )
        Answer.objects.bulk_create(
            Answer(submission=record, question=question, score=1)
            for question in questionnaire.questions.all()
        )
        return record

    def ioi_ha_result(self):
        return f"/submission/{self.ioi_ha().pk}"

    def ioi_ha_records(self):
        self.ioi_ha()
        return "/my_hearing?questionnaire=ioi-ha"

    def audiogram(self):
        audiogram = Audiogram.objects.create(user=self.user, tested_on=date(2026, 9, 28))
        AudiogramPoint.objects.bulk_create(
            AudiogramPoint(audiogram=audiogram, ear=ear, conduction="air", frequency=f, db=40)
            for ear in ("right", "left")
            for f in (500, 1000, 2000, 4000)
        )
        return audiogram

    def audiogram_records(self):
        self.audiogram()
        return "/audiograms"

    def audiogram_detail(self):
        return f"/audiograms/{self.audiogram().pk}"

    def hhi_comparison(self):
        """The comparison page with a pair on screen and another kept in the report."""
        kept, shown = self.answered("hhie-s", 2), self.answered("hhie-s", 4)
        aided = self.answered("hhie-s", 0)
        Submission.objects.filter(pk=aided.pk).update(wearing_hearing_aid=True)
        ReportComparison.objects.create(
            user=self.user, questionnaire=kept.questionnaire, unaided=kept, aided=aided
        )
        return (
            f"/comparisons/{kept.questionnaire_id}"
            f"?unaided={shown.pk}&aided={aided.pk}&action=preview"
        )

    def visit(self, signed_in, path, width=1024, javascript=True):
        self.open(signed_in, width, javascript)
        path = path(self) if callable(path) else path
        self.page.goto(f"{self.live_server_url}{path}")
        return path

    def assert_landed_on(self, path):
        """#369: the browser shows the page asked for, not one it was sent on to (/consent)."""
        self.assertEqual(self.page.url, f"{self.live_server_url}{path}")

    def style(self, locator, prop):
        return locator.evaluate("(el, prop) => getComputedStyle(el)[prop]", prop)

    def assert_flat(self, block):
        expect(block).to_be_visible()
        self.assertIn(
            self.style(block, "backgroundColor"),
            (self.CLEAR, self.WHITE, self.SURFACE, "rgb(250, 250, 252)"),
        )
        self.assertEqual(self.style(block, "boxShadow"), "none")

    def assert_every_side(self, element, **expected):
        """All four of an element's borders have each value given, as border{Side}{name}."""
        for side in ("Top", "Right", "Bottom", "Left"):
            for name, value in expected.items():
                self.assertEqual(self.style(element, f"border{side}{name}"), value, side)

    def assert_fits_uncut(self, where, width=320):
        """Spec #297 acceptance 12: at 200% on a phone, no sideways scrolling and nothing cut."""
        self.assert_fits_a_phone_at_double_text_size(where, width)
        self.assertEqual(self.page.evaluate(self.CUT_OFF), [], where)

    def assert_list_row(self, card, line=LINE):
        """A tappable card, E (ADR 0043): a white row of a list with no shadow, a thin line under
        it, its title in the heading colour and its arrow (where it has one) in the brand blue."""
        self.assertEqual(self.style(card, "backgroundColor"), self.WHITE)
        self.assertEqual(self.style(card, "boxShadow"), "none")
        self.assertEqual(self.style(card, "borderBottomColor"), line)
        self.assertEqual(self.style(card, "borderBottomStyle"), "solid")
        title = card.locator(".link-card-title")
        if title.count() and line == self.LINE:
            self.assertEqual(self.style(title, "color"), self.HEADING)
        arrow = card.locator(".link-card-arrow")
        if arrow.count() and line == self.LINE:
            self.assertEqual(self.style(arrow, "color"), self.PRIMARY)

    def assert_unlined(self, block):
        """Flat or 1px hairline card, with no thick accent bar down its left."""
        self.assert_flat(block)
        self.assertIn(self.style(block, "borderLeftWidth"), ("0px", "1px"))
        self.assertIn(self.style(block, "borderTopWidth"), ("0px", "1px"))

    def assert_flat_part(self, block, top_line=None):
        """A 並列區塊 (ADR 0043): flat on the white page, no shadow, no border. Given a top_line
        colour (#311: an ear's result), a line in that colour on top and no other border."""
        expect(block).to_be_visible()
        self.assertIn(
            self.style(block, "backgroundColor"),
            (self.CLEAR, self.WHITE, self.SURFACE, "rgb(250, 250, 252)"),
        )
        self.assertEqual(self.style(block, "boxShadow"), "none")
        if top_line is None:
            return
        self.assertEqual(self.style(block, "borderTopColor"), top_line)
        self.assertEqual(self.style(block, "borderTopStyle"), "solid")
        self.assertNotEqual(self.style(block, "borderTopWidth"), "0px")
        for side in ("Right", "Bottom", "Left"):
            self.assertEqual(self.style(block, f"border{side}Width"), "0px")

    def assert_block_title(self, title, ratio=SECTION_TITLE_RATIO, weight="700"):
        """T1 (ADR 0043): a block's title is a section title, 22px on the 18px body text, and a
        bold subhead in it 1.2 times, both bold (`weight`; #363 made SSQ12-TW's lowest questions
        normal) in the heading colour (not link blue), with no bar beside it. Returns its size
        in px."""
        body = float(self.style(self.page.locator("body"), "fontSize").removesuffix("px"))
        size = float(self.style(title, "fontSize").removesuffix("px"))
        self.assertGreaterEqual(size / body, ratio - 0.02)
        self.assertEqual(self.style(title, "color"), self.HEADING)
        self.assertIn(
            self.style(title, "fontWeight"), ("600", "700") if weight == "700" else (weight,)
        )
        self.assertEqual(self.style(title, "borderLeftWidth"), "0px")
        return size

    def assert_lines_between(self, parts):
        """Parts of a group (ADR 0043): a thin grey line between each two, none on their left."""
        parts = parts.all()
        self.assertGreater(len(parts), 1)
        self.assertIn(self.style(parts[0], "borderTopWidth"), ("0px", "1px"))
        for part in parts[1:]:
            with self.subTest(part=part.inner_text()[:10]):
                line = self.style(part, "borderTopColor")
                self.assertEqual(line, self.LINE)
                self.assertEqual(self.style(part, "borderTopStyle"), "solid")
                self.assertNotEqual(self.style(part, "borderTopWidth"), "0px")
        for part in parts:
            self.assertIn(self.style(part, "borderLeftWidth"), ("0px", "1px"))

    def assert_readable_on_white(self, block, skip_own_backgrounds=False):
        """Spec #308 acceptance 2, on ADR 0043's white: every text and link colour in a block at
        least 4.5:1. With skip_own_backgrounds (a block holding buttons or badges), text on a
        colour of its own inside the block is left out: only what sits on the page is measured."""
        colours = set(block.evaluate(self.TEXT_COLOURS, skip_own_backgrounds))
        self.assertTrue(colours)
        for colour in colours:
            with self.subTest(colour=colour):
                self.assertGreaterEqual(StyleInBrowserTest.lowest_contrast(colour, self.WHITE), 4.5)

    def assert_titled_part(self, part):
        """A titled part of an article (ADR 0043, once a 段落框): flat on the white page, no
        shadow and no border, its title a section title (T1) with no bar; its words keep 4.5:1.
        Returns the title."""
        self.assert_flat_part(part)
        title = part.get_by_role("heading").first
        self.assertEqual(self.style(title, "backgroundColor"), self.CLEAR)
        self.assert_block_title(title)
        self.assert_readable_on_white(part, skip_own_backgrounds=True)
        return title

    # The backgrounds of everything an element sits in, up to the page.
    BACKGROUNDS_ABOVE = """(el) => {
        const found = [];
        for (let at = el.parentElement; at; at = at.parentElement) {
            found.push(getComputedStyle(at).backgroundColor);
        }
        return found;
    }"""

    def assert_on_white(self, element):
        """Shown on the neutral ground (white or parchment surface)."""
        expect(element).to_be_visible()
        backgrounds = set(element.evaluate(self.BACKGROUNDS_ABOVE))
        self.assertLessEqual(backgrounds, {self.CLEAR, self.WHITE, self.SURFACE})

    def assert_printed_unframed(self, part):
        """A titled part on paper: no background and no frame (the 段落框's grey print frame went
        with it, ADR 0043); its title bold."""
        title = part.get_by_role("heading").first
        with self.subTest(part=title.inner_text()):
            self.assertEqual(self.style(part, "backgroundColor"), self.CLEAR)
            self.assert_every_side(part, Width="0px")
            self.assertEqual(self.style(title, "backgroundColor"), self.CLEAR)
            self.assertIn(self.style(title, "fontWeight"), ("600", "700"))

    # Spec #297 acceptance 1: every white card under a warm shadow is a link.
    # The answering page of each questionnaire, each with its own intro (spec #308 acceptance 10).
    ANSWERING_PAGES = tuple(
        (f"answering {code}", True, lambda test, code=code: test.answering(code))
        for code in ("hhia-s", "thi", "ssq12-tw", "sadl", "ioi-ha")
    )
    # What React draws after the page loads; wait for it so what it draws is checked too.
    DRAWN_LATER = (
        ("#answer-app", "#answer-app fieldset"),
        ("#audiogram-app", "#audiogram-app > *"),
        ("#trend-plot", "#trend-plot .recharts-wrapper"),
        ("#audiogram-chart", "#audiogram-chart svg"),
    )
    # #453 acceptance 32: the sizes a button, and anything else to tap, keeps at least.
    SIZES = """() => {
        const shown = (el) => el.checkVisibility() && el.getBoundingClientRect().width > 1
            && !el.closest("[inert]");
        const height = (el) => el.getBoundingClientRect().height;
        const name = (el) => `${el.tagName.toLowerCase()}.${el.getAttribute("class")} `
            + el.textContent.trim().replace(/\\s+/g, " ").slice(0, 20);
        return {
            buttons: [...document.querySelectorAll(".btn:not(.btn-link)")]
                .filter(shown).filter((el) => height(el) < 55.5).map(name),
            targets: [...document.querySelectorAll(".btn-link, .link-card, .site-nav a")]
                .filter(shown).filter((el) => height(el) < 43.5).map(name),
        };
    }"""

    def drawn(self):
        for mount, drawn in self.DRAWN_LATER:
            if self.page.locator(mount).count():
                self.page.locator(drawn).first.wait_for(state="attached")
        self.page.evaluate('document.querySelectorAll("details").forEach((box) => box.open = true)')

    # #453 acceptance 32 (ADR 0043): on every page the page is white, with no beige box and no
    # bar down a block's side; the body text is 18px, every button at least 56px tall and every
    # card, text-link button and tab at least 44px. Every page has a pale blue glow at its top
    # since the owner's 2026-11-28 pick (ADR 0087); band-tile pages paint their own bands and
    # keep body white so the footer's surface-coloured arch stays visible.
    def test_pages_are_white_with_large_enough_text_buttons_and_targets(self):
        with self.saving_artifacts():
            pages = self.PAGES + self.ANSWERING_PAGES + WHITE_CARD_PAGE_CONSENT
            for name, signed_in, path in pages:
                with self.subTest(page=name):
                    self.assert_landed_on(self.visit(signed_in, path))
                    self.drawn()
                    body = self.page.locator("body")
                    self.assertEqual(self.style(body, "backgroundColor"), self.WHITE)
                    glow = self.page.locator(".page-glow > div")
                    self.assertIn("radial-gradient", self.style(glow, "backgroundImage"))
                    self.assertEqual(self.style(body, "fontSize"), "18px")
                    self.assertEqual(
                        self.page.evaluate(self.BEIGE_OR_SIDE_BARS, list(self.OLD_BEIGES)), []
                    )
                    self.assertEqual(self.page.evaluate(self.SIZES), {"buttons": [], "targets": []})

    # #299: the signed-out home's steps and audiologist line are flat; the steps without the thin
    # line on their left since ADR 0043. #471 (mockup #458 ⑪): three steps in the 空狀態首頁's
    # dashed box, the result example gone. #499: registering is the last step since.
    def test_first_visit_home_blocks_are_flat(self):
        # Spec #655 (#673): the steps are a signed-in user's without records; a visitor has doors.
        self.cookie = signed_in_without_records(self, "blocks_flat_e2e")
        with self.saving_artifacts():
            self.visit(True, "/")
            for text in ("回答問題", "馬上看到結果", "首頁一次告訴您"):
                with self.subTest(step=text):
                    self.assert_unlined(self.main().get_by_role("listitem").filter(has_text=text))
            self.assert_flat(self.main().locator("p").filter(has_text="設計與審定"))

    # #459 (ADR 0044): the 現在這一步's card is not a link; since #749 (ADR 0076) it is the blue
    # hero card; 上次結果 is the tile to tap, in its level's pale colour with a blue arrow; what
    # 您還可以 offered is a row of text links that look like links. #744 (spec #741): step 2's
    # one thing is a white entry card, dark words, its icon in a pale circle, a 44px target.
    def test_journey_home_card_tiles_and_links(self):
        with self.saving_artifacts():
            self.visit(True, lambda test: test.returning_home())
            # Keep body white so the footer's surface-coloured arch is not swallowed below the
            # last white band.
            self.assertEqual(self.style(self.page.locator("body"), "backgroundColor"), self.WHITE)
            card = self.main().locator(".journey-card .hero-card")
            self.assertEqual(self.style(card, "color"), self.HEADING)
            entry = card.locator("a.entry-card")
            expect(entry).to_have_text("查詢醫療院所")
            self.assertEqual(self.style(entry, "backgroundColor"), "rgb(255, 255, 255)")
            self.assertIn(self.style(entry, "color"), (self.HEADING, self.PRIMARY))
            self.assertGreaterEqual(entry.bounding_box()["height"], 44)
            icon = entry.locator(".action-card-icon")
            self.assertNotEqual(self.style(icon, "backgroundColor"), "rgb(255, 255, 255)")
            expect(card.locator("a.btn")).to_have_count(0)
            tile = self.main().locator("a.journey-tile")
            # Flat white hairline card on the parchment band.
            self.assertEqual(self.style(tile, "backgroundColor"), self.WHITE)
            self.assertEqual(self.style(tile, "borderTopColor"), self.LINE)
            arrow = tile.locator(".journey-tile-arrow")
            self.assertEqual(self.style(arrow, "color"), self.PRIMARY)
            links = self.main().locator(".home-links").get_by_role("link")
            self.assertEqual(links.count(), 3)
            for link in links.all():
                with self.subTest(link=link.inner_text()):
                    self.assertEqual(self.style(link, "color"), self.PRIMARY)
                    self.assertEqual(self.style(link, "textDecorationLine"), "underline")
                    self.assertGreaterEqual(link.bounding_box()["height"], 44)

    # The owner's 2026-11-28 pick (G1, ADR 0087): the glow ends under the current tab, in the
    # middle on a page with none.
    def test_the_glow_sits_under_the_current_tab(self):
        with self.saving_artifacts():
            for path, under_tab in (("/questionnaire_list", True), ("/privacy", False)):
                with self.subTest(path=path):
                    self.visit(True, path)
                    glow = self.page.locator(".page-glow > div")
                    glow.evaluate("el => Promise.all(el.getAnimations().map((a) => a.finished))")
                    box = glow.bounding_box()
                    middle = box["x"] + box["width"] / 2
                    if under_tab:
                        tab = self.page.locator('.site-nav a[aria-current="page"]').bounding_box()
                        self.assertAlmostEqual(middle, tab["x"] + tab["width"] / 2, delta=2)
                    else:
                        width = self.page.evaluate("document.documentElement.clientWidth")
                        self.assertAlmostEqual(middle, width / 2, delta=2)

    # The owner's 2026-11-28 pick (the home doors mockup's C): the two doors end the block of
    # four, a gap before the 照顧旅程's white card, which lines up with the cards above it.
    def test_journey_home_doors_stand_apart_from_the_journey_card(self):
        with self.saving_artifacts():
            self.visit(True, lambda test: test.returning_home())
            # Desktop 4-card top row: 2 journey tiles + 2 home doors stand above journey steps.
            door_boxes = [d.bounding_box() for d in self.main().locator(".home-door").all()]
            self.assertEqual(len(door_boxes), 2)
            doors_bottom = max(b["y"] + b["height"] for b in door_boxes)
            journey = self.main().locator(".journey").bounding_box()
            self.assertGreaterEqual(journey["y"] - doors_bottom, 24)

    # #309: the advice is flat and the cards below are list rows. Since #750 (canvas ProResult)
    # the advice is in 這個分數怎麼算, since 2026-11-21 open and flat on the white page, and since
    # the owner's acceptance that day only step 1, which has no link. THI's support message has
    # no line beside it.
    def test_result_advice_is_flat_and_the_cards_are_list_rows(self):
        with self.saving_artifacts():
            # HHIE-S and HHIA-S at 20 (mild to moderate), THI at full marks: the pages with advice.
            for name, signed_in, path in WHITE_CARD_PAGES_HOME_RESULT[2:]:
                with self.subTest(page=name):
                    self.visit(signed_in, path)
                    advice = self.main().locator(".score-explain")
                    self.assert_flat_part(advice)
                    self.assert_readable_on_white(advice)
                    cards = self.main().locator(".result-list a.link-card")
                    self.assertGreater(cards.count(), 0)
                    for card in cards.all():
                        with self.subTest(card=card.inner_text()[:10]):
                            self.assert_list_row(card)
            self.assert_unlined(self.main().get_by_text(THI_SUPPORT_MESSAGE, exact=True))

    # #316: the 建議您下一步 box on every result page (the home page's since #459 is the 照顧旅程,
    # test_journey_home_card_tiles_and_links); #461 checks the box itself.
    def test_next_step_box_is_blue_with_only_its_button_to_tap(self):
        with self.saving_artifacts():
            for name, signed_in, path in (
                *WHITE_CARD_PAGES_HOME_RESULT[2:],
                ("SADL result", True, lambda test: test.result("sadl", 4)),
            ):
                with self.subTest(page=name):
                    self.visit(signed_in, path)
                    self.assert_result_next_step_box()

    def assert_result_next_step_box(self):
        """#461 (the #460 mockup R1): no frame, no reason, only its buttons to tap; since #749
        (ADR 0076) the blue hero card, its white button the page's main one, no solid one."""
        box = self.main().locator(".hero-card")
        expect(box).to_contain_text("建議您下一步")
        self.assert_hero_card(box)
        self.assertEqual(self.style(box, "borderTopWidth"), "0px")
        expect(box.get_by_text("因為：", exact=False)).to_have_count(0)
        # Only its one button (#744 took 還沒 away with the old 記錄聽力圖 card).
        self.assertEqual(box.get_by_role("link").count(), 1, "only the button")
        # In the page's content: 回到頂端 is the site's own, out of sight until scrolled.
        expect(self.main().locator(".btn-primary")).to_have_count(0)

    def assert_hero_card(self, card):
        """Hero card (dark or parchment band): one solid blue pill button, white text."""
        self.assertEqual(self.style(card, "backgroundImage"), "none")
        self.assertIn(self.style(card, "color"), ("rgb(255, 255, 255)", self.HEADING))
        button = card.locator("a.btn-hero")
        expect(button).to_have_count(1)
        self.assertEqual(self.style(button, "backgroundColor"), self.PRIMARY)
        self.assertEqual(self.style(button, "color"), "rgb(255, 255, 255)")

    # #299: no sideways scrolling or cut text on a phone at 200% text, on both homes and every
    # questionnaire's result page.
    def test_home_and_result_pages_fit_a_phone_at_double_text_size(self):
        results = tuple(page for page in WHITE_CARD_PAGES_RECORDS if page[0].endswith(" result"))
        with self.saving_artifacts():
            for name, signed_in, path in WHITE_CARD_PAGES_HOME_RESULT + results:
                with self.subTest(page=name):
                    self.visit(signed_in, path, width=320)
                    self.assert_fits_uncut(name)

    # #320 (#318 acceptance 2, 6, 7): my guide's status parts are flat on the page (ADR 0043),
    # their bars (with the normal limit's and the threshold's lines) and links as before. #467
    # (the #466 mockup A): one titled part, 依您 … 的聽力圖, the old parts' titles bold subheads
    # in it at the body size; what to do about the threshold and 怎麼算的 behind 看完整說明.
    # #321: the cards (#779, in place of the route) are one titled part too.
    def test_guide_parts_and_cards_are_titled_parts_with_their_links(self):
        with self.saving_artifacts():
            self.visit(True, lambda test: test.guide_with_records())
            open_audiogram_numbers(self.page)  # #780: the parts are in its fold
            hearing = self.main().get_by_role("region", name="依您 2026/10/01 的聽力圖")
            expect(self.assert_titled_part(hearing)).to_have_text("依您 2026/10/01 的聽力圖")
            threshold = self.main().get_by_role("region", name="身障鑑定門檻")
            threshold.get_by_text("看完整說明").click()
            for name, link, scale in (
                ("問卷結果", None, None),
                ("要不要找聽力師評估", "去之前要準備什麼", "正常上限 25"),
                ("身障鑑定門檻", "找鑑定醫院", "門檻 45%"),
            ):
                with self.subTest(part=name):
                    part = self.main().get_by_role("region", name=name)
                    self.assert_flat_part(part)
                    title = part.get_by_role("heading").first
                    self.assert_block_title(title, ratio=1)
                    expect(title).to_have_text(name)
                    if link:
                        expect(part.get_by_role("link", name=link, exact=True)).to_be_visible()
                    if scale:
                        expect(part.get_by_text(scale, exact=True)).to_be_visible()
                        for line in part.locator(".meter-line").all():
                            expect(line).to_be_visible()
                            self.assertEqual(self.style(line, "backgroundColor"), self.HEADING)
            worked = threshold.get_by_text("怎麼算的", exact=True)
            self.assertEqual(self.style(worked, "color"), self.HEADING)
            expect(threshold.get_by_text("3. 身障鑑定門檻是 45.0%。")).to_be_visible()
            self.assert_cards_box()

    # #321 (#318 acceptance 4), #779: the 引導卡 are one titled part, as the 選配路線 was; each
    # card's button is white with blue words.
    def assert_cards_box(self):
        cards = self.main().get_by_role("region", name="選配與補助，一步一步看")
        expect(self.assert_titled_part(cards)).to_have_text("選配與補助，一步一步看")
        expect(cards.locator(".guide-card")).to_have_count(5)
        for button in cards.locator(".guide-card .guide-card-button").all():
            with self.subTest(button=button.inner_text()):
                self.assertIn(self.style(button, "backgroundColor"), (self.WHITE, self.PRIMARY))
        return cards

    # #321 (#318 acceptance 3, 4, 13), #779: signed out and signed in with every kind of
    # record, the cards are the same titled part; on a phone at 200% text nothing scrolls
    # sideways or is cut.
    def test_guide_cards_are_one_titled_part_signed_out_and_signed_in(self):
        with self.saving_artifacts():
            for name, signed_in, path in (
                ("signed out", False, "/guide"),
                ("below the threshold", True, lambda test: test.guide_below_and_not_applicable()),
            ):
                with self.subTest(page=name):
                    self.visit(signed_in, path)
                    self.assert_cards_box()
                    # #596 (spec #593 acceptance 33): 390px as well as 320px.
                    for width in (320, 390):
                        self.visit(signed_in, path, width=width)
                        self.assert_fits_uncut(f"{name}, {width}px", width)

    # #319 (#318 acceptance 1, 5, 6, 7): every titled part of every chapter, signed in or not, is a
    # titled part flat on the page (ADR 0043) with its links in it; outside the parts only the
    # chapter's title, its lead and a tip of its own. The question at the foot and its answered
    # form are titled parts with their buttons.
    def test_guide_chapter_parts_are_titled_parts_with_their_links(self):
        linked = set()
        with self.saving_artifacts():
            for slug in HearingAidGuideTest.CHAPTERS:
                for signed_in in (True, False):
                    with self.subTest(chapter=slug, signed_in=signed_in):
                        self.visit(signed_in, f"/guide/{slug}")
                        open_guide_folds(self.page)
                        article = self.main().get_by_role("article")
                        self.assert_titled(article.get_by_role("heading", level=1))
                        parts = article.locator(":scope > section")
                        self.assertGreater(parts.count(), 0)
                        for part in parts.all():
                            self.assert_titled_part(part)
                        outside = article.locator(":scope > :not(section)")
                        for each in outside.all():
                            with self.subTest(outside=each.inner_text()[:10]):
                                # #467 (H1): the key cards' block stays outside the parts too.
                                tag = each.evaluate("el => el.tagName")
                                self.assertIn(tag, ("H1", "P", "DIV"))
                        self.assert_flat(self.main().locator("footer"))
                        if parts.get_by_role("link").count():
                            linked.add(slug)
            # The chapters with links in their parts (the others link only in their sources);
            # #367 links the report from before-you-go's things to bring.
            self.assertEqual(
                linked,
                {"before-you-go", "form-9", "types-and-prices", "after-fitting", "form-25"},
            )
            self.visit(True, "/guide/assessment")
            question = self.main().get_by_role("region", name="看完了嗎？")
            self.assert_titled_part(question)
            for answer in ("有", "正在申請", "沒有"):
                with self.subTest(answer=answer):
                    expect(question.get_by_role("button", name=answer, exact=True)).to_be_visible()
            self.visit(True, lambda test: test.answered_chapter())
            answered = self.main().get_by_role("region", name="已記下：有身障證明")
            self.assert_titled_part(answered)
            expect(
                answered.get_by_role("link", name="修改身障鑑定與鑑定醫院的回答")
            ).to_be_visible()
            again = answered.get_by_role("link", name="回到助聽器選配與補助", exact=True)
            self.assertEqual(self.style(again, "backgroundColor"), self.PRIMARY)

    # #319: the parts stand apart; inside them the facts' labels, steps' titles and lists' leads
    # are still larger bold subheads, and the lines between labelled facts (and between a
    # county's hospitals) are the thin grey line (ADR 0043).
    GUIDE_SUBHEADS = (
        ("before-you-go", ("適不適合我",)),
        ("assessment", ("雙耳整體障礙比率", "到公所申請")),
        ("form-9", ("補助上限，依助聽器等級", "做評估，拿到九號表", "縣市補助")),
        ("types-and-prices", ("耳掛型",)),
        ("after-fitting", ("剛開始不習慣是正常的",)),
        ("form-25", ("誰要做",)),
    )

    def test_guide_chapter_parts_stand_apart_with_subheads_and_thin_lines(self):
        with self.saving_artifacts():
            for slug, subheads in self.GUIDE_SUBHEADS:
                with self.subTest(chapter=slug):
                    self.visit(False, f"/guide/{slug}?county={HearingAidGuideTest.COUNTY}")
                    open_guide_folds(self.page)
                    article = self.main().get_by_role("article")
                    parts = article.locator(":scope > section").all()
                    boxes = [part.bounding_box() for part in parts]
                    for above, below in pairwise(boxes):
                        # Alternating full-bleed bands touch edge-to-edge with padding.
                        self.assertGreaterEqual(below["y"], above["y"] + above["height"] - 1)
                    # #467: a part's text, not the key cards' label (a subhead itself).
                    text_in_parts = article.locator(":scope > section p:not([class])").first
                    body = float(self.style(text_in_parts, "fontSize")[:-2])
                    for text in subheads:
                        with self.subTest(subhead=text):
                            # #467: in the parts, not the key cards above them.
                            subhead = article.locator(":scope > section").get_by_text(
                                text, exact=True
                            )
                            self.assertGreaterEqual(
                                float(self.style(subhead, "fontSize")[:-2]), 1.2 * body - 0.01
                            )
                            self.assertEqual(self.style(subhead, "color"), self.HEADING)
                            self.assertEqual(self.style(subhead, "fontWeight"), "700")
                    lines = article.locator(".key-list > div + div, #hospital-list > li")
                    for line in lines.all():
                        with self.subTest(line=line.inner_text()[:10]):
                            side = "Bottom" if line.evaluate("el => el.tagName") == "LI" else "Top"
                            colour = self.style(line, f"border{side}Color")
                            self.assertEqual(colour, self.LINE)

    # #319 (#318 acceptance 12): on paper no colour and, since ADR 0043 took the 段落框 off, no
    # frame either: each titled part prints as it shows, its title bold.
    def test_printed_guide_chapter_parts_are_unframed(self):
        with self.saving_artifacts():
            for slug in HearingAidGuideTest.CHAPTERS:
                with self.subTest(chapter=slug):
                    self.visit(True, f"/guide/{slug}")
                    self.page.emulate_media(media="print")
                    parts = self.main().locator("article > section, #stop-question")
                    self.assertGreater(parts.count(), 1)
                    for part in parts.all():
                        self.assert_printed_unframed(part)
                    self.assert_titled(self.main().get_by_role("heading", level=1))

    # #320, #321 (#318 acceptance 12): my guide's status parts and its route print unframed too,
    # with and without an audiogram.
    def test_printed_guide_status_parts_are_unframed(self):
        with self.saving_artifacts():
            # Without an audiogram first: the second visit adds one.
            for path, names in (
                (
                    lambda test: test.guide_without_audiogram(),
                    ("問卷結果", "聽力圖", "選配與補助，一步一步看"),
                ),
                (
                    lambda test: test.guide_with_records(),
                    ("問卷結果", "要不要找聽力師評估", "身障鑑定門檻", "選配與補助，一步一步看"),
                ),
            ):
                self.visit(True, path)
                if "要不要找聽力師評估" in names:  # #780: in the shut fold
                    open_audiogram_numbers(self.page)
                self.page.emulate_media(media="print")
                for name in names:
                    self.assert_printed_unframed(self.main().get_by_role("region", name=name))
                self.assert_titled(self.main().get_by_role("heading", level=1))

    # #320 (#318 acceptance 3): before any record, and with a questionnaire but no audiogram, the
    # note and buttons on top are on the white page; 聽力圖, with its button, is a titled part.
    def test_guide_note_and_buttons_stay_on_white_and_the_audiogram_part_is_titled(self):
        with self.saving_artifacts():
            self.visit(False, "/guide")
            self.assert_on_white(self.main().get_by_text("登入後，這裡會依您的問卷"))
            self.assert_on_white(self.main().get_by_role("link", name="登入", exact=True))
            self.visit(True, "/guide")
            self.assert_on_white(self.main().get_by_text("依您在聽伴最新的紀錄"))
            for button in ("開始篩檢", "記錄聽力圖"):
                with self.subTest(button=button):
                    self.assert_on_white(
                        self.main().get_by_role("link", name=button, exact=True).first
                    )
            self.visit(True, lambda test: test.guide_without_audiogram())
            self.assert_on_white(self.main().get_by_text("依您在聽伴最新的紀錄"))
            self.assert_titled_part(self.main().get_by_role("region", name="問卷結果"))
            audiogram = self.main().get_by_role("region", name="聽力圖")
            expect(self.assert_titled_part(audiogram)).to_have_text("聽力圖")
            # #467: the 記錄聽力圖 引導卡 (#779) has the button, so this one is a link on white.
            record = audiogram.get_by_role("link", name="記錄聽力圖", exact=True)
            self.assert_on_white(record)
            button = self.main().locator(".guide-card .guide-card-button", has_text="記錄聽力圖")
            self.assertIn(self.style(button, "backgroundColor"), (self.WHITE, self.PRIMARY))

    # #319, #320, #321 (#318 acceptance 13): on a phone at 200% text a long part title wraps
    # inside its part, on my guide (with records, the route's title included) and in the six
    # chapters.
    LINES = """(el) => {
        const style = getComputedStyle(el);
        const padding = parseFloat(style.paddingTop) + parseFloat(style.paddingBottom);
        return (el.clientHeight - padding) / parseFloat(style.lineHeight);
    }"""

    def test_guide_part_titles_wrap_in_their_parts_at_double_text_size(self):
        pages = [("guide", lambda test: test.guide_with_records(), "[data-jump-box]")] + [
            (slug, f"/guide/{slug}", "article > section, #stop-question")
            for slug in HearingAidGuideTest.CHAPTERS
        ]
        with self.saving_artifacts():
            for name, path, parts in pages:
                wrapped = 0
                with self.subTest(page=name):
                    self.visit(True, path, width=320)
                    if name == "guide":  # #780: its parts are in the shut fold
                        open_audiogram_numbers(self.page)
                    self.assert_fits_uncut(name)
                    for part in self.main().locator(parts).all():
                        title = part.get_by_role("heading").first
                        with self.subTest(part=title.inner_text()):
                            box, bar = part.bounding_box(), title.bounding_box()
                            self.assertLessEqual(
                                bar["x"] + bar["width"], box["x"] + box["width"] + 0.5
                            )
                            wrapped += title.evaluate(self.LINES) > 1.5
                    self.assertGreater(wrapped, 0)

    # #313: the things to bring and the checks to expect are a list, one per line, each with its
    # icon and nothing around it: no white, no frame, no rounded pill.
    GUIDE_ICON_LISTS = (
        ("before-you-go", ("身分證", "現在用的助聽器（有的話）")),
        ("assessment", ("純音聽力檢查", "鼓室圖", "身分證影本", "印章")),
        ("form-25", ("購買憑證", "二十五號表")),
    )

    def test_guide_things_to_bring_are_plain_lists_with_icons(self):
        with self.saving_artifacts():
            for slug, texts in self.GUIDE_ICON_LISTS:
                with self.subTest(chapter=slug):
                    self.visit(False, f"/guide/{slug}")
                    open_guide_folds(self.page)
                    article = self.main().get_by_role("article")
                    for text in texts:
                        with self.subTest(item=text):
                            item = article.get_by_role("listitem").filter(
                                has_text=re.compile(rf"^\s*{re.escape(text)}\s*$")
                            )
                            expect(item.locator("svg")).to_be_visible()
                            self.assert_flat(item)
                            self.assertIn(self.style(item, "borderTopWidth"), ("0px", "1px"))
                    # One per line, close together like a list: each item starts below the one
                    # before it, nearer than two paragraphs (18px) are.
                    lists = article.locator("ul:has(> li > svg)")
                    self.assertGreater(lists.count(), 0)
                    for each in lists.all():
                        boxes = [li.bounding_box() for li in each.locator("> li").all()]
                        for above, below in pairwise(boxes):
                            gap = below["y"] - (above["y"] + above["height"])
                            if below["y"] >= above["y"] + above["height"] - 1:
                                self.assertLess(gap, 24)

    # #312: each of the family guide's topics is flat under its title (ADR 0043): its tips with a
    # thin grey line between each two, each tip's point a subhead larger than the words under
    # it. Signed in and signed out alike. The sources fold (#469); the urgent topic is
    # the 緊急就醫 box, pale red with no frame or shadow and its title in the warning red, and
    # 119's line white in it.
    URGENT_RED = "rgb(254, 236, 231)"
    WARNING_RED = "rgb(143, 42, 18)"

    def test_family_guide_topics_are_flat_and_the_urgent_one_stands_out(self):
        with self.saving_artifacts():
            for signed_in in (False, True):
                with self.subTest(signed_in=signed_in):
                    # #469: the talk tips on their own page under its title, each under a
                    # drawing; the aid tips in their fold, opened (on the hearing aids page since
                    # readability batch 2).
                    for path, name in (
                        ("/family/talk", "怎麼跟聽損的家人說話"),
                        ("/family/hearing-aids", "陪伴配戴助聽器"),
                    ):
                        with self.subTest(topic=name):
                            self.visit(signed_in, path)
                            if path == "/family/hearing-aids":
                                self.main().locator("#aid-title > summary").click()
                                tips = self.main().locator("#aid-title ul.tips")
                            else:
                                self.assert_titled(
                                    self.main().get_by_role("heading", level=1, name=name)
                                )
                                tips = self.main().locator("ul.tips")
                            self.assert_flat_part(tips)
                            self.assert_readable_on_white(tips)
                            self.assert_lines_between(tips.get_by_role("listitem"))
                            for tip in tips.get_by_role("listitem").all():
                                point = tip.locator("strong")
                                with self.subTest(tip=point.inner_text()):
                                    # 1.2 times the 18px body text (ADR 0024).
                                    self.assertEqual(self.style(tip, "fontSize"), "18px")
                                    self.assertEqual(self.style(point, "fontSize"), "21.6px")
                                    # The heading colour, not link blue.
                                    self.assertEqual(self.style(point, "color"), self.HEADING)
                    # #469: the sources fold into a row; 傳給家人 is a button, not a part.
                    self.visit(signed_in, "/family")
                    fold = self.main().locator("details.family-sources")
                    fold.locator("summary").click()
                    self.assertGreater(fold.get_by_role("link").count(), 0)
                    urgent = self.main().get_by_role("region", name="什麼時候要馬上就醫")
                    self.assertEqual(self.style(urgent, "backgroundColor"), self.URGENT_RED)
                    self.assertEqual(self.style(urgent, "borderTopWidth"), "0px")
                    self.assertEqual(self.style(urgent, "boxShadow"), "none")
                    title = urgent.get_by_role("heading", name="什麼時候要馬上就醫")
                    self.assertEqual(self.style(title, "color"), self.WARNING_RED)
                    self.assertGreaterEqual(
                        StyleInBrowserTest.lowest_contrast(self.WARNING_RED, self.URGENT_RED), 4.5
                    )
                    urgent_tips = urgent.get_by_role("listitem")
                    # Its own grey lines and spacing, as before.
                    second = urgent_tips.nth(1)
                    self.assertEqual(self.style(second, "borderTopColor"), "rgb(210, 210, 215)")
                    self.assertEqual(self.style(second, "paddingTop"), "13.5px")
                    # #316: the 119 line is white on the pale red, so it still stands out; 119
                    # stays large and bold.
                    call = urgent.get_by_text("如果同時出現", exact=False)
                    self.assertEqual(self.style(call, "backgroundColor"), self.WHITE)
                    self.assertEqual(self.style(call, "boxShadow"), "none")
                    number = call.get_by_text("119", exact=True)
                    self.assertEqual(self.style(number, "fontWeight"), "800")
                    self.assertEqual(self.style(number, "fontSize"), "31.5px")  # 1.75rem
                    for colour in set(call.evaluate(self.TEXT_COLOURS)):
                        with self.subTest(colour=colour):
                            self.assertGreaterEqual(
                                StyleInBrowserTest.lowest_contrast(colour, self.WHITE), 4.5
                            )

    # #302: the 了解 page's cards are list rows (ADR 0043).
    def test_learn_cards_are_list_rows(self):
        with self.saving_artifacts():
            self.visit(False, "/learn")
            # #487: the hearing loss simulator is the fourth; #640: 關於聽伴 the fifth. #754: the
            # list under the stacked cards.
            cards = self.main().get_by_role("list").get_by_role("link")
            self.assertEqual(cards.count(), 5)
            for card in cards.all():
                with self.subTest(card=card.inner_text()):
                    self.assert_list_row(card)

    # #303: the family's 「您可以怎麼幫忙」 is flat; the three cards in it are list rows (ADR 0043)
    # and go where they went before. (#366: 「先看重點」 has the owner's summary box since.)
    def test_family_help_is_flat_and_its_three_cards_are_list_rows(self):
        with self.saving_artifacts():
            self.visit(False, lambda test: test.shared_report())
            help_block = self.main().get_by_role("region", name="您可以怎麼幫忙")
            self.assert_flat(help_block)
            cards = help_block.get_by_role("link")
            self.assertEqual(
                [card.get_attribute("href") for card in cards.all()],
                ["/family/talk", "/family/hearing-aids#aid-title", "/family#urgent-title"],
            )
            for card in cards.all():
                with self.subTest(card=card.inner_text()):
                    self.assert_list_row(card)

    # #302: the privacy notice's highlights and contact, and the consent page's highlights, are
    # flat blocks framed by their titles.
    def test_privacy_and_consent_highlights_are_flat(self):
        with self.saving_artifacts():
            self.visit(False, "/privacy")
            for name in ("先看重點", "有問題或要刪除資料？"):
                with self.subTest(part=name):
                    part = self.main().get_by_role("region", name=name)
                    self.assert_flat(part)
                    self.assert_titled(part.get_by_role("heading", name=name))
            expect(
                self.main()
                .get_by_role("region", name="有問題或要刪除資料？")
                .get_by_role("link", name="hearwellweb@gmail.com")
            ).to_be_visible()
            self.visit(True, lambda test: test.undecided())
            highlights = self.main().get_by_role("region", name="重點", exact=True)
            self.assert_flat(highlights)
            self.assert_titled(highlights.get_by_role("heading", name="重點", exact=True))

    # #302: no sideways scrolling or cut text on a phone at 200% text, on my guide, its chapters
    # and the other learn pages.
    def test_learn_pages_fit_a_phone_at_double_text_size(self):
        with self.saving_artifacts():
            for name, signed_in, path in WHITE_CARD_PAGES_LEARN + WHITE_CARD_PAGE_CONSENT:
                with self.subTest(page=name):
                    self.visit(signed_in, path, width=320)
                    self.assert_fits_uncut(name)

    # The owner's pick for the Q&A assistant (2026-10-27, B): question cards are list rows (ADR
    # 0043), two tiles a row on a phone and one at 200% text. #469 (the #468 mockup A): the tiles
    # are framed (G); 找不到？打字問 and 沒回答到您的問題？ sit on the white page, each with a
    # full-width button; an answer is flat.
    TILE_FRAME = "rgb(138, 148, 163)"  # --color-line-strong, 3.1:1 on white

    def test_qa_assistant_tiles_cards_and_white_blocks(self):
        with self.saving_artifacts():
            self.visit(False, "/qa", width=375)
            tiles = self.main().locator(".qa-topic")
            expect(tiles).to_have_count(4)
            for tile in tiles.all():
                self.assert_list_row(tile)
                self.assertEqual(self.style(tile, "borderTopColor"), self.LINE)
                # 1.5px, drawn whole pixels on a screen of one pixel a point.
                self.assertNotEqual(self.style(tile, "borderLeftWidth"), "0px")
            first, second = (tile.bounding_box() for tile in tiles.all()[:2])
            self.assertEqual(first["y"], second["y"])
            self.assertLess(first["x"], second["x"])
            self.assert_list_row(self.main().get_by_role("link", name="我的分數代表什麼？"))
            ask = self.main().get_by_role("region", name="找不到？打字問")
            self.assert_white_with_a_full_width(ask, ask.get_by_role("button", name="找答案"))
            self.double_text()
            self.assertEqual(len({tile.bounding_box()["x"] for tile in tiles.all()}), 1)

            self.page.goto(f"{self.live_server_url}/qa/brands-and-shops")
            self.assert_flat(self.main().locator("article"))
            reminder = self.main().get_by_text("以上是一般說明，您的情況請以醫師、聽力師為準。")
            self.assertIn(self.style(reminder, "backgroundColor"), (self.SURFACE, self.BLUE_SOFT))
            self.assert_list_row(self.main().get_by_role("link", name="我的分數代表什麼？"))
            more = self.main().get_by_role("region", name="沒回答到您的問題？")
            self.assert_white_with_a_full_width(
                more, more.get_by_role("link", name="回問答小助手首頁")
            )

    def assert_white_with_a_full_width(self, block, control):
        """A flat block or surface card, its control as wide as the block's inside."""
        self.assertIn(self.style(block, "backgroundColor"), ("rgba(0, 0, 0, 0)", self.WHITE))
        self.assertEqual(self.style(block, "boxShadow"), "none")
        inside = block.evaluate(
            "el => el.clientWidth - parseFloat(getComputedStyle(el).paddingLeft)"
            " - parseFloat(getComputedStyle(el).paddingRight)"
        )
        self.assertAlmostEqual(control.bounding_box()["width"], inside, delta=0.5)

    # #311: the share page's steps 1-3 are flat blocks (ADR 0043) under a section title; their
    # buttons are still buttons. #471 (mockup #470 share A): N3 steps on a line; while shared,
    # what the family sees folds under its title; 取消分享 a red text link (D4).
    def test_share_steps_are_flat_and_keep_their_buttons(self):
        with self.saving_artifacts():
            self.visit(True, lambda test: test.share_settings())
            for number, step in enumerate(("家人會看到什麼", "產生連結", "傳給家人"), start=1):
                with self.subTest(step=step):
                    block = self.main().locator(f"#share-step-{number}")
                    self.assert_flat_part(block)
                    self.assert_block_title(block.get_by_role("heading", name=step, exact=True))
                    self.assert_readable_on_white(block, skip_own_backgrounds=True)
            cancel = self.main().get_by_role("button", name="取消分享", exact=True)
            expect(cancel).to_be_visible()
            self.assertEqual(self.style(cancel, "color"), "rgb(143, 42, 18)")
            self.assertEqual(self.style(cancel, "textDecorationLine"), "underline")
            self.assertEqual(self.style(cancel, "borderTopStyle"), "none")
            self.assertGreaterEqual(cancel.bounding_box()["height"], 44)

    # #303: the report's audiogram on screen is flat under its title (no bar since ADR 0043).
    # #471 (mockup #470 B): it opens from its row, as each questionnaire's part does since #314,
    # and the summary waits for paper.
    def test_report_parts_are_flat_and_the_summary_waits_for_paper(self):
        with self.saving_artifacts():
            self.visit(True, lambda test: test.report())
            open_report_folds(self.page)
            self.assert_flat(self.main().get_by_role("region", name=re.compile("^聽力圖（")))
            expect(self.main().get_by_role("region", name="重點摘要")).to_be_hidden()
            self.page.emulate_media(media="print")
            expect(self.main().get_by_role("region", name="重點摘要")).to_be_visible()
            audiogram_title = self.main().get_by_role("heading", name=re.compile("^聽力圖（檢查"))
            self.assert_titled(audiogram_title)

    # #303: on paper the report's parts stay unframed, as before.
    def test_printed_report_parts_stay_unframed(self):
        with self.saving_artifacts():
            self.visit(True, lambda test: test.report())
            self.page.emulate_media(media="print")
            for selector in ("#report-audiogram", "#report-hhie-s"):
                with self.subTest(part=selector):
                    part = self.page.locator(selector)
                    self.assert_flat(part)
                    self.assertEqual(self.style(part, "borderTopWidth"), "0px")
                    self.assertEqual(self.style(part, "paddingLeft"), "0px")
            title = self.page.locator("#audiogram-title")
            self.assert_titled(title)

    # #314: the report with a fold for HHIE-S (its kept comparison inside), SSQ12-TW, SADL and
    # IOI-HA (grouped by an earlier unaided HHIE-S), and an audiogram.
    def folded_report(self):
        self.ioi_ha()
        self.answered("ssq12-tw", 5)
        self.answered("sadl", 4)
        unaided = self.answered("hhie-s", 2)
        aided = self.answered("hhie-s", 0)
        Submission.objects.filter(pk=aided.pk).update(wearing_hearing_aid=True)
        ReportComparison.objects.create(
            user=self.user, questionnaire=unaided.questionnaire, unaided=unaided, aided=aided
        )
        self.audiogram()
        return "/report"

    def both_folded_reports(self):
        """The owner's folded report and the family's copy of it, signed in and not."""
        owner = self.folded_report()
        family = f"/shared/{ReportShare.objects.create(user=self.user).token}/report"
        return (("owner", True, owner), ("family", False, family))

    def report_folds(self):
        """Each questionnaire's summary row."""
        return self.main().locator(REPORT_FOLDS)

    def fold_body(self, fold):
        """What a questionnaire's summary row opens: the flat block under it."""
        return fold.locator("xpath=following-sibling::*")

    def visit_open_report(self, signed_in, path, width=1024):
        """The report with every questionnaire's fold opened."""
        self.visit(signed_in, path, width=width)
        open_report_folds(self.page)

    def tab_to(self, target):
        """Presses Tab, from wherever the focus is, until target has the focus."""
        for _ in range(60):
            self.page.keyboard.press("Tab")
            if target.evaluate("el => el === document.activeElement"):
                return
        self.fail("Tab never reached it")

    # #314 (spec #308 acceptance 1, 6-8): on both reports each questionnaire starts as a closed
    # summary row; a click, or Tab to it and Enter, opens only that one, its comparison inside,
    # and again closes it; a reload closes it. Every fold opens flat on the white page (ADR 0043)
    # with readable text. It opens without JavaScript too. #471 (mockup #470 B): each row is a
    # list row (E) saying the summary's line, the audiogram's a row too; the summary and the
    # parts' titles wait for paper.
    def test_report_folds_by_questionnaire_closed_until_opened(self):
        with self.saving_artifacts():
            for name, signed_in, path in self.both_folded_reports():
                with self.subTest(report=name):
                    self.visit(signed_in, path)
                    expect(self.main().get_by_role("region", name="重點摘要")).to_be_hidden()
                    expect(
                        self.main().get_by_role("heading", level=2, name="生活影響", exact=True)
                    ).to_be_hidden()
                    folds = self.report_folds()
                    titles = [
                        fold.locator(".report-fold-title").inner_text() for fold in folds.all()
                    ]
                    self.assertEqual(
                        [re.sub(r"（\d{4}/\d\d/\d\d）$", "", title) for title in titles],
                        ["聽力圖", "HHIE-S", "SSQ12-TW", "SADL", "IOI-HA"],
                    )
                    for fold in folds.all():
                        expect(self.fold_body(fold)).to_be_hidden()
                    summary = folds.nth(1)
                    title = summary.locator(".report-fold-title")
                    # The latest record (aided, all 0): its date, score, level and hearing aids.
                    expect(summary).to_have_text(
                        re.compile(
                            r"^\s*HHIE-S（\d{4}/\d\d/\d\d）\s*0 分，無／極輕微影響，助聽器：有戴$"
                        )
                    )
                    part = self.main().get_by_role("region", name=re.compile("^HHIE-S（"))
                    comparison = self.main().get_by_role(
                        "region", name=re.compile("^配戴狀態比較（HHIE-S")
                    )
                    expect(part).to_be_hidden()
                    expect(comparison).to_be_hidden()
                    # A list row (E): flat on the white page, a thin line under it, a chevron.
                    row = summary.locator("xpath=..")
                    self.assertEqual(self.style(summary, "backgroundColor"), self.CLEAR)
                    self.assertEqual(self.style(row, "borderBottomColor"), self.LINE)
                    self.assertEqual(self.style(summary, "boxShadow"), "none")
                    chevron = summary.evaluate("el => getComputedStyle(el, '::after').maskImage")
                    self.assertIn("M6 9l6 6 6-6", chevron)
                    self.assert_block_title(title, ratio=1)
                    summary.click()
                    expect(part).to_be_visible()
                    expect(comparison).to_be_visible()
                    for other in folds.all()[:1] + folds.all()[2:]:
                        expect(self.fold_body(other)).to_be_hidden()
                    body = self.fold_body(summary)
                    expect(
                        body.get_by_role("region", name=re.compile("^配戴狀態比較（HHIE-S"))
                    ).to_be_visible()
                    chevron = summary.evaluate("el => getComputedStyle(el, '::after').maskImage")
                    self.assertIn("M6 15l6-6 6 6", chevron)
                    summary.click()
                    expect(part).to_be_hidden()
                    summary.click()
                    self.page.reload()
                    expect(part).to_be_hidden()
                    self.tab_to(summary)
                    self.page.keyboard.press("Enter")
                    expect(part).to_be_visible()
                    self.page.keyboard.press("Enter")
                    expect(part).to_be_hidden()
                    for fold in folds.all():
                        with self.subTest(fold=fold.inner_text()[:8]):
                            fold.click()
                            self.assert_flat_part(self.fold_body(fold))
                            self.assert_readable_on_white(self.fold_body(fold))
                    self.visit(signed_in, path, javascript=False)
                    self.report_folds().nth(1).click()
                    expect(
                        self.main().get_by_role("region", name=re.compile("^HHIE-S（"))
                    ).to_be_visible()

    # #314 (spec #308 acceptance 9, 14): on a phone at 200% text both reports fit with every fold
    # open; on paper every fold is open, the one the reader opened and those left closed alike,
    # and no summary row shows.
    def test_report_folds_open_on_paper_and_fit_a_phone_open(self):
        with self.saving_artifacts():
            for name, signed_in, path in self.both_folded_reports():
                with self.subTest(report=name):
                    self.visit_open_report(signed_in, path, width=320)
                    self.assert_fits_uncut(name)
                    self.page.reload()  # every fold closed again, the text its normal size
                    folds = self.report_folds()
                    self.assertEqual(folds.count(), 5)  # #471: the audiogram's row too
                    folds.nth(1).click()
                    expect(self.fold_body(folds.nth(1))).to_be_visible()
                    self.page.emulate_media(media="print")
                    for fold in folds.all():
                        expect(fold).to_be_hidden()
                        expect(self.fold_body(fold).get_by_role("region").first).to_be_visible()
                    expect(
                        self.page.get_by_role("region", name=re.compile("^配戴狀態比較（HHIE-S"))
                    ).to_be_visible()

    # #315: both reports with their two kinds of table: HHIE-S's recent records (three of them,
    # one of each level, 2 being IOI-HA's norm basis) and IOI-HA's items compared with the norm.
    def table_reports(self):
        for score in (0, 4):
            self.answered("hhie-s", score)
        self.ioi_ha()
        family = f"/shared/{ReportShare.objects.create(user=self.user).token}/report"
        return (("owner", True, "/report"), ("family", False, family))

    def open_report_tables(self, signed_in, path, width):
        """The report with every fold open, and its tables."""
        self.visit_open_report(signed_in, path, width)
        tables = self.main().get_by_role("table")
        self.assertEqual(tables.count(), 2)
        return tables

    LINES = """el => {
        const range = document.createRange();
        range.selectNodeContents(el);
        return new Set([...range.getClientRects()].map((rect) => Math.round(rect.top))).size;
    }"""

    # #315 (spec #308 acceptance 13): on a phone at the normal text size every date in the
    # reports' tables stays on one line, and nothing is cut.
    def test_report_table_dates_stay_on_one_line(self):
        with self.saving_artifacts():
            for name, signed_in, path in self.table_reports():
                for width in (320, 390):
                    with self.subTest(report=name, width=width):
                        self.open_report_tables(signed_in, path, width)
                        dates = self.main().get_by_role(
                            "cell", name=re.compile(r"^\d{4}\/\d\d\/\d\d$")
                        )
                        self.assertEqual(dates.count(), 3)
                        for cell in dates.all():
                            self.assertEqual(cell.evaluate(self.LINES), 1, cell.inner_text())
                        self.assertEqual(self.page.evaluate(self.CUT_OFF), [])

    def records(self, table):
        """A table's records: its rows of cells, the header row left out."""
        return table.get_by_role("row").filter(has=self.page.get_by_role("cell"))

    # #315 (spec #308 acceptance 14): on a phone at 200% text, where a table does not fit, each
    # record stacks into a block of its own: one value under another, each after its column's
    # name, a line between two records; nothing scrolls sideways or is cut. With room, at the
    # normal size, it stays a table of side-by-side columns.
    def test_report_table_records_stack_when_the_table_does_not_fit(self):
        with self.saving_artifacts():
            for name, signed_in, path in self.table_reports():
                for width in (320, 390):
                    with self.subTest(report=name, width=width):
                        tables = self.open_report_tables(signed_in, path, width)
                        self.assert_fits_uncut(f"{name}, {width}", width)
                        for table in tables.all():
                            columns = table.get_by_role("columnheader").all_inner_texts()
                            for header in table.get_by_role("columnheader").all():
                                self.assertLessEqual(header.bounding_box()["width"], 1)
                            records = self.records(table)
                            self.assert_lines_between(records)
                            for record in records.all():
                                cells = record.get_by_role("cell")
                                labels = [
                                    cell.evaluate("el => getComputedStyle(el, '::before').content")
                                    for cell in cells.all()
                                ]
                                self.assertEqual([label.split('"')[1] for label in labels], columns)
                                boxes = [cell.bounding_box() for cell in cells.all()]
                                for above, below in pairwise(boxes):
                                    self.assertGreaterEqual(
                                        below["y"], above["y"] + above["height"] - 0.5
                                    )
            # On a phone at 200% text the stacked records are still tables to a screen reader, as
            # the browser's own accessibility tree says: column names, and cells that hold only
            # their values (the names shown in front of them are not read twice).
            self.visit_open_report(True, "/report", width=320)
            self.assert_fits_uncut("owner, accessibility tree")
            session = self.context.new_cdp_session(self.page)
            nodes = session.send("Accessibility.getFullAXTree")["nodes"]
            named = [
                (node["role"]["value"], node.get("name", {}).get("value", ""))
                for node in nodes
                if not node.get("ignored")
            ]
            self.assertEqual([role for role, _ in named].count("table"), 2)
            self.assertEqual(
                [name for role, name in named if role == "columnheader"],
                ["日期", "總分", "分級", "助聽器", "項目", "回答", "與常模比較"],
            )
            cells = [name for role, name in named if role == "cell"]
            self.assertEqual(len(cells), 3 * 4 + 7 * 3)
            self.assertIn("2026", cells[0])
            for cell in cells:
                self.assertNotRegex(cell, "^(日期|總分|分級|助聽器|項目|回答|與常模比較)")
            self.assertEqual([role for role, _ in named].count("row"), 2 + 3 + 7)
            # With room, at the normal size: side-by-side columns under a header row whose names
            # do not break either.
            self.visit_open_report(True, "/report", width=390)
            for table in self.main().get_by_role("table").all():
                for header in table.get_by_role("columnheader").all():
                    self.assertGreater(header.bounding_box()["width"], 1)
                    self.assertEqual(header.evaluate(self.LINES), 1, header.inner_text())
                for record in self.records(table).all():
                    tops = {
                        round(cell.bounding_box()["y"]) for cell in record.get_by_role("cell").all()
                    }
                    self.assertEqual(len(tops), 1, record.inner_text())

    # #303 (#298's pick): the account details are flat rows with a thin line between them;
    # every link row is a list row (ADR 0043) and goes where it went before; deleting the
    # account's lines are red.
    def test_account_details_are_flat_rows_and_link_rows_are_list_rows(self):
        with self.saving_artifacts():
            self.visit(True, "/account")
            # #757: the name is in the pale blue account card above the rows.
            details = self.main().get_by_role("region", name="我的帳號").locator(".settings-group")
            self.assert_flat(details)
            rows = details.locator(":scope > div")
            self.assertEqual(rows.count(), 2)
            self.assertEqual(self.style(rows.nth(0), "borderBottomWidth"), "1px")
            self.assertEqual(self.style(rows.nth(0), "borderBottomColor"), self.LINE)
            self.assertEqual(self.style(rows.last, "borderBottomWidth"), "0px")
            # #361: with blank rows, 要修改請寫信到 is said once under them, the address a plain
            # link.
            account = self.main().get_by_role("region", name="我的帳號")
            address = account.get_by_role("link", name="hearwellweb@gmail.com")
            self.assertEqual(address.count(), 1)
            self.assert_flat(address)
            # #660: this account has no email, so the email row and the reminder offer 補上, two
            # outline buttons to the same page rather than list rows.
            add_email = self.main().locator('a[href="/account/email"]')
            self.assertEqual(add_email.count(), 2)
            links = (
                self.main()
                .get_by_role("link")
                .filter(has_not_text="hearwellweb@gmail.com")
                .filter(has_not_text="補上")
            )
            self.assertEqual(
                [link.get_attribute("href") for link in links.all()],
                [
                    "/share",
                    "/family",
                    "/add_to_home",
                    "/my_data/download",
                    "/privacy",
                    "/account/delete",
                ],
            )
            for link in links.all():
                href = link.get_attribute("href")
                with self.subTest(link=href):
                    red = href == "/account/delete"
                    self.assert_list_row(link, line="rgb(143, 42, 18)" if red else self.LINE)

    # #303: no sideways scrolling or cut text on a phone at 200% text on the report, sharing and
    # account pages.
    def test_sharing_and_account_pages_fit_a_phone_at_double_text_size(self):
        with self.saving_artifacts():
            for name, signed_in, path in WHITE_CARD_PAGES_SHARING:
                with self.subTest(page=name):
                    self.visit(signed_in, path, width=320)
                    self.assert_fits_uncut(name)

    # #300: the answering page's questions are flat; its choices stay white with the fields'
    # darker edge (#463), and nothing on it is beige or has a bar down its side (ADR 0043).
    GREY_EDGE = "rgb(210, 210, 215)"
    INPUT_EDGE = "rgb(108, 117, 125)"

    def assert_white_choices(self, question):
        choices = question.locator("label")
        self.assertGreater(choices.count(), 1)
        for choice in choices.all():
            with self.subTest(choice=choice.inner_text()):
                self.assertEqual(self.style(choice, "backgroundColor"), self.WHITE)
                self.assertEqual(self.style(choice, "borderTopColor"), self.INPUT_EDGE)
                self.assertEqual(self.style(choice, "boxShadow"), "none")

    def assert_questions_apart(self, questions):
        """More space between two questions than between two choices inside one."""
        choices = questions.first.locator("label")
        inside = choices.nth(1).bounding_box()["y"] - (
            choices.nth(0).bounding_box()["y"] + choices.nth(0).bounding_box()["height"]
        )
        boxes = [question.bounding_box() for question in questions.all()]
        for above, below in pairwise(boxes):
            self.assertGreater(below["y"] - (above["y"] + above["height"]), inside)

    def test_answering_questions_are_flat_and_choices_stay_white(self):
        with self.saving_artifacts():
            # React: one question per page, here the wearing question first.
            self.visit(True, lambda test: test.answering("hhie-s"))
            question = self.main().locator(".answer-app").get_by_role("group")
            self.assert_flat(question)
            self.assert_white_choices(question)
            self.assertEqual(self.page.evaluate(self.BEIGE_OR_SIDE_BARS, list(self.OLD_BEIGES)), [])
            # The Django form, as when React does not load: every question on one page, apart by
            # number, title and space.
            self.visit(True, lambda test: test.answering("hhie-s"), javascript=False)
            questions = self.main().locator("#answer-form").get_by_role("group")
            self.assertEqual(questions.count(), 1 + QUESTION_COUNT)
            for question in questions.all():
                with self.subTest(question=question.inner_text()[:12]):
                    self.assert_flat(question)
                    self.assert_white_choices(question)
            self.assert_questions_apart(questions)
            self.assertEqual(self.page.evaluate(self.BEIGE_OR_SIDE_BARS, list(self.OLD_BEIGES)), [])

    def test_answering_fits_a_phone_at_double_text_size_with_questions_apart(self):
        with self.saving_artifacts():
            self.visit(True, lambda test: test.answering("hhie-s"), width=320)
            expect(self.main().locator(".answer-app").get_by_role("group")).to_be_visible()
            self.assert_fits_uncut("answering")
            self.visit(True, lambda test: test.answering("hhie-s"), width=320, javascript=False)
            self.assert_fits_uncut("answering without JavaScript")
            self.assert_questions_apart(self.main().locator("#answer-form").get_by_role("group"))

    # #313: in the four intros the answers are bold words in the sentence, with no white boxes
    # beside it; at 200% on a phone nothing runs off or is cut.
    INTRO_ANSWERS = (
        ("hhie-s", ("常常", "有時", "從未")),
        ("hhia-s", ("會", "有時", "不會")),
        ("ssq12-tw", ("0–10", "不適用")),
        ("thi", ("經常", "偶爾", "不會")),
    )

    def test_answering_intros_bold_the_answers_in_the_sentence(self):
        with self.saving_artifacts():
            for code, words in self.INTRO_ANSWERS:
                with self.subTest(questionnaire=code):
                    self.visit(True, lambda test, code=code: test.answering(code), width=320)
                    # #463: folded under 這份問卷在問什麼？ on every page.
                    app = self.main().locator(".answer-app")
                    app.get_by_role("button", name="這份問卷在問什麼？").click()
                    how = app.locator("section").filter(
                        has=self.page.get_by_role("heading", name="怎麼回答")
                    )
                    for word in words:
                        with self.subTest(word=word):
                            bold = how.get_by_text(word, exact=True)
                            expect(bold).to_have_count(1)
                            self.assertEqual(self.style(bold, "fontWeight"), "700")
                            # Inside the sentence: its paragraph says more than the word.
                            sentence = bold.locator("xpath=ancestor::p[1]")
                            self.assertGreater(len(sentence.inner_text()), len(word) + 5)
                    whites = how.evaluate(
                        """(el) => [...el.querySelectorAll("*")]
                            .filter((node) => getComputedStyle(node).backgroundColor
                                === "rgb(255, 255, 255)")
                            .map((node) => node.outerHTML.slice(0, 80))"""
                    )
                    self.assertEqual(whites, [])
                    self.assert_fits_uncut(code)

    # #300 kept a white form card over the blue banner; #471 (mockup #470 D1 B) took both away:
    # the form is flat on the white page under a plain title.
    def test_login_and_register_forms_are_flat_on_the_page(self):
        with self.saving_artifacts():
            for path, button in (("/login", "登入"), ("/register", "註冊")):
                with self.subTest(page=path):
                    self.visit(False, path)
                    expect(self.main().locator(".auth-hero")).to_have_count(0)
                    form = self.main().locator(".auth-form")
                    expect(form.get_by_role("button", name=button, exact=True)).to_be_visible()
                    self.assertEqual(self.style(form, "backgroundColor"), self.WHITE)
                    self.assertEqual(self.style(form, "boxShadow"), "none")
                    title = self.main().get_by_role("heading", level=1, name=button)
                    self.assertEqual(self.style(title, "color"), self.HEADING)

    # #300: the suggested questionnaire with its 開始作答 button, since #463 in a colour block
    # with a single thing to tap, since #749 the blue hero card (ADR 0076); whole cards are list
    # rows (ADR 0043).
    def test_suggested_questionnaire_is_flat_and_questionnaire_cards_are_list_rows(self):
        with self.saving_artifacts():
            self.visit(True, "/questionnaire_list?concern=hearing_aid&age_group=older")
            suggested = (
                self.main()
                .get_by_role("region")
                .filter(has=self.page.get_by_role("link", name="開始作答", exact=True))
            )
            expect(suggested).to_be_visible()
            self.assert_hero_card(suggested)
            expect(suggested.get_by_role("link")).to_have_text(["開始作答"])
            for path in (
                "/questionnaire_list?concern=hearing_aid&age_group=older",
                "/questionnaire_list?choose=self",
            ):
                with self.subTest(page=path):
                    self.visit(True, path)
                    cards = self.main().locator("a.link-card").filter(visible=True)
                    self.assertGreater(cards.count(), 0)
                    for card in cards.all():
                        with self.subTest(card=card.inner_text()[:12]):
                            self.assert_list_row(card)

    # #301: a chart's drawing area is a sheet of paper: white, a thin frame, a small radius.
    def assert_paper(self, canvas):
        expect(canvas).to_be_visible()
        self.assertEqual(self.style(canvas, "backgroundColor"), self.WHITE)
        self.assertIn(self.style(canvas, "borderTopStyle"), ("none", "solid"))
        self.assertIn(self.style(canvas, "borderTopWidth"), ("0px", "1px"))
        self.assertEqual(self.style(canvas, "boxShadow"), "none")
        radius = float(self.style(canvas, "borderTopLeftRadius").removesuffix("px"))
        self.assertLessEqual(radius, 18.0)

    # Spec #297 acceptance 6 (#301): the trend chart, the IOI-HA chart and the audiogram.
    def test_chart_drawing_areas_are_white_paper_with_a_small_radius(self):
        with self.saving_artifacts():
            self.visit(True, lambda test: test.trend_records())
            # The chart grows from 0 to its full width; measure once it is drawn.
            self.page.locator("#trend-plot .recharts-wrapper").wait_for()
            self.assert_paper(self.page.locator("#trend-plot").locator(".."))
            self.visit(True, lambda test: test.ioi_ha_records())
            # #364: the frame inside the section, its title and notes above it.
            region = self.page.get_by_role("region", name="IOI-HA 各題與常模")
            self.assert_paper(region.locator(".ioi-chart"))
            self.visit(True, lambda test: test.audiogram_detail())
            self.page.locator("#audiogram-chart svg").first.wait_for()
            self.assert_paper(self.page.locator("#audiogram-chart"))

    # IOI-HA's norm on its scale and legend: grey cells with a darker grey edge.
    NORM_GREY = "rgb(210, 210, 215)"
    NORM_EDGE = "rgb(108, 117, 125)"

    def assert_flat_items(self, items, title, count, ratio, weight="700"):
        """#310: each item its own flat block (ADR 0043), its title (found by `title` inside it)
        `ratio` times the text, in `weight`."""
        self.assertEqual(items.count(), count)
        for item in items.all():
            with self.subTest(item=item.inner_text()[:10]):
                self.assert_flat_part(item)
                self.assert_readable_on_white(item)
                self.assert_block_title(title(item), ratio, weight)

    # #310: IOI-HA's items, SADL's four facets and SSQ12-TW's lowest answers are each a flat
    # block with a larger title; IOI-HA's summary section and 可以帶去跟聽力師討論 (#363: once
    # 接下來, its conclusion now in the summary box) stay flat.
    def test_result_items_are_flat_blocks_with_larger_titles(self):
        with self.saving_artifacts():
            self.visit(True, lambda test: test.ioi_ha_result())
            # #461: the items are behind 看完整說明.
            self.main().locator(".result-details > summary").click()
            self.assert_flat(self.main().get_by_text(re.compile("^比較對象：")))
            self.assert_flat(
                self.page.get_by_role("region", name="可以帶去跟聽力師討論", exact=True)
            )
            # Each item's name is its block's title, a section title (T1).
            self.assert_flat_items(
                self.main().locator("ol > li"),
                lambda item: item.get_by_role("heading"),
                7,
                self.SECTION_TITLE_RATIO,
            )
            self.visit(True, lambda test: test.result("sadl", 4))
            self.main().locator(".result-details > summary").click()
            facets = (
                self.main()
                .get_by_role("list")
                .filter(has=self.page.get_by_role("heading", level=3))
                .get_by_role("listitem")
            )
            # Each facet's name is its block's title, a section title (T1).
            self.assert_flat_items(
                facets, lambda item: item.get_by_role("heading"), 4, self.SECTION_TITLE_RATIO
            )
            self.visit(True, lambda test: test.result("ssq12-tw", 5))
            self.main().locator(".result-details > summary").click()
            lowest = self.page.get_by_role("region", name=re.compile("分數最低的")).get_by_role(
                "listitem"
            )
            # The question beside its score tag is a subhead (1.2 times).
            # #363 (spec #354): in normal weight, so the score tag stands out most.
            self.assert_flat_items(
                lowest, lambda item: item.get_by_text(re.compile("[？?]$")), 3, 1.2, "400"
            )

    # A tappable card's title is the body size in bold (E, ADR 0043); the answering page's
    # question keeps the size it had before ADR 0024, measured on main (36ae501) at this 390px
    # phone width: calc(1.275rem + 0.3vw).
    def test_card_titles_and_questions_keep_their_size(self):
        with self.saving_artifacts():
            # The home page has no tappable cards since #459 (the 照顧旅程).
            for name, path in (("HHIE-S result", lambda test: test.result("hhie-s", 2)),):
                with self.subTest(page=name):
                    self.visit(True, path, width=390)
                    titles = self.main().locator("a.link-card .link-card-title")
                    self.assertGreater(titles.count(), 0)
                    for title in titles.all():
                        with self.subTest(card=title.inner_text()):
                            self.assertEqual(self.style(title, "fontSize"), "18px")
                            self.assertEqual(self.style(title, "fontWeight"), "700")
            self.visit(True, lambda test: test.answering("hhie-s"), width=390)
            question = self.main().get_by_role("group").locator("legend")
            expect(question).to_be_visible()
            self.assertEqual(self.style(question, "fontSize"), "24.12px")

    # #310: the IOI-HA scale's empty cells are clear with a thin strong grey frame that shows on
    # white (ADR 0043); the norm's grey cells, the blue dot and the legend stay.
    def test_ioi_ha_scale_cells_are_clear_with_a_thin_line(self):
        with self.saving_artifacts():
            self.visit(True, lambda test: test.ioi_ha_result())
            item = self.main().locator("ol > li").first
            cells = item.locator(".ioi-scale > *")
            self.assertEqual(cells.count(), 5)
            # Every item is below the norm at 1: the norm is grey cells further right.
            band = item.locator(".ioi-scale > .ioi-cell-band")
            self.assertGreater(band.count(), 0)
            for cell in cells.all():
                is_band = cell.evaluate("(el) => el.classList.contains('ioi-cell-band')")
                with self.subTest(band=is_band):
                    self.assertEqual(self.style(cell, "borderTopStyle"), "solid")
                    self.assertEqual(self.style(cell, "borderTopWidth"), "1px")
                    if is_band:
                        self.assertEqual(self.style(cell, "backgroundColor"), self.NORM_GREY)
                        self.assertEqual(self.style(cell, "borderTopColor"), self.NORM_EDGE)
                    else:
                        self.assertEqual(self.style(cell, "backgroundColor"), "rgba(0, 0, 0, 0)")
                        self.assertEqual(self.style(cell, "borderTopColor"), self.LINE_STRONG)
            dot = item.locator(".ioi-scale .ioi-dot-latest")
            self.assertEqual(dot.count(), 1)
            self.assertEqual(self.style(dot, "backgroundColor"), self.PRIMARY)
            legend = self.main().locator(".ioi-legend-band")
            self.assertEqual(self.style(legend, "backgroundColor"), self.NORM_GREY)
            self.assertEqual(self.style(legend, "borderTopColor"), self.NORM_EDGE)

    # #301: 我的紀錄's record cards are list rows (ADR 0043); the summaries above them are not.
    def test_my_records_keep_record_rows_and_flat_summaries(self):
        with self.saving_artifacts():
            self.visit(True, lambda test: test.trend_records())
            records = self.main().locator('a.link-card[href^="/submission/"]')
            self.assertEqual(records.count(), 2)
            for record in records.all():
                with self.subTest(record=record.inner_text()[:10]):
                    self.assert_list_row(record)
            # #465 (the #464 mockup 1A): 和上一次比 and 最近一次 are one block above the chart, in
            # the latest level's pale colour (L1), no shadow.
            block = self.main().locator(".records-score")
            expect(block).to_have_count(1)
            self.assertNotEqual(self.style(block, "backgroundColor"), self.WHITE)
            self.assertEqual(self.style(block, "boxShadow"), "none")
            chart = self.page.get_by_role("region", name="分數趨勢")
            self.assertLess(block.bounding_box()["y"], chart.bounding_box()["y"])

    # #465 (the #464 mockup 1A): the score block reads as lines of text, the score largest, and
    # fits the smallest phone at 200% text.
    def test_the_score_block_reads_its_lines_and_fits_a_phone(self):
        with self.saving_artifacts():
            self.visit(True, lambda test: test.trend_records(), width=320)
            block = self.main().locator(".records-score")
            # trend_records makes both on the same day, so each date has its time.
            expect(block).to_match_aria_snapshot(
                "- paragraph: /最近一次（\\d{4}/\\d\\d/\\d\\d \\d\\d:\\d\\d，沒戴助聽器）/\n"
                "- paragraph: 40 分\n"
                "- paragraph: 顯著影響\n"
                "- paragraph: 比上次多 20 分\n"
                "- paragraph: /上一次（\\d{4}/\\d\\d/\\d\\d \\d\\d:\\d\\d）：20 分（分數越低越好）/"
            )
            number = float(self.style(block.locator(".result-number"), "fontSize")[:-2])
            first = float(self.style(block.locator("p").first, "fontSize")[:-2])
            self.assertGreater(number, first * 2)
            self.assert_fits_uncut("我的紀錄的分數色塊")

    def assert_outline_button_readable(self, button):
        """#311: an outline button is filled white (S1, ADR 0043), so its words keep 4.5:1."""
        self.assertEqual(self.style(button, "backgroundColor"), self.WHITE)
        self.assertGreaterEqual(
            StyleInBrowserTest.lowest_contrast(self.style(button, "color"), self.WHITE), 4.5
        )

    # #311, #465 (the #464 mockup 3A): each ear is a block in its degree's pale colour (L1) above
    # the chart, its words readable on it; the comparison page's pair on screen is a flat block
    # under its title, the pair in the report folded below it; the new audiogram's how-to on an
    # ear step stays flat (#301).
    def test_ear_results_and_comparison_pairs_are_flat(self):
        with self.saving_artifacts():
            self.visit(True, lambda test: test.audiogram_detail())
            self.assert_flat(self.page.get_by_role("region", name="兩耳程度"))
            for ear in ("右耳", "左耳"):
                with self.subTest(ear=ear):
                    block = self.main().locator(".audiogram-ear-block").filter(has_text=ear)
                    # 40 dB HL both ears: white card with mild_to_moderate amber top accent.
                    self.assertEqual(self.style(block, "backgroundColor"), self.WHITE)
                    self.assertEqual(self.style(block, "borderTopColor"), "rgb(112, 72, 0)")
                    self.assertEqual(self.style(block, "boxShadow"), "none")
            self.visit(True, lambda test: test.hhi_comparison())
            block = self.page.get_by_role("region", name="分數變化")
            self.assert_flat_part(block)
            self.assert_block_title(block.get_by_role("heading", name="分數變化", exact=True))
            self.assert_readable_on_white(block, skip_own_backgrounds=True)
            save = block.get_by_role("button", name="改放這一組到報告", exact=True)
            self.assertEqual(self.style(save, "backgroundColor"), self.PRIMARY)
            self.main().locator("summary", has_text="聽力報告裡的組合").click()
            self.assert_outline_button_readable(
                self.page.get_by_role("button", name="從報告移除", exact=True)
            )
            self.assertEqual(self.page.evaluate(self.BEIGE_OR_SIDE_BARS, list(self.OLD_BEIGES)), [])
            self.open(signed_in=True)
            audiogram_step(self.page, self.live_server_url, 2)
            expect(self.main().get_by_text("報告上的 O 是右耳")).to_be_visible()
            self.assertEqual(self.page.evaluate(self.BEIGE_OR_SIDE_BARS, list(self.OLD_BEIGES)), [])

    # #301: no sideways scrolling on a phone at 200% text on 我的紀錄's two tabs and an audiogram.
    def test_records_and_audiogram_fit_a_phone_at_double_text_size(self):
        pages = (
            ("my records, questionnaires", lambda test: test.trend_records()),
            ("my records, audiograms", lambda test: test.audiogram_records()),
            ("audiogram", lambda test: test.audiogram_detail()),
        )
        with self.saving_artifacts():
            for name, path in pages:
                with self.subTest(page=name):
                    self.visit(True, path, width=320)
                    self.assert_fits_a_phone_at_double_text_size(name)


class BackToTopTest(SavesFailureArtifacts, OnAPhone, StaticLiveServerTestCase):
    """Spec #338 (ticket #340): the back-to-top button, signed out, on a guide chapter (a long
    page) and the login page (a short one)."""

    LONG = "/guide/form-9"
    SHORT = "/login"
    # Whether the focus is on the first element after the page's title that Tab can reach.
    ON_NEXT_AFTER_TITLE = """() => {
        const title = document.querySelector("main h1");
        const reachable = [...document.querySelectorAll(
            "a[href], button, input, select, textarea, summary, [tabindex]"
        )].filter((el) => el.tabIndex >= 0 && el.checkVisibility({visibilityProperty: true})
            && title.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING);
        return document.activeElement === reachable[0];
    }"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def open(self, path, width=390, height=700, javascript=True, motion="no-preference"):
        self.context = self.browser.new_context(
            viewport={"width": width, "height": height},
            java_script_enabled=javascript,
            reduced_motion=motion,
        )
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.page = self.context.new_page()
        self.addCleanup(self.context.close)
        self.page.goto(f"{self.live_server_url}{path}")
        self.page.wait_for_load_state("load")

    def scroll_to(self, y):
        self.page.evaluate("y => window.scrollTo({top: y, behavior: 'instant'})", y)

    def screens(self, count):
        """count viewport heights, in pixels."""
        return self.page.evaluate("count => count * window.innerHeight", count)

    def button(self):
        """What a screen reader finds: nothing while the button is folded away."""
        return self.page.get_by_role("button", name="回到頂端", exact=True)

    def tab_from_end_of_content(self):
        """Focuses the content's last link, button or fold where the page is, then presses Tab."""
        last = self.page.evaluate("""() => {
            const shown = [...document.querySelectorAll("main :is(a[href], button, summary)")]
                .filter((el) => el.checkVisibility());
            shown.at(-1).focus({preventScroll: true});
            return document.activeElement === shown.at(-1);
        }""")
        self.assertTrue(last)
        self.page.keyboard.press("Tab")

    # #338 acceptance 1
    def test_shows_past_two_screens_above_the_tabs_and_folds_away(self):
        self.open(self.LONG)
        footer_link = self.page.get_by_role("contentinfo").get_by_role("link").first
        with self.saving_artifacts():
            expect(self.button()).to_have_count(0)
            self.scroll_to(self.screens(2) + 10)
            button = self.button()
            expect(button).to_be_visible()
            expect(button).to_have_text("↑ 回到頂端")
            box = button.bounding_box()
            tab_bar = self.page.get_by_role("navigation", name="主要導覽").bounding_box()
            self.assertGreaterEqual(box["height"], 44)
            self.assertGreater(box["x"], 390 / 2)
            self.assertLessEqual(box["x"] + box["width"], 390)
            self.assertLessEqual(box["y"] + box["height"], tab_bar["y"])
            colour, background = button.evaluate(
                "b => [getComputedStyle(b).color, getComputedStyle(b).backgroundColor]"
            )
            self.assertEqual(colour, "rgb(255, 255, 255)")
            self.assertEqual(background, "rgb(0, 102, 204)")
            # Tab goes from the end of the content to the button, then on to the footer.
            self.tab_from_end_of_content()
            expect(button).to_be_focused()
            self.page.keyboard.press("Tab")
            expect(footer_link).to_be_focused()

            # The focus scrolls the footer link into view, smoothly; let that end first.
            wait_until(
                self.page,
                "() => { const still = scrollY === window.lastY; window.lastY = scrollY; "
                "return still; }",
                polling=200,
            )
            self.scroll_to(self.screens(2))
            expect(self.button()).to_have_count(0)
            self.tab_from_end_of_content()
            expect(footer_link).to_be_focused()

    # #338 acceptance 2 and 3
    def test_goes_to_the_title_smoothly_or_straight_with_reduced_motion(self):
        for motion, smooth in (("no-preference", True), ("reduce", False)):
            with self.subTest(motion=motion):
                self.open(self.LONG, motion=motion)
                # Smooth scrolling starts once the page and fonts are in (layout.html).
                expect(self.page.locator("html")).to_have_class(re.compile(r"\bsmooth-scroll\b"))
                # Fades in, or with reduced motion is simply there: read as it shows, before a
                # fade could end.
                fading = self.page.evaluate(
                    """async (y) => {
                        const scrolled = new Promise((done) => {
                            addEventListener("scroll", done, {once: true});
                        });
                        window.scrollTo({top: y, behavior: "instant"});
                        await scrolled;
                        const button = [...document.querySelectorAll("button")]
                            .find((b) => b.textContent.includes("回到頂端"));
                        return button.getAnimations()
                            .some((a) => a.transitionProperty === "opacity");
                    }""",
                    self.screens(3),
                )
                self.assertEqual(fading, smooth)
                button = self.button()
                expect(button).to_be_visible()
                # Right after the click a smooth scroll has only just begun.
                at_top = button.evaluate("b => { b.click(); return window.scrollY === 0; }")
                self.assertEqual(at_top, not smooth)
                wait_until(self.page, "window.scrollY === 0")
                title = self.main().get_by_role("heading", level=1)
                expect(title).to_be_focused()
                expect(title).to_be_in_viewport()
                self.page.keyboard.press("Tab")
                self.assertTrue(self.page.evaluate(self.ON_NEXT_AFTER_TITLE))

    # #338 acceptance 4
    def test_short_page_has_no_button_at_its_foot(self):
        self.open(self.SHORT, height=844)
        with self.saving_artifacts():
            bottom = self.page.evaluate("document.documentElement.scrollHeight - innerHeight")
            self.assertLessEqual(bottom, self.screens(2))
            self.scroll_to(bottom)
            expect(self.button()).to_have_count(0)

    # #338 acceptance 5: at the foot of a long page the footer's last line stays above the
    # button; at 200% text, 320px wide, nothing scrolls sideways.
    def test_last_line_clears_the_button_and_double_text_fits(self):
        for width, double in ((390, False), (320, True)):
            with self.subTest(width=width, double_text=double):
                self.open(self.LONG, width=width, height=640)
                if double:
                    self.assert_fits_a_phone_at_double_text_size(self.LONG, width)
                # The footer's room for the button follows the tab bar's height, which the page
                # takes in a frame after the text grows: wait for it, or the page grows after the
                # scroll and its foot is no longer in view.
                wait_until(
                    self.page,
                    """() => document.documentElement.style.getPropertyValue("--tab-bar-height")
                        === `${document.querySelector(".site-nav").offsetHeight}px`""",
                    timeout=5000,
                )
                self.scroll_to(self.page.evaluate("document.documentElement.scrollHeight"))
                button = self.button()
                expect(button).to_be_visible()
                last = self.page.get_by_role("contentinfo").locator("p").last.bounding_box()
                self.assertLessEqual(last["y"] + last["height"], button.bounding_box()["y"])
                self.assertLessEqual(
                    self.page.evaluate("document.documentElement.scrollWidth"), width
                )

    # #338 acceptance 6
    def test_no_button_on_paper_or_without_javascript(self):
        with self.subTest(media="print"):
            self.open(self.LONG)
            self.scroll_to(self.screens(3))
            expect(self.button()).to_be_visible()
            self.page.emulate_media(media="print")
            expect(self.button()).to_be_hidden()
        with self.subTest(javascript=False):
            self.open(self.LONG, javascript=False)
            self.scroll_to(self.screens(3))
            self.assertGreater(self.page.evaluate("window.scrollY"), self.screens(2))
            expect(self.page.get_by_text("回到頂端")).to_have_count(0)


class ScrollHintTest(SavesFailureArtifacts, OnAPhone, StaticLiveServerTestCase):
    """Spec #338 (ticket #344): the compare page's number tables scroll sideways in their box,
    with a shadow on the side not yet seen and, when they do not fit, 表格可以左右滑動 above."""

    HINT = "表格可以左右滑動"
    # Under a shadow even the gaps between words are grey; without one some pixel is white.
    SHADED, CLEAR = 235, 250
    # The lightness of a screenshot's lightest pixel, read in a canvas as e2e/compare_shots.py
    # reads its screenshots: on a page of its own, as the page under test may have no JavaScript.
    LIGHTEST = """async (src) => {
        const image = await new Promise((resolve, reject) => {
            const loaded = new Image();
            loaded.onload = () => resolve(loaded);
            loaded.onerror = reject;
            loaded.src = src;
        });
        const canvas = new OffscreenCanvas(image.width, image.height);
        const context = canvas.getContext("2d");
        context.drawImage(image, 0, 0);
        const pixels = context.getImageData(0, 0, image.width, image.height).data;
        let lightest = 0;
        for (let i = 0; i < pixels.length; i += 4) {
            const [r, g, b] = pixels.subarray(i, i + 3);
            lightest = Math.max(lightest, Math.floor((r + g + b) / 3));
        }
        return lightest;
    }"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()
        cls.pixels = cls.browser.new_page()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def setUp(self):
        user = consented_user(username="scroll_hint_e2e")
        for tested_on, db in ((date(2026, 5, 1), 40), (date(2026, 9, 28), 55)):
            audiogram = Audiogram.objects.create(user=user, tested_on=tested_on)
            AudiogramPoint.objects.bulk_create(
                AudiogramPoint(audiogram=audiogram, ear=ear, conduction="air", frequency=f, db=db)
                for ear in ("right", "left")
                for f in (500, 1000, 2000, 4000)
            )
        self.client.force_login(user)
        self.cookie = {
            "name": settings.SESSION_COOKIE_NAME,
            "value": self.client.cookies[settings.SESSION_COOKIE_NAME].value,
            "url": self.live_server_url,
        }

    def open(self, width, javascript=True, double_text=False):
        """The compare page with its numbers' fold open; the screen is tall enough for both."""
        self.context = self.browser.new_context(
            viewport={"width": width, "height": 1600}, java_script_enabled=javascript
        )
        self.context.add_cookies([self.cookie])
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.page = self.context.new_page()
        self.addCleanup(self.context.close)
        self.page.goto(f"{self.live_server_url}/audiograms/compare")
        self.page.wait_for_load_state("load")
        if double_text:
            self.double_text()
        self.numbers().locator("summary").click()

    def numbers(self):
        return self.main().locator("details", has_text="看每個頻率的數字")

    def boxes(self):
        """The two number tables' scrolling boxes, as a screen reader finds them."""
        boxes = self.numbers().get_by_role("region", name=re.compile("^右耳 "))
        expect(boxes).to_have_count(2)
        return boxes.all()

    def shown_hints(self):
        return self.main().get_by_text(self.HINT, exact=True).filter(visible=True)

    def overflows(self, box):
        return box.evaluate("box => box.scrollWidth > box.clientWidth")

    def scroll_to_end(self, box):
        box.evaluate("box => box.scrollTo({left: box.scrollWidth, behavior: 'instant'})")

    def edge_lightness(self, box):
        """How light the box's left and right edges are, at their lightest pixel, two pixels in.
        Measured mid-screen, clear of the bottom tab bar fixed over the page."""
        box.evaluate("box => box.scrollIntoView({block: 'center', behavior: 'instant'})")
        rect = box.bounding_box()
        lightness = []
        for x in (round(rect["x"]) + 2, round(rect["x"] + rect["width"]) - 3):
            png = self.page.screenshot(
                clip={"x": x, "y": round(rect["y"]), "width": 1, "height": int(rect["height"])}
            )
            source = "data:image/png;base64," + base64.b64encode(png).decode()
            lightness.append(self.pixels.evaluate(self.LIGHTEST, source))
        return lightness

    def assert_shaded(self, box, left, right):
        for side, shaded, lightness in zip(
            ("left", "right"), (left, right), self.edge_lightness(box), strict=True
        ):
            if shaded:
                self.assertLess(lightness, self.SHADED, f"{side} edge has no shadow")
            else:
                self.assertGreaterEqual(lightness, self.CLEAR, f"{side} edge has a shadow")

    # #338 acceptance 18
    def test_double_text_shows_the_hint_and_the_shadow_moves_to_the_left_at_the_end(self):
        self.open(320, double_text=True)
        with self.saving_artifacts():
            boxes = self.boxes()
            expect(self.shown_hints()).to_have_count(len(boxes))
            for box, hint in zip(boxes, self.shown_hints().all(), strict=True):
                self.assertTrue(self.overflows(box))
                # Just above its table.
                hint_box, table_box = hint.bounding_box(), box.bounding_box()
                gap = table_box["y"] - (hint_box["y"] + hint_box["height"])
                self.assertGreaterEqual(gap, 0)
                self.assertLess(gap, 20)
                self.assert_shaded(box, left=False, right=True)
                self.scroll_to_end(box)
                self.assert_shaded(box, left=True, right=False)

    # #338 acceptance 19; and the hint follows the text size and the screen's width.
    def test_fitting_tables_have_no_shadow_or_hint_and_the_hint_follows_size_changes(self):
        self.open(390)
        with self.saving_artifacts():
            for box in self.boxes():
                self.assertFalse(self.overflows(box))
                self.assert_shaded(box, left=False, right=False)
            expect(self.shown_hints()).to_have_count(0)
            self.page.set_viewport_size({"width": 320, "height": 1600})
            self.double_text()
            expect(self.shown_hints()).to_have_count(2)
            self.double_text(on=False)
            expect(self.shown_hints()).to_have_count(0)
            self.double_text()
            expect(self.shown_hints()).to_have_count(2)
            self.page.set_viewport_size({"width": 1280, "height": 1600})
            expect(self.shown_hints()).to_have_count(0)

    # #338 acceptance 20
    def test_without_javascript_the_shadow_stays_and_paper_shows_neither(self):
        with self.subTest(javascript=False):
            self.open(320, javascript=False, double_text=True)
            for box in self.boxes():
                self.assertTrue(self.overflows(box))
                self.assert_shaded(box, left=False, right=True)
            expect(self.main().get_by_text(self.HINT)).to_have_count(0)
        with self.subTest(media="print"):
            self.open(320, double_text=True)
            expect(self.shown_hints()).to_have_count(2)
            self.page.emulate_media(media="print")
            expect(self.shown_hints()).to_have_count(0)
            for box in self.boxes():
                self.assert_shaded(box, left=False, right=False)


class ScrollHelpersOnAPhone(OnAPhone):
    """Spec #338's play-in-view, meter and jump tests: on a phone, signed in as a returning user
    with an HHIE-S record (every answer 2, so 20 of 40) and an audiogram, each ear at one level
    across the four frequencies (RIGHT_DB, LEFT_DB)."""

    fixtures = ("questions_fixture.json",)
    RIGHT_DB = LEFT_DB = 55

    def setUp(self):
        self.user = consented_user(username="scroll_helpers_e2e")
        self.hhie_s = Questionnaire.objects.get(code="hhie-s")
        self.submission = Submission.objects.create(
            user=self.user, questionnaire=self.hhie_s, wearing_hearing_aid=False
        )
        Answer.objects.bulk_create(
            Answer(submission=self.submission, question=question, score=2)
            for question in self.hhie_s.questions.all()
        )
        audiogram = Audiogram.objects.create(user=self.user, tested_on=date(2026, 10, 1))
        AudiogramPoint.objects.bulk_create(
            AudiogramPoint(audiogram=audiogram, ear=ear, conduction="air", frequency=f, db=db)
            for ear, db in (("right", self.RIGHT_DB), ("left", self.LEFT_DB))
            for f in (500, 1000, 2000, 4000)
        )
        self.client.force_login(self.user)
        self.cookie = {
            "name": settings.SESSION_COOKIE_NAME,
            "value": self.client.cookies[settings.SESSION_COOKIE_NAME].value,
            "url": self.live_server_url,
        }

    def bring_into_view(self, selector):
        self.page.locator(selector).evaluate(
            "el => el.scrollIntoView({block: 'center', behavior: 'instant'})"
        )

    def wait_until(self, selector, state):
        """Until every animation in the first match of selector (itself, what is inside it and
        their ::before and ::after) is in that state, each one started."""
        wait_until(
            self.page,
            """([selector, state]) => {
                const all = document.querySelector(selector).getAnimations({subtree: true});
                return all.length && all.every(a => a.playState === state && a.startTime !== null);
            }""",
            arg=[selector, state],
        )


class PlayInViewTest(SavesFailureArtifacts, ScrollHelpersOnAPhone, StaticLiveServerTestCase):
    """Spec #338 (ticket #341, ADR 0029): entrance animations play once they are in view; on a
    phone, signed in as a returning user (the home's 照顧旅程, #459). #779: my guide no longer
    draws the route whose 目前這一站's ring these watched; its ear meters, below the screen under
    the 引導卡, are what waits there now. With HHIE-S and the audiogram, the journey's steps 1
    and 2 are done; step 3 is current."""

    def setUp(self):
        super().setUp()
        GuideChapterView.objects.create(user=self.user, chapter="before-you-go")
        AidAndSubsidy.objects.create(
            user=self.user,
            certificate="yes",
            form_9_done=True,
            notice_received=True,
            approved_ears="both",
            level="mid",
        )

    # Each keyframe animation's name and state, by what it moves: my guide's ear meters; on the
    # home's journey gauge-draw on the ticks and journey-ring (exclude CSS transitions).
    ANIMATIONS = """(within) => document.getAnimations()
        .filter(a => a.animationName && a.effect.target.closest(within))
        .map(a => ({ name: a.animationName, state: a.playState, time: a.currentTime }))"""
    STOP = 'section[aria-labelledby="fitting-title"] .meter'
    JOURNEY = ".journey-steps"
    # The journey waits for its 現在這一步's row (#459; since #751 its card is on top), and its
    # first tick shows the end.
    JOURNEY_HERE = '.journey-step[aria-current="step"][data-play-in-view]'
    TICK = ".journey-step.is-done .journey-dot path"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def open(
        self,
        path,
        width=390,
        height=640,
        javascript=True,
        motion="no-preference",
        double=False,
        prepare=None,
    ):
        """prepare, if given, is called with the browser context before the page opens."""
        self.context = self.browser.new_context(
            viewport={"width": width, "height": height},
            java_script_enabled=javascript,
            reduced_motion=motion,
        )
        self.context.add_cookies([self.cookie])
        if double:
            # Set before the page's scripts run, so the page is judged at that size from the start.
            self.context.add_init_script(
                f"""document.addEventListener("readystatechange", () => {{
                    document.documentElement.style.setProperty(
                        "font-size", "{self.DOUBLE_TEXT_SIZE}", "important");
                }}, {{ once: true }});"""
            )
        if prepare:
            prepare(self.context)
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.page = self.context.new_page()
        self.addCleanup(self.context.close)
        self.page.goto(f"{self.live_server_url}{path}")

    def animations(self, within):
        return self.page.evaluate(self.ANIMATIONS, within)

    def states(self, within):
        return {a["state"] for a in self.animations(within)}

    def assert_plays_without_waiting(self, within):
        # Running, or already over on a slow machine; only one held for the screen is paused.
        states = self.states(within)
        self.assertTrue(states, within)
        self.assertNotIn("paused", states, within)

    def scroll_by(self, y):
        self.page.evaluate("y => window.scrollBy({top: y, behavior: 'instant'})", y)

    # #338 acceptance 7: below the screen the meters wait; partly showing, or with their foot
    # under the tab bar, they still wait; wholly in view they play once, and coming back does not
    # replay.
    def test_meters_play_once_in_view(self):
        self.open("/guide")
        with self.saving_artifacts():
            open_audiogram_numbers(self.page)  # #780: the meters are in its shut fold
            here = self.main().locator(self.STOP)
            expect(here).not_to_be_in_viewport()
            self.assertEqual(self.states(self.STOP), {"paused"})
            # Their top just showing above the tab bar.
            tab_bar = self.page.get_by_role("navigation", name="主要導覽").bounding_box()
            self.scroll_by(here.bounding_box()["y"] - tab_bar["y"] + 20)
            expect(here).to_be_in_viewport()
            self.assertEqual(self.states(self.STOP), {"paused"})
            # On the screen, but their foot 10px under the tab bar.
            box = here.bounding_box()
            self.assertLess(box["height"], tab_bar["y"] / 2)
            self.scroll_by(box["y"] + box["height"] - tab_bar["y"] - 10)
            self.assertGreaterEqual(here.bounding_box()["y"], 0)
            self.assertEqual(self.states(self.STOP), {"paused"})

            self.bring_into_view(self.STOP)
            self.wait_until(self.STOP, "finished")
            ended = self.animations(self.STOP)
            # Away and back again: still ended, not playing a second time.
            self.page.evaluate("window.scrollTo({top: 0, behavior: 'instant'})")
            self.bring_into_view(self.STOP)
            self.page.wait_for_timeout(300)
            self.assertEqual(self.animations(self.STOP), ended)

    # #780 (spec #774): the meters wait in the shut 看聽力圖數值與計算公式 fold, longer than they
    # take to fill, and fill once it is opened with them in view, not unseen before.
    def test_meters_in_the_shut_fold_wait_until_it_is_opened(self):
        self.open("/guide")
        with self.saving_artifacts():
            summary = self.main().locator(f"{AUDIOGRAM_NUMBERS} > summary")
            expect(summary).to_have_text("看聽力圖數值與計算公式")
            summary.evaluate("el => el.scrollIntoView({block: 'start', behavior: 'instant'})")
            here = self.main().locator(self.STOP)
            expect(here).to_be_hidden()
            self.page.wait_for_timeout(1500)  # past the fill's 1.2 seconds
            summary.click()
            expect(here).to_be_in_viewport()
            self.wait_until(self.STOP, "running")
            self.wait_until(self.STOP, "finished")

    # #780 (spec #774): without JavaScript the fold opens too, and its numbers are there to read.
    def test_the_fold_opens_without_javascript(self):
        self.open("/guide", javascript=False)
        with self.saving_artifacts():
            meter = self.main().locator(self.STOP)
            expect(meter).to_be_hidden()
            self.main().get_by_text("看聽力圖數值與計算公式", exact=True).click()
            expect(meter).to_be_visible()
            expect(meter).to_contain_text("右耳四頻平均 55 dB HL")
            expect(meter).to_contain_text("正常上限 25")

    def test_walked_journey_ticks_and_line_play_before_current_step_is_in_view(self):
        # Desktop split sidebar (>= 52em) shows the walked ticks and current-step ring.
        self.open("/", width=1024, height=560)
        with self.saving_artifacts():
            first_step = self.page.locator(".journey-step:first-child summary")
            here = self.page.locator(self.JOURNEY_HERE)
            # Scroll so step 1 is wholly inside the viewport while the current step (step 3) is
            # still below it.
            first_box = first_step.bounding_box()
            self.scroll_by(first_box["y"] + first_box["height"] - 560 + 20)
            self.assertGreaterEqual(first_step.bounding_box()["y"], 0)
            self.assertLessEqual(
                first_step.bounding_box()["y"] + first_step.bounding_box()["height"], 560
            )
            self.assertGreater(here.bounding_box()["y"] + here.bounding_box()["height"], 560)
            self.assert_plays_without_waiting(".journey-step.is-walked")
            self.wait_until(".journey-step.is-walked", "finished")
            expect(self.page.locator(self.TICK).first).to_have_css("stroke-dashoffset", "0px")
            self.assertEqual(self.states(self.JOURNEY_HERE), {"paused"})

    # #338 acceptance 10 (this ticket's part): with reduced motion the route's ring and the
    # home's journey are their end look from the start, nothing playing or waiting to play.
    def test_reduced_motion_shows_the_end_at_once(self):
        self.open("/guide", motion="reduce")
        with self.saving_artifacts():
            expect(self.main().locator(self.STOP)).to_have_count(1)
            self.assertEqual(self.page.evaluate(f"{TIMED_ANIMATIONS}.length"), 0)
            self.page.goto(f"{self.live_server_url}/")
            expect(self.page.locator(self.JOURNEY)).to_be_attached()
            self.assertEqual(self.page.evaluate(f"{TIMED_ANIMATIONS}.length"), 0)
            expect(self.page.locator(self.TICK).first).to_have_css("stroke-dashoffset", "0px")

    # #338 acceptance 11 (this ticket's part): without JavaScript nothing waits for the screen:
    # the meters below it play on arrival. The home's journey plays only on a tab's first visit,
    # which takes JavaScript to know (#459): it shows the end.
    def test_without_javascript_animations_play_on_arrival(self):
        self.open("/guide", javascript=False)
        with self.saving_artifacts():
            open_audiogram_numbers(self.page)  # #780: the meters are in its shut fold
            meter = 'section[aria-labelledby="fitting-title"] .meter'
            expect(self.main().locator(meter)).not_to_be_in_viewport()
            self.assert_plays_without_waiting(meter)
            self.page.goto(f"{self.live_server_url}/")
            self.assertEqual(self.animations(self.JOURNEY), [])
            expect(self.page.locator(self.TICK).first).to_have_css("stroke-dashoffset", "0px")

    # #338 acceptance 12: at 200% text when 現在這一步 sits below the screen, the journey waits.
    def test_double_text_journey_waits(self):
        self.open("/", width=1024, height=1000, double=True)
        with self.saving_artifacts():
            here = self.page.locator(self.JOURNEY_HERE)
            box = here.bounding_box()
            self.assertGreater(box["y"] + box["height"], 1000)
            self.assertEqual(self.states(self.JOURNEY), {"paused"})
            self.assertEqual(
                {a["name"] for a in self.animations(self.JOURNEY)},
                {"gauge-draw", "journey-ring"},
            )
            # Not yet drawn: the tick still hidden.
            expect(self.page.locator(self.TICK).first).to_have_css("stroke-dashoffset", "1px")

            self.bring_into_view(self.JOURNEY_HERE)
            self.wait_until(self.JOURNEY, "finished")
            expect(self.page.locator(self.TICK).first).to_have_css("stroke-dashoffset", "0px")

    # #338 review: the layout changing without a scroll (here the text going back to its usual
    # size) brings the journey's 現在這一步 into view, and it plays.
    def test_journey_plays_when_the_layout_brings_it_into_view(self):
        self.open("/", width=1024, height=1300, double=True)
        with self.saving_artifacts():
            expect(self.page.locator(self.JOURNEY)).to_be_attached()
            self.page.wait_for_timeout(300)
            self.assertEqual(self.states(self.JOURNEY), {"paused"})
            self.double_text(on=False)
            self.wait_until(self.JOURNEY, "finished")
            self.assertEqual(self.page.evaluate("window.scrollY"), 0)

    # #338 review: when site-shell.js (in-view.js) never runs (here it fails to load), nothing waits
    # for ever: about 3 seconds after the page starts, the animations play as without JavaScript,
    # the meters below the screen too.
    def test_animations_play_anyway_when_the_scroll_helpers_fail_to_load(self):
        self.open(
            "/guide",
            prepare=lambda context: context.route("**/site-shell.js", lambda r: r.abort()),
        )
        with self.saving_artifacts():
            open_audiogram_numbers(self.page)  # #780: the meters are in its shut fold
            here = self.main().locator(self.STOP)
            expect(here).not_to_be_in_viewport()
            self.assertEqual(self.states(self.STOP), {"paused"})
            self.wait_until(self.STOP, "finished")
            expect(here).not_to_be_in_viewport()
            # Started about 3 seconds after the page did (the document timeline's 0).
            start = here.evaluate("el => el.getAnimations({subtree: true})[0].startTime")
            self.assertGreaterEqual(start, 3000)
            self.assertLess(start, 4500)

    # #338 review: each helper sets up on its own. Without ResizeObserver (iPhones before iOS
    # 13.4) the back-to-top button, set up before the others, cannot finish; the entrance
    # animations still wait to be in view, and a jump still lights its box.
    def test_one_helper_failing_leaves_the_others_working(self):
        self.open(
            "/guide",
            prepare=lambda context: context.add_init_script("delete window.ResizeObserver"),
        )
        with self.saving_artifacts():
            open_audiogram_numbers(self.page)  # #780: the meters are in its shut fold
            expect(self.main().locator(self.STOP)).not_to_be_in_viewport()
            # Past the 3 seconds after which the animations would stop waiting.
            self.page.wait_for_timeout(3500)
            self.assertEqual(self.states(self.STOP), {"paused"})
            self.bring_into_view(self.STOP)
            self.wait_until(self.STOP, "finished")

            # #467: a jump within the page (看我的路線 went with the route moving to the top).
            self.page.evaluate("window.scrollTo({top: 0, behavior: 'instant'})")
            self.page.evaluate(
                """() => {
                    const link = document.createElement("a");
                    link.href = "#contents-title";
                    link.textContent = "jump";
                    document.querySelector("main").append(link);
                    link.click();
                }"""
            )
            route = self.main().locator('section[aria-labelledby="contents-title"]')
            expect(route).to_have_css("outline-color", "rgb(0, 102, 204)")
            expect(route).to_have_css("outline-style", "solid")


class GuideMeterFillTest(SavesFailureArtifacts, ScrollHelpersOnAPhone, StaticLiveServerTestCase):
    """Spec #338 (ticket #342, ADR 0029): my guide's meters fill from 0 once they are in view,
    the two ears together, the ratio on its own; on a phone, for a user with an HHIE-S record
    (so the meters start below the screen) and an audiogram of 60 and 50 dB HL (a 40.0% ratio)."""

    RIGHT_DB, LEFT_DB = 60, 50
    EARS = 'section[aria-labelledby="fitting-title"] .meter'
    RATIO = 'section[aria-labelledby="threshold-title"] .meter'
    # Each animation in the meter: its name, state, time, start, length, and the class of what
    # it moves.
    ANIMATIONS = """(meter) => meter.getAnimations({subtree: true}).map(a => ({
        name: a.animationName, state: a.playState, time: a.currentTime, start: a.startTime,
        duration: a.effect.getComputedTiming().duration, target: a.effect.target.className,
    }))"""
    # How full each bar is drawn, as a share of its track.
    FILLS = """(meter) => [...meter.querySelectorAll(".meter-bar")].map(
        bar => bar.getBoundingClientRect().width / bar.parentElement.clientWidth)"""
    # The first bar's fill, as a share of where it ends, every 100ms through its animation.
    CURVE = """(meter) => {
        const bar = meter.querySelector(".meter-bar");
        const [fill] = bar.getAnimations();
        const end = bar.getBoundingClientRect().width;
        fill.pause();
        const shares = [];
        for (let time = 0; time <= 1200; time += 100) {
            fill.currentTime = time;
            shares.push(bar.getBoundingClientRect().width / end);
        }
        fill.finish();
        return shares;
    }"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def open(self, path="/guide", javascript=True, motion="no-preference"):
        self.context = self.browser.new_context(
            viewport={"width": 390, "height": 640},
            java_script_enabled=javascript,
            reduced_motion=motion,
        )
        self.context.add_cookies([self.cookie])
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.page = self.context.new_page()
        self.addCleanup(self.context.close)
        self.page.goto(f"{self.live_server_url}{path}")
        if path == "/guide":
            open_audiogram_numbers(self.page)  # #780: the meters are in its shut fold

    def animations(self, meter):
        return self.page.locator(meter).evaluate(self.ANIMATIONS)

    def assert_fills(self, meter, expected):
        found = self.page.locator(meter).evaluate(self.FILLS)
        self.assertEqual(len(found), len(expected))
        for fill, share in zip(found, expected, strict=True):
            self.assertAlmostEqual(fill, share, delta=0.01)

    def assert_below_the_tab_bar(self, meter):
        """The meter is not wholly in view: its foot is under the tab bar or below the screen."""
        tab_bar = self.page.get_by_role("navigation", name="主要導覽").bounding_box()
        box = self.page.locator(meter).bounding_box()
        self.assertGreater(box["y"] + box["height"], tab_bar["y"])

    def assert_ear_numbers(self):
        ears = self.page.locator(self.EARS)
        expect(ears).to_contain_text("右耳四頻平均 60 dB HL")
        expect(ears).to_contain_text("左耳四頻平均 50 dB HL")

    # #338 acceptance 8: below the screen both ear bars wait at 0; with their box wholly in
    # view they grow together, from 0 to their numbers over 1.2 seconds, quickly at first, then
    # slowly, never past the end. Only the bars move, not the line or its label, and the numbers
    # beside them are the end ones throughout.
    def test_ear_bars_fill_together_once_in_view(self):
        self.open()
        with self.saving_artifacts():
            ears = self.page.locator(self.EARS)
            self.assert_below_the_tab_bar(self.EARS)
            waiting = self.animations(self.EARS)
            self.assertEqual(
                [(a["name"], a["state"], a["time"], a["target"]) for a in waiting],
                [("meter-fill", "paused", 0, f"meter-bar meter-bar-{side}")
                 for side in ("right", "left")],
            )  # fmt: skip
            self.assert_fills(self.EARS, (0, 0))
            self.assert_ear_numbers()

            self.bring_into_view(self.EARS)
            self.wait_until(self.EARS, "running")
            playing = self.animations(self.EARS)
            self.assertEqual(len({a["start"] for a in playing}), 1)
            self.assertEqual({a["duration"] for a in playing}, {1200})
            self.assert_ear_numbers()

            self.wait_until(self.EARS, "finished")
            self.assert_fills(self.EARS, (60 / 120, 50 / 120))
            self.assert_ear_numbers()
            curve = ears.evaluate(self.CURVE)
            self.assertEqual(curve[0], 0)
            self.assertAlmostEqual(curve[-1], 1, delta=0.001)
            self.assertEqual(curve, sorted(curve))
            self.assertLessEqual(max(curve), 1.001)
            # Quick at first: three quarters of the way by half time.
            self.assertGreater(curve[6], 0.75)

    # #338 acceptance 9: the ratio's bar, in a box of its own, still waits at 0 after the ears
    # have filled, and fills only once it is in view. With a no-response point its hatched part
    # is in place from the start and only the bar grows into it.
    def test_ratio_bar_waits_for_its_own_box(self):
        self.open()
        with self.saving_artifacts():
            ratio = self.page.locator(self.RATIO)
            expect(ratio).to_contain_text("雙耳障礙比率（估算） 約 40.0%")
            # The ears' box wholly in view just above the tab bar, the ratio's still below it.
            tab_bar = self.page.get_by_role("navigation", name="主要導覽").bounding_box()
            ears = self.page.locator(self.EARS).bounding_box()
            self.page.evaluate(
                "y => window.scrollBy({top: y, behavior: 'instant'})",
                ears["y"] + ears["height"] - tab_bar["y"] + 10,
            )
            self.wait_until(self.EARS, "finished")
            self.assert_below_the_tab_bar(self.RATIO)
            self.assertEqual(
                [(a["state"], a["time"]) for a in self.animations(self.RATIO)], [("paused", 0)]
            )
            self.assert_fills(self.RATIO, (0,))

            self.bring_into_view(self.RATIO)
            self.wait_until(self.RATIO, "finished")
            self.assert_fills(self.RATIO, (0.40,))
            expect(ratio).to_contain_text("雙耳障礙比率（估算） 約 40.0%")

            # 40 and 80 dB HL, the left unheard at 4000 Hz: at least about 35.0%.
            points = AudiogramPoint.objects.filter(audiogram__user=self.user)
            points.filter(ear="right").update(db=40)
            points.filter(ear="left").update(db=80)
            points.filter(ear="left", frequency=4000).update(db=DB_MAX["air"], no_response=True)
            self.page.goto(f"{self.live_server_url}/guide")
            expect(ratio).to_contain_text("雙耳障礙比率（估算） 至少約 35.0%")
            self.assertEqual(
                [(a["state"], a["time"], a["target"]) for a in self.animations(self.RATIO)],
                [("paused", 0, "meter-bar meter-bar-ratio")],
            )
            self.assert_fills(self.RATIO, (0,))
            hatched_from = ratio.evaluate(
                """meter => {
                    const track = meter.querySelector(".meter-track");
                    const beyond = meter.querySelector(".meter-beyond").getBoundingClientRect();
                    return (beyond.left - track.getBoundingClientRect().left - track.clientLeft)
                        / track.clientWidth;
                }"""
            )
            self.assertAlmostEqual(hatched_from, 0.35, delta=0.01)

    # #338 acceptance 10 (this ticket's part): with reduced motion the meters are drawn to their
    # numbers from the start, below the screen, with nothing playing.
    def test_reduced_motion_draws_the_meters_full_at_once(self):
        self.open(motion="reduce")
        with self.saving_artifacts():
            self.assert_below_the_tab_bar(self.RATIO)
            for meter, fills in ((self.EARS, (60 / 120, 50 / 120)), (self.RATIO, (0.40,))):
                self.assertEqual(self.animations(meter), [], meter)
                self.assert_fills(meter, fills)

    # #338 acceptance 11 (this ticket's part): without JavaScript nothing waits for the screen:
    # both meters fill on arrival, though below it.
    def test_without_javascript_meters_fill_on_arrival(self):
        self.open(javascript=False)
        with self.saving_artifacts():
            self.assert_below_the_tab_bar(self.RATIO)
            for meter, count in ((self.EARS, 2), (self.RATIO, 1)):
                found = self.animations(meter)
                self.assertEqual([a["name"] for a in found], ["meter-fill"] * count, meter)
                # Running, or already over on a slow machine; waiting for the screen is paused.
                self.assertNotIn("paused", {a["state"] for a in found}, meter)

    # #338 acceptance 21, since #750 (spec #741, ADR 0077) the gauge in the score bar's place:
    # its arc draws itself once, and scrolled away and back it does not play again.
    def test_result_gauge_plays_once(self):
        self.open("/")
        with self.saving_artifacts():
            found = self.page.locator(".gauge")
            expect(found).to_be_visible()
            found.evaluate(
                "el => Promise.all(el.getAnimations({subtree: true}).map(a => a.finished))"
            )
            self.page.evaluate("window.scrollTo({top: 99999, behavior: 'instant'})")
            found.evaluate("el => el.scrollIntoView({block: 'center', behavior: 'instant'})")
            self.page.wait_for_timeout(300)
            running = (
                "el => el.getAnimations({subtree: true}).filter(a => a.playState === 'running')"
            )
            self.assertEqual(found.evaluate(f"{running}.length"), 0)


class JumpHighlightTest(SavesFailureArtifacts, ScrollHelpersOnAPhone, StaticLiveServerTestCase):
    """Spec #338 (ticket #343, ADR 0029): the box a jump lands on lights up in the brand blue
    with a pale blue glow, about 3 seconds; on a phone, signed in as a returning user."""

    # 50 dB in both ears is a 37.5% ratio, short of the threshold, so my guide offers
    # 「看沒有身障證明時」.
    RIGHT_DB = LEFT_DB = 50
    # Every frame for a while, what the reader sees of one box: its outline and glow, where it
    # is on the screen (and where the tab bar starts), and how far the page has scrolled. Also,
    # from the very start and on the same clock, the moments the box's highlight went on and came
    # off, and how long its animation is set to last.
    SAMPLE = """([selector, ms]) => {
        const t0 = performance.now();
        const litTimes = window.litTimes = [];
        const litAnimations = window.litAnimations = [];
        new MutationObserver((records) => {
            for (const { target, oldValue } of records) {
                const lit = target.classList.contains("jump-highlight");
                const wasLit = (oldValue || "").includes("jump-highlight");
                if (lit === wasLit || !target.contains(document.querySelector(selector))) continue;
                litTimes.push(performance.now() - t0);
                if (lit) litAnimations.push(...document.getAnimations()
                    .filter((a) => a.animationName === "jump-highlight")
                    .map((a) => a.effect.getComputedTiming().duration));
            }
        }).observe(document, {
            subtree: true, attributeFilter: ["class"], attributeOldValue: true,
        });
        const start = () => {
            const samples = window.samples = [];
            const end = performance.now() + ms;
            const tick = () => {
                const box = document.querySelector(selector);
                const style = getComputedStyle(box);
                const rect = box.getBoundingClientRect();
                samples.push({
                    t: performance.now() - t0, y: scrollY,
                    outline: style.outlineStyle === "none" ? "none" : style.outlineColor,
                    glow: style.boxShadow, top: rect.top, bottom: rect.bottom,
                    visible: document.querySelector(".site-nav").getBoundingClientRect().top,
                });
                if (performance.now() < end) requestAnimationFrame(tick);
                else window.sampled = true;
            };
            tick();
        };
        if (document.readyState === "loading") addEventListener("DOMContentLoaded", start);
        else start();
    }"""
    COLOUR = re.compile(r"rgba?\((\d+), (\d+), (\d+)(?:, ([\d.]+))?\)")
    CERTIFICATE = 'section[aria-labelledby="without-certificate"]'

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def open(self, path, motion="no-preference"):
        self.context = self.browser.new_context(
            viewport={"width": 390, "height": 640}, reduced_motion=motion
        )
        self.context.add_cookies([self.cookie])
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.page = self.context.new_page()
        self.addCleanup(self.context.close)
        self.page.goto(f"{self.live_server_url}{path}")
        # Smooth scrolling starts once the page and its fonts are in (layout.html).
        expect(self.page.locator("html")).to_have_class(re.compile(r"\bsmooth-scroll\b"))

    def sample_next_page(self, selector, ms=6000):
        self.context.add_init_script(f"({self.SAMPLE})(['{selector}', {ms}])")

    def sample_this_page(self, selector, ms=6000):
        self.page.evaluate(self.SAMPLE, [selector, ms])

    def samples(self):
        wait_until(self.page, "window.sampled", timeout=15000)
        return self.page.evaluate("window.samples")

    def light(self, sample):
        """How strongly the outline and the glow show the brand blue, 0 to 1 (0.25 is the
        glow's full strength): 0 for none, or another colour."""

        def alpha(text):
            found = self.COLOUR.search(text)
            if not found or tuple(map(int, found.groups()[:3])) != (0, 102, 204):
                return 0
            return float(found.group(4) or 1)

        return alpha(sample["outline"]), alpha(sample["glow"])

    def assert_lights(self, samples, reduced=False, scrolled=False):
        lit = [s for s in samples if self.light(s)[0] > 0]
        self.assertTrue(lit, "the box never lit")
        # The frames show how it looks, not for how long: a busy machine draws the first one late.
        on, off = self.page.evaluate("window.litTimes")
        # Lit once, in one go.
        self.assertEqual(lit, [s for s in samples if lit[0]["t"] <= s["t"] <= lit[-1]["t"]])
        after = [s for s in samples if s["t"] > lit[-1]["t"]]
        # Only once the page had stopped moving (after scrolling there, when it did), with the
        # box in view above the tab bar, wholly or filling half of what shows.
        first = lit[0]
        if scrolled:
            self.assertNotEqual(samples[0]["y"], first["y"])
        # Not moving from then on. (A scroll event may still come a frame later for a scroll
        # already done, as the page opens: the position is what counts.)
        self.assertEqual({s["y"] for s in lit + after}, {first["y"]})
        visible = first["visible"]
        shown = min(first["bottom"], visible) - max(first["top"], 0)
        self.assertTrue(
            (first["top"] >= 0 and first["bottom"] <= visible) or shown >= visible / 2, first
        )
        # Held at full strength about 1.5 seconds: the brand blue, a pale blue glow.
        for sample in samples:
            if on <= sample["t"] <= on + 1300:
                self.assertEqual(self.light(sample), (1, 0.22), sample)
        # Then fading for 1.5 seconds, or, with reduced motion, full until it goes at once.
        fading = [s for s in lit if 0 < self.light(s)[0] < 1]
        if reduced:
            self.assertEqual(fading, [])
        else:
            self.assertTrue([s for s in fading if on + 1700 <= s["t"] <= on + 2700], lit)
        self.assertGreater(off - on, 2800)
        self.assertLess(off - on, 3300)
        # Nothing shows once it has come off, and the fade lasts as long as the box stays lit.
        self.assertLessEqual(lit[-1]["t"], off)
        self.assertEqual(self.page.evaluate("window.litAnimations"), [] if reduced else [3000])
        # And back as it was.
        self.assertTrue(after)
        self.assertEqual({self.light(s) for s in after}, {(0, 0)})

    def assert_never_lights(self, samples):
        """Neither the brand-blue outline nor the glow, at any moment."""
        self.assertEqual({self.light(s) for s in samples}, {(0, 0)})

    # #338 acceptance 13: from my guide to the form 9 chapter, landing on 沒有身障證明時; the
    # 段落框 lights once the page is still, holds, and fades within about 3 seconds.
    # Acceptance 16: with reduced motion it shows at once and goes at once 3 seconds later.
    def test_section_box_lights_after_a_jump_from_another_page(self):
        for motion in ("no-preference", "reduce"):
            with self.subTest(motion=motion):
                self.open("/guide", motion=motion)
                with self.saving_artifacts():
                    self.sample_next_page(self.CERTIFICATE)
                    # #779: the route's stop that linked it is gone; the threshold's fold has it,
                    # in the 看聽力圖數值與計算公式 fold (#780).
                    open_audiogram_numbers(self.page)
                    threshold = self.main().get_by_role("region", name="身障鑑定門檻")
                    threshold.get_by_text("看完整說明").click()
                    threshold.get_by_role("link", name="看沒有身障證明時").click()
                    expect(self.page).to_have_url(re.compile(r"/guide/form-9#without-certificate$"))
                    samples = self.samples()
                    self.assert_lights(samples, reduced=motion == "reduce")
                    if motion == "reduce":
                        self.assertEqual(self.page.evaluate(f"{TIMED_ANIMATIONS}.length"), 0)

    # Acceptance 14: the family page's topics from the shared report light up whole. #469: the
    # zone's list has no jump links left; 陪伴配戴助聽器 is a fold that lights as one (on the
    # hearing aids page since readability batch 2), and 怎麼跟聽損的家人說話 opens a page of its
    # own.
    def test_family_topic_lights_from_the_shared_report(self):
        share = ReportShare.objects.create(user=self.user)
        report = f"{self.live_server_url}/shared/{share.token}/report"
        self.open("/family")
        with self.saving_artifacts():
            self.page.goto(report)
            self.sample_next_page("details#aid-title")
            self.page.get_by_role("link", name="陪伴配戴助聽器").click()
            expect(self.page).to_have_url(re.compile(r"/family/hearing-aids#aid-title$"))
            self.assert_lights(self.samples())

            self.page.goto(report)
            self.page.get_by_role("link", name="怎麼跟聽損的家人說話").click()
            expect(self.page).to_have_url(re.compile(r"/family/talk$"))

        # The urgent topic is a card of its own, with a look of its own; it lights the same way,
        # with reduced motion too.
        for motion in ("no-preference", "reduce"):
            with self.subTest(motion=motion):
                self.open("/family", motion=motion)
                self.page.goto(report)
                self.sample_next_page('section[aria-labelledby="urgent-title"]')
                self.page.get_by_role("link", name="什麼時候要馬上就醫").click()
                self.assert_lights(self.samples(), reduced=motion == "reduce")

    # Acceptance 15: a stop's 修改 lights its question (#779: at its chapter's foot, as my
    # guide no longer draws the route to jump back to).
    def test_a_stop_s_edit_lights_its_question(self):
        AidAndSubsidy.objects.create(user=self.user, certificate="yes")
        self.open("/guide/assessment")
        with self.saving_artifacts():
            self.sample_next_page("#stop-question")
            self.main().get_by_role("link", name="修改身障鑑定與鑑定醫院的回答").click()
            expect(self.page).to_have_url(re.compile(r"\?edit=1#stop-question$"))
            self.assert_lights(self.samples())

    # Acceptance 17: the skip link and the answer page's error summary light nothing; the
    # question keeps only its red marking.
    def test_skip_link_and_error_summary_light_nothing(self):
        self.open("/family")
        with self.saving_artifacts():
            self.sample_this_page("main", ms=1500)
            self.page.keyboard.press("Tab")
            self.page.keyboard.press("Enter")
            expect(self.main()).to_be_focused()
            self.assert_never_lights(self.samples())

            # Sent with nothing answered, past the browser's own check, for the server's summary.
            self.page.goto(f"{self.live_server_url}/questionnaire/{self.hhie_s.pk}")
            with self.page.expect_navigation():
                self.page.evaluate("document.getElementById('answer-form').submit()")
            expect(self.page.locator("html")).to_have_class(re.compile(r"\bsmooth-scroll\b"))
            summary = self.page.locator("#error-summary")
            self.sample_this_page("#question-3", ms=1500)
            summary.get_by_role("link", name="第 3 題").click()
            expect(self.page).to_have_url(re.compile(r"#question-3$"))
            self.assert_never_lights(self.samples())
            # Its red marking is still there: the error under the question, in the error red.
            error = self.page.locator("#question-3").get_by_text("這一題還沒有回答")
            expect(error).to_be_visible()
            expect(error).to_have_css("color", "rgb(143, 42, 18)")

    # Acceptance 17's other error summary: the 配戴比較 form's links light nothing either.
    def test_comparison_form_error_links_light_nothing(self):
        aided = Submission.objects.create(
            user=self.user, questionnaire=self.hhie_s, wearing_hearing_aid=True
        )
        Answer.objects.bulk_create(
            Answer(submission=aided, question=question, score=0)
            for question in self.hhie_s.questions.all()
        )
        # 查看比較 with neither record chosen.
        self.open(f"/comparisons/{self.hhie_s.pk}?action=preview")
        with self.saving_artifacts():
            errors = self.page.locator("#comparison-errors")
            for name, target in (("沒戴助聽器時", "#id_unaided_0"), ("戴助聽器時", "#id_aided_0")):
                self.sample_this_page(target, ms=1500)
                errors.get_by_role("link", name=name, exact=True).click()
                expect(self.page).to_have_url(re.compile(f"{target}$"))
                self.assert_never_lights(self.samples())


def pseudo_style(locator, pseudo, prop):
    return locator.evaluate(
        "(el, [pseudo, prop]) => getComputedStyle(el, pseudo)[prop]", [pseudo, prop]
    )


class LayoutOnAPhone(OnAPhone):
    """Spec #354's layout tests: one browser for the class, a signed-in user's session cookie,
    pages opened at a size, and what is measured on them."""

    PHONE = (390, 844)
    DESKTOP = (1440, 900)
    SHARE_SHEET = "navigator.share = () => Promise.resolve();"
    NO_SHARE_SHEET = "delete Navigator.prototype.share;"
    # Each line an element's words take, as [its words without spaces, its width]: a range per
    # character, a new line wherever one starts lower than the last.
    LINES = """el => {
        const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
        const lines = [];
        let top = null;
        for (let node = walker.nextNode(); node; node = walker.nextNode()) {
            for (let i = 0; i < node.length; i++) {
                if (!node.data[i].trim()) continue;
                const range = document.createRange();
                range.setStart(node, i);
                range.setEnd(node, i + 1);
                const box = range.getBoundingClientRect();
                if (top === null || box.top > top + box.height / 2) {
                    lines.push({ text: "", left: box.left, right: box.right });
                    top = box.top;
                }
                const line = lines[lines.length - 1];
                line.text += node.data[i];
                line.left = Math.min(line.left, box.left);
                line.right = Math.max(line.right, box.right);
            }
        }
        return lines.map((line) => [line.text, line.right - line.left]);
    }"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def sign_in(self, user):
        """Signs user in; the pages opened carry their session cookie."""
        self.user = user
        self.client.force_login(self.user)
        self.cookie = {
            "name": settings.SESSION_COOKIE_NAME,
            "value": self.client.cookies[settings.SESSION_COOKIE_NAME].value,
            "url": self.live_server_url,
        }

    def just_sent(self, record):
        """The next result page opened is record's just sent (views.common.JUST_SAVED), with the
        green line on top, as when the answer page lands there."""
        session = self.client.session
        session[JUST_SAVED] = record.pk
        session.save()

    def open(
        self, path, size=PHONE, signed_in=True, script="", java_script_enabled=True, touch=False
    ):
        """Opens path in a fresh browser window of size; script runs before the page's own.
        Touch is a phone without a mouse."""
        width, height = size
        self.context = self.browser.new_context(
            viewport={"width": width, "height": height},
            java_script_enabled=java_script_enabled,
            has_touch=touch,
            is_mobile=touch,
        )
        # The family page's 複製網址 reads back what it copied.
        self.context.grant_permissions(
            ["clipboard-read", "clipboard-write"], origin=self.live_server_url
        )
        if signed_in:
            self.context.add_cookies([self.cookie])
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.page = self.context.new_page()
        self.addCleanup(self.context.close)
        if script:
            self.page.add_init_script(script)
        self.page.goto(f"{self.live_server_url}{path}")
        self.page.wait_for_load_state("load")

    def style(self, locator, prop):
        return locator.evaluate("(el, prop) => getComputedStyle(el)[prop]", prop)

    def rem(self):
        return self.page.evaluate("parseFloat(getComputedStyle(document.documentElement).fontSize)")

    def font_size(self, locator):
        return float(self.style(locator, "fontSize")[:-2])

    def lines(self, locator):
        return locator.evaluate(self.LINES)


class FooterPinButtonRowsT359Test(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """#359 (spec #354, 全站共通): the footer at the window's foot on short pages, the gap between
    the danger and cancel buttons, and the step-by-step button rows on phones."""

    fixtures = ("questions_fixture.json",)
    SHORT_PAGES = ("/shared/no-such-link", "/add_to_home", "/audiograms/new")
    # The footer's top edge and the box above it, both in pixels from the page's top.
    FOOTER_GAP = """() => {
        const footer = document.querySelector(".site-footer").getBoundingClientRect();
        const main = document.getElementById("main-content").getBoundingClientRect();
        return footer.top - main.bottom;
    }"""

    def setUp(self):
        self.sign_in(consented_user(username="footer_pin_e2e", password="Fake-pass-2468"))

    # Acceptance 1: a short page's footer ends at the window's foot, the arch keeps at least its
    # 5.5rem above it, and on a phone the tab bar covers none of the footer's words.
    def test_short_pages_pin_the_footer_to_the_bottom(self):
        with self.saving_artifacts():
            for size in (self.DESKTOP, self.PHONE):
                for path in self.SHORT_PAGES:
                    with self.subTest(path=path, width=size[0]):
                        self.open(path, size)
                        self.page.evaluate("window.scrollTo({top: 1e6, behavior: 'instant'})")
                        footer = self.page.locator(".site-footer").bounding_box()
                        self.assertAlmostEqual(footer["y"] + footer["height"], size[1], delta=1)
                        gap = self.page.evaluate(self.FOOTER_GAP)
                        self.assertGreaterEqual(gap, 5.5 * self.rem() - 1)
                        # #465: no tab bar while marking an audiogram, so nothing to cover.
                        if size == self.PHONE and path != "/audiograms/new":
                            tab_bar = self.page.locator(".site-nav").bounding_box()
                            last_line = self.page.locator(".site-footer p").last.bounding_box()
                            self.assertLessEqual(last_line["y"] + last_line["height"], tab_bar["y"])

    # Acceptance 1: on a long page the gap above the footer is the 5.5rem it was before.
    def test_long_page_keeps_the_gap_above_the_footer(self):
        with self.saving_artifacts():
            for size in (self.DESKTOP, self.PHONE):
                with self.subTest(width=size[0]):
                    self.open("/privacy", size)
                    self.assertGreater(
                        self.page.evaluate("document.documentElement.scrollHeight"), size[1]
                    )
                    gap = self.page.evaluate(self.FOOTER_GAP)
                    self.assertAlmostEqual(gap, 5.5 * self.rem(), delta=1)

    # Acceptance 3: 確定刪除 (刪除帳號) and 取消 are at least 1rem apart, side by side or stacked.
    def test_delete_and_cancel_stand_apart(self):
        with self.saving_artifacts():
            audiogram = Audiogram.objects.create(user=self.user, tested_on=date(2026, 10, 1))
            pages = (
                (f"/audiograms/{audiogram.pk}/delete", "確定刪除"),
                ("/account/delete", "刪除帳號"),
            )
            for size in (self.DESKTOP, self.PHONE):
                for path, danger in pages:
                    with self.subTest(path=path, width=size[0]):
                        self.open(path, size)
                        main = self.main()
                        first = main.get_by_role("button", name=danger, exact=True).bounding_box()
                        cancel = main.get_by_role("link", name="取消", exact=True).bounding_box()
                        beside = cancel["x"] - (first["x"] + first["width"])
                        below = cancel["y"] - (first["y"] + first["height"])
                        self.assertGreaterEqual(max(beside, below), self.rem() - 0.5)

    def buttons(self, names):
        return [self.main().get_by_role(role, name=name, exact=True) for role, name in names]

    def assert_row_filled(self, names):
        """On a phone the row's buttons share its whole width: one fills it, two take half each."""
        buttons = self.buttons(names)
        for button in buttons:
            expect(button).to_be_visible()
        # Measured at one moment: after 下一題 the page may still be scrolling to the question.
        row, *boxes = buttons[0].evaluate(
            "el => [el.parentElement, ...el.parentElement.querySelectorAll(':scope > .btn')]"
            ".map((part) => part.getBoundingClientRect().toJSON())"
        )
        self.assertEqual(len(boxes), len(names))
        first, last = boxes[0], boxes[-1]
        self.assertAlmostEqual(first["x"], row["x"], delta=1)
        self.assertAlmostEqual(last["x"] + last["width"], row["x"] + row["width"], delta=1)
        if len(buttons) == 2:
            self.assertAlmostEqual(first["width"], last["width"], delta=1)
            self.assertAlmostEqual(first["y"], last["y"], delta=1)

    def assert_words_wide(self, names):
        """Each button is as wide as its words, under half its row."""
        for (_, name), button in zip(names, self.buttons(names), strict=True):
            row = button.evaluate("el => el.parentElement.getBoundingClientRect().width")
            self.assertLess(button.bounding_box()["width"], row / 2, name)

    WIZARD = (("link", "上一步"), ("button", "下一步"))

    # Acceptance 4: the wizard's 上一步／下一步 fill the row on a phone; a wide screen is as before.
    def test_wizard_buttons_fill_the_row_on_a_phone(self):
        with self.saving_artifacts():
            self.open("/questionnaire_list", self.PHONE)
            self.assert_row_filled(self.WIZARD)
            self.open("/questionnaire_list", self.DESKTOP)
            self.assert_words_wide(self.WIZARD)

    # Acceptance 4: 下一題 alone fills the row; 上一題 with 下一題, then with 送出, take half each.
    def test_answer_buttons_fill_the_row_on_a_phone(self):
        with self.saving_artifacts():
            hhie_s = Questionnaire.objects.get(code="hhie-s")
            self.open(f"/questionnaire/{hhie_s.pk}", self.PHONE)
            expect(self.main().get_by_role("group")).to_contain_text("有沒有戴助聽器")
            self.assert_row_filled((("button", "下一題"),))
            self.answer("沒戴")
            self.next()
            self.question(1)
            self.assert_row_filled((("button", "上一題"), ("button", "下一題")))
            for number in range(1, QUESTION_COUNT):
                self.answer("有時", number)
                self.next()
            self.question(QUESTION_COUNT)
            self.assert_row_filled((("button", "上一題"), ("button", "送出")))
            self.open(f"/questionnaire/{hhie_s.pk}", self.DESKTOP)
            expect(self.main().get_by_role("group")).to_contain_text("有沒有戴助聽器")
            self.assert_words_wide((("button", "下一題"),))

    # Acceptance 4: other pages keep buttons as wide as their words on a phone.
    def test_other_button_rows_keep_their_width_on_a_phone(self):
        with self.saving_artifacts():
            audiogram = Audiogram.objects.create(user=self.user, tested_on=date(2026, 10, 1))
            self.open(f"/audiograms/{audiogram.pk}/delete", self.PHONE)
            self.assert_words_wide((("button", "確定刪除"), ("link", "取消")))


class FooterOneRowTest(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """Readability batch 1 (docs/planning/redesign/mockup-readability-batch1.html, the owner's A):
    on a phone each icon is over its words, at most three links a row since spec #633 (the #634
    mockup's A); a computer keeps the icon beside the words. The links stay at least 44px tall to
    tap."""

    LINKS = ("家人專區", "關於聽伴", "意見回饋", "隱私權說明", "帳號設定")
    # The box of a link's words alone, without its icon.
    WORDS = """el => {
        const words = [...el.childNodes].find((n) => n.nodeType === 3 && n.data.trim());
        const range = document.createRange();
        range.selectNodeContents(words);
        const box = range.getBoundingClientRect();
        return { x: box.left, y: box.top, width: box.width, height: box.height };
    }"""

    def setUp(self):
        self.sign_in(consented_user(username="footer_row_e2e", password="Fake-pass-2468"))

    def boxes(self):
        """Each link's box, its icon's box and its words' box, in LINKS order."""
        footer = self.page.locator(".site-footer")
        boxes = []
        for name in self.LINKS:
            link = footer.get_by_role("link", name=name, exact=True)
            boxes.append(
                (
                    link.bounding_box(),
                    link.locator("svg").bounding_box(),
                    link.evaluate(self.WORDS),
                )
            )
        return boxes

    def test_a_phone_puts_three_links_a_row_icons_over_words(self):
        with self.saving_artifacts():
            for width in (320, 390):
                with self.subTest(width=width):
                    self.open("/privacy", (width, 844))
                    boxes = self.boxes()
                    tops = [round(link["y"]) for link, _, _ in boxes]
                    self.assertEqual(len(set(tops[:3])), 1, tops)
                    self.assertGreater(tops[3], tops[2], tops)
                    for (link, icon, words), name in zip(boxes, self.LINKS, strict=True):
                        self.assertGreaterEqual(link["height"], 44, name)
                        self.assertLessEqual(icon["y"] + icon["height"], words["y"] + 1, name)
                        # One line of words, the name not broken.
                        self.assertLess(words["height"], self.rem() * 2, name)

    def test_a_visitor_has_three_links_in_one_row(self):
        with self.saving_artifacts():
            self.open("/privacy", (320, 844), signed_in=False)
            footer = self.page.locator(".site-footer")
            expect(footer.get_by_role("link", name="帳號設定")).to_have_count(0)
            boxes = [
                footer.get_by_role("link", name=name, exact=True).bounding_box()
                for name in self.LINKS[:3]
            ]
            self.assertEqual(len({round(box["y"]) for box in boxes}), 1)
            for box in boxes:
                self.assertGreaterEqual(box["height"], 44)

    def test_a_computer_keeps_the_icon_beside_the_words(self):
        with self.saving_artifacts():
            self.open("/privacy", self.DESKTOP)
            for (_, icon, words), name in zip(self.boxes(), self.LINKS, strict=True):
                with self.subTest(link=name):
                    self.assertLessEqual(icon["x"] + icon["width"], words["x"] + 1)

    def test_double_text_size_on_a_small_phone_spills_nothing(self):
        with self.saving_artifacts():
            self.open("/privacy", (320, 640))
            self.assert_fits_a_phone_at_double_text_size("/privacy footer")
            for (link, _, _), name in zip(self.boxes(), self.LINKS, strict=True):
                with self.subTest(link=name):
                    self.assertGreaterEqual(link["height"], 44)
                    self.assertLessEqual(link["x"] + link["width"], 320)


class ContentAndContact576Test(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """Spec #576 (the #577 mockup, the owner's A each time): the county centres' numbers dial
    (#578), a chapter ends with the next one (#579), and 複製信箱 is beside the contact address
    (#580). Here the layout and the press in a real browser; what the pages say is in the page
    tests, the button's every state in copy-link.test.js."""

    ADDRESS = "hearwellweb@gmail.com"
    BOXES = """els => els.map(el => {
        const b = el.getBoundingClientRect();
        return [b.top, b.bottom, b.width];
    })"""

    def setUp(self):
        # Email left blank: the account page then says where to write, with its own button.
        self.user = consented_user(username="content_contact_e2e", password="Fake-pass-2468")
        self.sign_in(self.user)

    def centre_numbers(self):
        self.main().locator("summary").filter(has_text="看各縣市輔具中心電話").click()
        numbers = self.main().locator(".centre-list a[href^='tel:']")
        expect(numbers).to_have_count(56)
        return numbers

    def copy_button(self, within):
        return within.get_by_role("button", name="複製信箱")

    # #578 (acceptance 7, 9, 10): each number 44px tall to tap and clear of the next, named by
    # its centre, with a focus ring under the keyboard.
    def test_centre_numbers_are_tall_enough_to_tap_and_apart(self):
        with self.saving_artifacts():
            self.open("/guide/form-9", self.PHONE, signed_in=False)
            numbers = self.centre_numbers()
            boxes = numbers.evaluate_all(self.BOXES)
            for index, (top, bottom, width) in enumerate(boxes):
                self.assertGreaterEqual(bottom - top, 44, index)
                self.assertGreaterEqual(width, 44, index)
            for (_, bottom, _), (next_top, _, _) in pairwise(boxes):
                self.assertLessEqual(bottom, next_top + 0.5)
            first = numbers.first
            expect(first).to_have_accessible_name("撥打基隆市輔具資源中心 (02)2469-6966")
            expect(first).to_have_attribute("href", "tel:+886224696966")
            expect(first.locator("svg")).to_be_visible()
            # Its extension is beside it, outside the link.
            expect(first.locator("xpath=..")).to_have_text(re.compile(r"\(02\)2469-6966\s*轉 211"))
            # From the list's source link, the Tab key lands on the first number.
            self.main().get_by_role("link", name="輔具資源入口網").first.focus()
            self.page.keyboard.press("Tab")
            expect(first).to_be_focused()
            self.assertNotEqual(self.style(first, "outlineStyle"), "none")

    # #578 (acceptance 8): nothing is cut off or scrolls sideways on a small phone, at the
    # usual text size or doubled.
    def test_centre_list_fits_small_phones_and_double_text(self):
        with self.saving_artifacts():
            for width in (320, 390):
                with self.subTest(width=width):
                    self.open("/guide/form-9", (width, 844), signed_in=False)
                    numbers = self.centre_numbers()
                    scroll_width = self.page.evaluate("document.documentElement.scrollWidth")
                    self.assertLessEqual(scroll_width, width)
                    self.assert_fits_a_phone_at_double_text_size("/guide/form-9 centres", width)
                    rights = numbers.evaluate_all(
                        "els => els.map(el => el.getBoundingClientRect().right)"
                    )
                    self.assertLessEqual(max(rights), width)
                    expect(self.main().get_by_text("轉 2000～2020")).to_be_visible()  # noqa: RUF001

    # #579 (acceptance 11, 17, 18): the row is named 下一章 and the chapter, tall enough to tap,
    # and leads there; the last chapter has none.
    def test_next_chapter_row_leads_on_and_fits(self):
        with self.saving_artifacts():
            self.open("/guide/assessment", self.PHONE, signed_in=False)
            # #760: signed out the 補助站 are folded, so 九號表 is passed by, as the route does.
            row = self.main().get_by_role("link", name="下一章 去找聽力師之前", exact=True)
            self.assertGreaterEqual(row.bounding_box()["height"], 44)
            back = self.main().get_by_role("link", name="回到助聽器選配與補助").last
            self.assertLess(row.bounding_box()["y"], back.bounding_box()["y"])
            self.assert_fits_a_phone_at_double_text_size("/guide/assessment next chapter", 390)
            self.double_text(False)
            row.click()
            expect(self.main().get_by_role("heading", level=1)).to_have_text("去找聽力師之前")
            self.open("/guide/form-25", self.PHONE, signed_in=False)
            expect(self.main().get_by_role("link", name=re.compile("^下一章"))).to_have_count(0)

    # #580 (acceptance 19, 21, 25): on a phone the button is under the address, at least 44px
    # each way and in 18px words; a press copies the address and turns it green for 2 seconds.
    def test_footer_button_copies_the_address_on_a_phone(self):
        with self.saving_artifacts():
            for width in (320, 390):
                with self.subTest(width=width):
                    self.open("/privacy", (width, 844), signed_in=False)
                    footer = self.page.locator(".site-footer")
                    address = footer.get_by_role("link", name=self.ADDRESS)
                    expect(address).to_have_attribute("href", f"mailto:{self.ADDRESS}")
                    button = self.copy_button(footer)
                    box = button.bounding_box()
                    self.assertGreaterEqual(box["height"], 44)
                    self.assertGreaterEqual(box["width"], 44)
                    self.assertGreaterEqual(self.font_size(button), 18)
                    self.assertLessEqual(box["x"] + box["width"], width)
                    below = address.bounding_box()
                    self.assertGreaterEqual(box["y"], below["y"] + below["height"] - 0.5)
                    self.assertLessEqual(
                        self.page.evaluate("document.documentElement.scrollWidth"), width
                    )
            button.click()
            copied = footer.get_by_role("button", name="已複製")
            expect(copied).to_have_css("background-color", CopyPasswordRegisterFeedbackTest.GREEN)
            expect(copied.locator("svg")).to_be_visible()
            self.assertEqual(self.page.evaluate("navigator.clipboard.readText()"), self.ADDRESS)
            status = footer.locator("[data-copy-status]")
            expect(status).to_have_text("已複製")
            self.assertLessEqual(status.bounding_box()["width"], 1)
            expect(self.copy_button(footer)).to_be_visible(timeout=3000)
            expect(self.copy_button(footer).locator("svg")).to_be_visible()

    def test_footer_button_is_beside_the_address_on_a_computer(self):
        with self.saving_artifacts():
            self.open("/privacy", self.DESKTOP, signed_in=False)
            footer = self.page.locator(".site-footer")
            address = footer.get_by_role("link", name=self.ADDRESS).bounding_box()
            button = self.copy_button(footer).bounding_box()
            self.assertGreaterEqual(button["x"], address["x"] + address["width"])
            self.assertLess(button["y"], address["y"] + address["height"])
            self.assertGreater(button["y"] + button["height"], address["y"])

    def test_footer_fits_a_small_phone_at_double_text_size_with_the_button(self):
        with self.saving_artifacts():
            self.open("/privacy", (320, 640), signed_in=False)
            self.assert_fits_a_phone_at_double_text_size("/privacy footer with 複製信箱")
            box = self.copy_button(self.page.locator(".site-footer")).bounding_box()
            self.assertGreaterEqual(box["height"], 44)
            self.assertLessEqual(box["x"] + box["width"], 320)

    # #580 (acceptance 20, 22): the account page's own button, under its sentence; pressing it
    # leaves the footer's as it was.
    def test_account_page_button_copies_and_leaves_the_footer_one_alone(self):
        with self.saving_artifacts():
            self.open("/account", self.PHONE)
            sentence = self.main().get_by_text("要修改請寫信到")
            button = self.copy_button(self.main())
            self.assertGreaterEqual(
                button.bounding_box()["y"],
                sentence.bounding_box()["y"] + sentence.bounding_box()["height"] - 0.5,
            )
            self.assertGreaterEqual(button.bounding_box()["height"], 44)
            footer = self.page.locator(".site-footer")
            button.click()
            expect(self.main().get_by_role("button", name="已複製")).to_be_visible()
            expect(self.copy_button(footer)).to_be_visible()
            expect(footer.get_by_role("button", name="已複製")).to_have_count(0)
            self.assertEqual(self.page.evaluate("navigator.clipboard.readText()"), self.ADDRESS)


class AnswerHeadFirstScreenTest(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """Readability batch 1 (docs/planning/redesign/mockup-readability-batch1.html, the owner's A):
    the answer page's title, count and guest line above the first screen only; after it each
    question has just the progress above it. The title stays for screen readers."""

    fixtures = ("questions_fixture.json",)

    def setUp(self):
        call_command("seed_questionnaires", verbosity=0)

    def head(self):
        main = self.main()
        return (
            main.get_by_role("heading", level=1, name="聽力對生活的影響"),
            main.locator(".answer-meta"),
            main.locator(".answer-guest-line"),
        )

    def assert_head_shown(self):
        title, meta, guest = self.head()
        for part in (title, meta, guest):
            expect(part).to_be_visible()
            self.assertGreater(part.bounding_box()["height"], 10)

    def assert_head_folded(self):
        title, meta, guest = self.head()
        # Still there for screen readers, one pixel on screen: the bird with the title in its
        # bubble (#749).
        expect(title).to_have_count(1)
        for part in (self.main().locator(".bird-dialogue"), meta):
            self.assertLessEqual(part.bounding_box()["height"], 1)
        expect(guest).to_be_hidden()

    def legend_top(self):
        return self.main().locator(".answer-app legend").bounding_box()["y"]

    def test_a_guest_sees_the_head_on_the_first_screen_only(self):
        with self.saving_artifacts():
            self.open("/questionnaire_list", signed_in=False)
            self.main().get_by_label("65 歲以上", exact=True).check()
            self.main().get_by_role("button", name="下一步").click()
            expect(self.main().get_by_role("group")).to_contain_text("有沒有戴助聽器")
            self.assert_head_shown()
            first_top = self.legend_top()
            self.answer("沒戴")
            self.next()
            expect(self.main().get_by_role("group")).to_contain_text("第 1 題，共 10 題")
            self.assert_head_folded()
            # The question moves up by what the head took.
            self.assertLess(self.legend_top(), first_top - 80)
            self.answer("常常", number=1)
            self.next()
            self.assert_head_folded()
            # Back on the first screen, the head is back.
            self.main().get_by_role("button", name="上一題").click()
            self.main().get_by_role("button", name="上一題").click()
            expect(self.main().get_by_role("group")).to_contain_text("有沒有戴助聽器")
            self.assert_head_shown()

    def test_every_questionnaire_folds_its_head_after_the_first_screen(self):
        # Six answer pages share screening.html; SADL and IOI-HA start on question 1.
        self.sign_in(consented_user(username="answer_head_all", birth_year=1950))
        with self.saving_artifacts():
            for code in ("hhie-s", "hhia-s", "ssq12-tw", "ioi-ha", "sadl", "thi"):
                with self.subTest(code=code):
                    questionnaire = Questionnaire.objects.get(code=code)
                    self.open(f"/questionnaire/{questionnaire.pk}")
                    expect(self.page.locator("html.answer-loading")).to_have_count(0)
                    title = self.main().get_by_role("heading", level=1)
                    expect(title).to_be_visible()
                    self.assertGreater(title.bounding_box()["height"], 10)
                    self.main().locator(".answer-app").get_by_role("radio").first.check()
                    self.next()
                    # #749: the bird folds with the title in its bubble.
                    bird = self.main().locator(".bird-dialogue")
                    expect(bird).to_have_class(re.compile(r"\bvisually-hidden\b"))
                    self.assertLessEqual(bird.bounding_box()["height"], 1)

    def test_without_javascript_the_form_keeps_its_head(self):
        self.sign_in(consented_user(username="answer_head_nojs", birth_year=1950))
        with self.saving_artifacts():
            questionnaire = Questionnaire.objects.get(code="hhie-s")
            self.open(f"/questionnaire/{questionnaire.pk}", java_script_enabled=False)
            title = self.main().get_by_role("heading", level=1, name="聽力對生活的影響")
            expect(title).to_be_visible()
            self.assertGreater(title.bounding_box()["height"], 10)


class NextScreeningTileTest(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """Readability batch 1 (docs/planning/redesign/mockup-readability-batch1.html, the owner's B):
    the home page's 離下次篩檢 tile, the days left big on one line, the day small under them;
    since #751 (the canvas's ProHome) the days under the countdown semicircle."""

    fixtures = ("questions_fixture.json",)

    def setUp(self):
        call_command("seed_questionnaires", verbosity=0)
        self.sign_in(consented_user(username="next_tile_e2e", birth_year=1950))
        record = submission_with_answers(
            self.user, "hhie-s", [0] * QUESTION_COUNT, wearing_hearing_aid=False
        )
        Submission.objects.filter(pk=record.pk).update(
            created_at=timezone.now() - timedelta(days=10)
        )

    def tile(self):
        return self.main().locator(".journey-tile-info")

    def assert_one_line(self, locator):
        # By height: 天 is smaller than the number and sits lower, which a line count by each
        # character's top would take for a second line.
        self.assertLess(locator.bounding_box()["height"], self.font_size(locator) * 1.6)

    def test_the_days_left_stay_on_one_line_on_small_phones(self):
        with self.saving_artifacts():
            for width in (320, 390):
                with self.subTest(width=width):
                    self.open("/", (width, 844))
                    expect(self.tile()).to_contain_text("離下次篩檢")
                    days = self.tile().locator(".countdown-gauge-number")
                    self.assert_one_line(days)
                    self.assertRegex(days.inner_text(), r"^\d+$")
                    self.assert_one_line(self.tile().locator(".journey-tile-small"))

    def test_double_text_size_spills_nothing(self):
        with self.saving_artifacts():
            self.open("/", (320, 640))
            self.assert_fits_a_phone_at_double_text_size("/ 離下次篩檢")
            self.assert_one_line(self.tile().locator(".countdown-gauge-number"))


class TalkTipsSideBySideTest(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """Readability batch 2 (docs/planning/redesign/mockup-readability-batch2.html, the owner's A):
    怎麼跟他說話's nine tips each with its drawing 96px wide at the left and its words at the right;
    at large text sizes the drawing goes back over the words."""

    def tips(self):
        tips = self.main().locator("ul.tips > li")
        expect(tips).to_have_count(9)
        return tips.all()

    @staticmethod
    def plain_stroke(tip):
        # A line that is not .thin, .thick or a .dot has the plain width.
        return tip.locator("svg.care-drawing").evaluate(
            "svg => getComputedStyle(svg.querySelector("
            "':scope > :not(.thin):not(.thick):not(.dot)')).strokeWidth"
        )

    def test_on_a_phone_each_drawing_is_at_the_left_of_its_words(self):
        with self.saving_artifacts():
            for width in (320, 390):
                with self.subTest(width=width):
                    self.open("/family/talk", (width, 844), signed_in=False)
                    for tip in self.tips():
                        drawing = tip.locator("svg.care-drawing").bounding_box()
                        point = tip.locator("strong").bounding_box()
                        with self.subTest(tip=tip.locator("strong").inner_text()):
                            self.assertAlmostEqual(drawing["width"], 99, delta=2)
                            self.assertLessEqual(drawing["y"] + drawing["height"], point["y"] + 1)

    def test_double_text_size_puts_the_drawing_back_over_the_words(self):
        with self.saving_artifacts():
            self.open("/family/talk", (320, 640), signed_in=False)
            self.assert_fits_a_phone_at_double_text_size("/family/talk")
            for tip in self.tips():
                drawing = tip.locator("svg.care-drawing").bounding_box()
                point = tip.locator("strong").bounding_box()
                with self.subTest(tip=tip.locator("strong").inner_text()):
                    self.assertLessEqual(drawing["y"] + drawing["height"], point["y"] + 1)
                    self.assertIn(self.plain_stroke(tip), ("1.8px", "2.4px"))


class TypeSizesT357Test(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """#357 (spec #354): text a reader needs is at least 1rem, and the site-wide small styles."""

    fixtures = ("questions_fixture.json",)
    HEADING = WhiteCardRuleTest.HEADING
    WHITE = WhiteCardRuleTest.WHITE
    REM = 18  # the site's 112.5% root

    # The white card rule's page-making helpers, borrowed rather than inherited so its own tests
    # do not run twice.
    open = WhiteCardRuleTest.open
    visit = WhiteCardRuleTest.visit
    answered = WhiteCardRuleTest.answered
    result = WhiteCardRuleTest.result
    ioi_ha = WhiteCardRuleTest.ioi_ha
    ioi_ha_result = WhiteCardRuleTest.ioi_ha_result
    audiogram = WhiteCardRuleTest.audiogram
    report = WhiteCardRuleTest.report
    shared_report = WhiteCardRuleTest.shared_report
    guide_with_records = WhiteCardRuleTest.guide_with_records
    answered_chapter = WhiteCardRuleTest.answered_chapter
    trend_records = WhiteCardRuleTest.trend_records
    answering = WhiteCardRuleTest.answering

    def setUp(self):
        call_command("seed_questionnaires", verbosity=0)
        self.sign_in(consented_user(username="type_sizes_e2e"))

    def two_audiograms(self):
        """The audiogram comparison, which needs two audiograms."""
        self.audiogram()
        Audiogram.objects.create(user=self.user, tested_on=date(2026, 10, 20))
        return "/audiograms/compare"

    def notice_halfway(self):
        """Form 9's chapter with the notice received and its ears not yet answered, so what is
        kept shows above the question (#777; #779: no longer on the route)."""
        self.answered_chapter()
        AidAndSubsidy.objects.filter(user=self.user).update(form_9_done=True, notice_received=True)
        return "/guide/form-9"

    # Acceptance 2: the score bar's ends, IOI-HA's scale ends and the guide's meter label are
    # 1rem; on a narrow phone both ends stay whole under the bar (its level line went in
    # readability batch 3).
    def test_labels_needed_to_read_a_chart_are_1rem(self):
        cases = (
            (
                "result's ruler",
                True,
                lambda test: test.result("hhie-s", 4),
                (".score-ruler-names > span",),
            ),
            ("IOI-HA result", True, lambda test: test.ioi_ha_result(), (".ioi-scale-ends > span",)),
            ("guide's meter", True, lambda test: test.guide_with_records(), (".meter-scale",)),
        )
        for name, signed_in, path, selectors in cases:
            with self.subTest(page=name):
                self.visit(signed_in, path, width=320)
                if name == "IOI-HA result":  # #461: behind 看完整說明
                    self.main().locator(".result-details > summary").click()
                if name == "guide's meter":  # #780: behind 看聽力圖數值與計算公式
                    open_audiogram_numbers(self.page)
                for selector in selectors:
                    labels = self.main().locator(selector)
                    expect(labels.first).to_be_visible()
                    for label in labels.all():
                        self.assertEqual(self.font_size(label), self.REM, selector)
                if ".score-ruler-names > span" in selectors:
                    bar = self.main().locator(".score-ruler").bounding_box()
                    ends = self.main().locator(".score-ruler-names > span")
                    expect(ends).to_have_text(["極輕微", "輕到中度", "顯著"])
                    first, last = ends.first.bounding_box(), ends.last.bounding_box()
                    self.assertGreaterEqual(first["x"], bar["x"] - 0.5)
                    self.assertLessEqual(last["x"] + last["width"], bar["x"] + bar["width"] + 0.5)
                    self.assertLessEqual(bar["x"] + bar["width"], 320)

    # Acceptance 3: the footer, the report's and the family's copy's two reminders (the
    # audiogram's under it), form help and a stop's kept answer are at least 1rem;
    # so is the audiogram comparison's line legend, needed to read the chart (owner, #357).
    def test_text_to_read_is_at_least_1rem(self):
        audiogram_reminder = "#report-audiogram > p:last-child"
        cases = (
            ("footer", False, "/", ".site-footer p"),
            ("form help", False, "/register", ".field-help"),
            (
                "report",
                True,
                lambda test: test.report(),
                f".report-disclaimer, {audiogram_reminder}",
            ),
            (
                "family's report",
                False,
                lambda test: test.shared_report(),
                f".report-disclaimer, {audiogram_reminder}",
            ),
            (
                "audiogram comparison's legend",
                True,
                lambda test: test.two_audiograms(),
                ".compare-legend",
            ),
            ("notice's kept answer", True, lambda test: test.notice_halfway(), ".route-answer"),
        )
        for name, signed_in, path, selector in cases:
            with self.subTest(page=name):
                self.visit(signed_in, path, width=390)
                texts = self.page.locator(selector)
                expect(texts.first).to_be_attached()
                if name.endswith("report"):
                    expect(texts).to_have_count(2)
                    expect(texts.first).to_contain_text("不能取代聽力師的判讀")
                    expect(texts.last).to_contain_text("不是醫療診斷")
                for text in texts.all():
                    self.assertGreaterEqual(self.font_size(text), self.REM, selector)

    # Acceptance 4: a form's question (legend) is in the heading colour.
    def test_every_form_question_is_in_the_heading_colour(self):
        cases = (
            ("wizard", "/questionnaire_list?wizard=1"),
            ("answer page", lambda test: test.answering("hhie-s")),
            ("guide chapter question", "/guide/assessment"),
            ("new audiogram", "/audiograms/new"),
        )
        for name, path in cases:
            with self.subTest(page=name):
                self.visit(True, path, width=390)
                if name == "new audiogram":
                    # The symbols' groups, in the typed-numbers fold of 標右耳.
                    audiogram_step(self.page, self.live_server_url, 2)
                    self.main().get_by_text("用數值輸入（鍵盤或螢幕閱讀器）").click()
                legends = self.main().locator("legend:not(.visually-hidden)")
                expect(legends.first).to_be_visible()
                for legend in legends.all():
                    self.assertEqual(self.style(legend, "color"), self.HEADING)

    # Acceptance 5: on a 390 phone the page title is at least 4px above the section title
    # 我的帳號.
    def test_page_title_stands_above_section_titles_on_a_phone(self):
        self.visit(True, "/account", width=390)
        with self.saving_artifacts():
            title = self.font_size(self.main().get_by_role("heading", level=1, name="帳號設定"))
            section = self.font_size(self.main().get_by_role("heading", level=2, name="我的帳號"))
            # Account page uses visually-hidden h1 + section titles at 22px+.
            self.assertGreaterEqual(title, 21.9)
            self.assertGreaterEqual(section, 21.9)

    # Acceptance 6 (#357) was the blue summary box's straight left line; ADR 0043 replaced it.
    # P3 (ADR 0043): the questionnaire guide and the continue notice are 提示框: pale grey with
    # all four corners rounded and no line down their left side. (#465: 我的紀錄's summary boxes
    # became the L1 score block and the 配戴狀態比較 fold.)
    def test_summary_boxes_and_notices_are_grey_hint_boxes(self):
        self.visit(True, "/questionnaire_list?wizard=1&from=consent", width=390)
        self.main().evaluate(
            "main => { const p = document.createElement('p'); p.className = 'continue-notice';"
            " p.textContent = '接著答'; main.prepend(p); }"
        )
        for selector in (".questionnaire-guide", ".continue-notice"):
            self.assert_grey_hint_box(self.main().locator(selector), selector)

    def assert_grey_hint_box(self, box, name):
        with self.subTest(box=name):
            expect(box).to_be_visible()
            self.assertEqual(self.style(box, "backgroundColor"), "rgb(245, 245, 247)")
            self.assertEqual(self.style(box, "borderLeftWidth"), "0px")
            for corner in ("TopLeft", "BottomLeft", "TopRight"):
                self.assertEqual(self.style(box, f"border{corner}Radius"), "10.9998px")


class AudiogramPagesT365Test(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """#365 (spec #354): the delete page's title and preview on a phone, and the compare page's
    line samples in the chosen ear's colours."""

    # The chart's colours (AudiogramChart.jsx): each ear's own, lighter (>= 3:1) for the older one.
    LINE_COLOURS = (
        (("right", False), "rgb(192, 57, 43)"),
        (("right", True), "rgb(204, 95, 86)"),
        (("left", False), "rgb(31, 78, 140)"),
        (("left", True), "rgb(89, 128, 181)"),
    )

    def setUp(self):
        self.sign_in(consented_user(username="audiogram_pages_e2e"))

    def audiogram(self, tested_on, db):
        audiogram = Audiogram.objects.create(user=self.user, tested_on=tested_on)
        AudiogramPoint.objects.bulk_create(
            AudiogramPoint(audiogram=audiogram, ear=ear, conduction="air", frequency=f, db=db)
            for ear in ("right", "left")
            for f in (500, 1000, 2000, 4000)
        )
        return audiogram

    def assert_word_on_one_line(self):
        word = self.main().get_by_role("heading", level=1).locator("span", has_text="聽力圖")
        self.assertEqual(len(self.lines(word)), 1)

    # Acceptance 5: on a 390 phone the title keeps 聽力圖 whole and the audiogram shows under it;
    # at 200% text on 320 it still does, without widening the page.
    def test_delete_page_keeps_the_word_whole_and_shows_the_audiogram(self):
        audiogram = self.audiogram(date(2026, 9, 1), 40)
        with self.saving_artifacts():
            self.open(f"/audiograms/{audiogram.pk}/delete", self.PHONE)
            title = self.main().get_by_role("heading", level=1)
            expect(title).to_have_text("確定要刪除 2026/09/01 的聽力圖嗎？")
            self.assert_word_on_one_line()
            thumbnail = self.main().locator(".audiogram-thumbnail")
            expect(thumbnail).to_be_visible()
            badges = self.main().locator(".level-badge")
            expect(badges).to_have_count(2)
            self.assertLess(
                title.bounding_box()["y"], thumbnail.bounding_box()["y"], "thumbnail under title"
            )
            self.open(f"/audiograms/{audiogram.pk}/delete", (320, 640))
            self.assert_fits_a_phone_at_double_text_size("delete audiogram")
            self.assert_word_on_one_line()
            # Wider than a phone the title's date has room even at 200%: it needs no breaking
            # (site.css breaks a page title anywhere on a phone only), here or when editing. The
            # title alone: at this width and size the tab bar's 了解 already runs past the edge.
            for path in (f"/audiograms/{audiogram.pk}/delete", f"/audiograms/{audiogram.pk}/edit"):
                with self.subTest(path=path, width=768):
                    self.open(path, (768, 900))
                    self.double_text()
                    title = self.main().get_by_role("heading", level=1)
                    self.assertLessEqual(
                        title.evaluate("h1 => h1.scrollWidth - h1.clientWidth"), 0, path
                    )

    # Acceptance 4: 舊 and 新 each have their line sample in the chosen ear's colour, and the
    # legend stays under the chart.
    def test_compare_line_samples_follow_the_chosen_ear(self):
        old = self.audiogram(date(2026, 1, 10), 30)
        new = self.audiogram(date(2026, 9, 10), 40)
        with self.saving_artifacts():
            for ear in ("right", "left"):
                with self.subTest(ear=ear):
                    self.open(f"/audiograms/compare?a={new.pk}&b={old.pk}&ear={ear}", self.PHONE)
                    for label, is_old in (("舊", True), ("新", False)):
                        row = self.main().locator("summary", has_text=label)
                        line = row.locator("svg.compare-line")
                        expect(line).to_be_visible()
                        stroke = line.evaluate("svg => getComputedStyle(svg).stroke")
                        self.assertEqual(stroke, dict(self.LINE_COLOURS)[(ear, is_old)], label)
                        # Right after the word.
                        word = row.locator(".compare-pick-label").bounding_box()
                        self.assertGreater(line.bounding_box()["x"], word["x"] + word["width"] - 1)
                    plot = self.page.locator(".audiogram-plot svg")
                    plot.wait_for()
                    legend = self.main().locator(".compare-legend")
                    self.assertGreaterEqual(
                        legend.bounding_box()["y"],
                        plot.bounding_box()["y"] + plot.bounding_box()["height"],
                    )


class MyRecordsT364Test(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """#364 (spec #354): 我的紀錄's questionnaire tabs, as laid out in the browser."""

    fixtures = ("questions_fixture.json",)

    # The white card rule's page-making helpers, borrowed rather than inherited so its own tests
    # do not run twice.
    open = WhiteCardRuleTest.open
    visit = WhiteCardRuleTest.visit
    answered = WhiteCardRuleTest.answered
    ioi_ha = WhiteCardRuleTest.ioi_ha
    ioi_ha_records = WhiteCardRuleTest.ioi_ha_records
    assert_fits_uncut = WhiteCardRuleTest.assert_fits_uncut
    CUT_OFF = WhiteCardRuleTest.CUT_OFF

    def setUp(self):
        call_command("seed_questionnaires", verbosity=0)
        self.sign_in(consented_user(username="my_records_e2e"))

    def hhia_s_records(self):
        self.answered("hhia-s", 2)
        self.answered("hhia-s", 4)
        return "/my_hearing?questionnaire=hhia-s"

    # Acceptance 4, #465 (the #464 mockup 1A): HHIA-S, with no trend chart, says 和上一次比 in
    # the same score block as HHIE-S, in its level's pale colour; at 200% text on the smallest
    # phone nothing is cut.
    def test_hhia_s_since_last_is_a_summary_box(self):
        with self.saving_artifacts():
            self.visit(True, lambda test: test.hhia_s_records(), width=390)
            block = self.main().locator(".records-score")
            expect(block.locator("#since-last .change-label")).to_have_text("比上次多 20 分")
            self.assertNotEqual(self.style(block, "backgroundColor"), WhiteCardRuleTest.WHITE)
            self.assertEqual(self.style(block, "borderLeftWidth"), "0px")
            self.visit(True, "/my_hearing?questionnaire=hhia-s", width=320)
            self.assert_fits_uncut("HHIA-S 和上一次比")

    # Acceptance 5 (ADR 0022): the white frame holds only the chart and legend, the text above
    # it on the page; the chart keeps its width, so its crop stays the same.
    def test_ioi_ha_frame_holds_only_the_chart(self):
        with self.saving_artifacts():
            self.visit(True, lambda test: test.ioi_ha_records(), width=390)
            section = self.page.get_by_role("region", name="IOI-HA 各題與常模")
            frame = section.locator(".ioi-chart")
            self.assertEqual(self.style(frame, "backgroundColor"), WhiteCardRuleTest.WHITE)
            top = frame.bounding_box()["y"]
            for text in ("IOI-HA 各題與常模", "最近一次（", "常模組別：", "7 題都是分數越高"):
                with self.subTest(text):
                    above = section.get_by_text(text).first.bounding_box()
                    self.assertLessEqual(above["y"] + above["height"], top)
            expect(frame.locator(".ioi-columns")).to_be_visible()
            expect(frame.locator(".trend-legend")).to_be_visible()
            columns = frame.locator(".ioi-columns").bounding_box()
            content = section.bounding_box()
            self.assertEqual(columns["x"], content["x"])
            self.assertEqual(columns["width"], content["width"])


class HomeConsentT360Test(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """#360 (spec #354): the first-visit home's title and steps, and the consent page's banner and
    buttons."""

    fixtures = ("questions_fixture.json",)
    HEADING = WhiteCardRuleTest.HEADING

    # The white card rule's page-making helpers, borrowed rather than inherited so its own tests
    # do not run twice.
    open = WhiteCardRuleTest.open
    visit = WhiteCardRuleTest.visit
    undecided = WhiteCardRuleTest.undecided

    def setUp(self):
        self.sign_in(consented_user(username="home_consent_e2e"))

    # Acceptance 1: the title is bold in the heading colour. #471 (mockup #458 ⑪): the visitor's
    # home is the 空狀態首頁, its title a page title like every other page's (T1), and its
    # four step cards went.
    def test_first_visit_title_is_a_page_title(self):
        for width in (390, 1024):
            with self.subTest(width=width), self.saving_artifacts():
                # Spec #655 (#673): a signed-in user's 空狀態首頁; a visitor's has two doors.
                self.visit(True, "/", width=width)
                title = self.main().get_by_role("heading", level=1, name="從一份問卷開始")
                size = float(self.style(title, "fontSize").removesuffix("px"))
                self.assertGreaterEqual(size, 21.9)
                self.assertIn(self.style(title, "fontWeight"), ("600", "700"))
                self.assertEqual(self.style(title, "color"), self.HEADING)

    # Acceptance 5 and 6: on a 390 phone 我同意，開始篩檢 is on top, on one line, and each button
    # fills the row; on a desktop they stay side by side. The title and step sit on top; what
    # follows is flat on the page. #471 (mockup #470 D1 B): no blue banner round them.
    def test_consent_title_and_buttons(self):
        for width in (390, 1024):
            with self.subTest(width=width), self.saving_artifacts():
                self.visit(True, lambda test: test.undecided(), width=width)
                expect(self.main().locator(".auth-hero")).to_have_count(0)
                title = self.main().get_by_role(
                    "heading", level=1, name="使用之前，請先看看這些說明"
                )
                step = self.main().get_by_text("第 2 步／共 2 步：同意隱私權")
                intro = self.main().get_by_text("聽伴會保存您的篩檢作答")
                self.assertLess(title.bounding_box()["y"], step.bounding_box()["y"])
                self.assertLess(step.bounding_box()["y"], intro.bounding_box()["y"])
                self.assertEqual(self.style(intro, "backgroundColor"), "rgba(0, 0, 0, 0)")
                agree = self.main().get_by_role("button", name="我同意，開始篩檢", exact=True)
                decline = self.main().get_by_role("button", name="不同意", exact=True)
                yes, no = agree.bounding_box(), decline.bounding_box()
                if width == 390:
                    row = self.main().locator("form").bounding_box()
                    self.assertLessEqual(yes["y"] + yes["height"], no["y"])
                    for box in (yes, no):
                        self.assertAlmostEqual(box["x"], row["x"], delta=1)
                        self.assertAlmostEqual(box["width"], row["width"], delta=1)
                    self.assertEqual(len(self.lines(agree)), 1)
                else:
                    self.assertAlmostEqual(yes["y"], no["y"], delta=1)
                    self.assertLess(yes["x"] + yes["width"], no["x"])


class ChooserAndAnsweringT362Test(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """#362 (spec #354, 選問卷與作答): the wizard's choices one per row, the sources under the
    answers so a phone's first screen holds the question, and IOI-HA's room under its intro."""

    fixtures = ("questions_fixture.json",)

    def setUp(self):
        call_command("seed_questionnaires", verbosity=0)
        self.sign_in(consented_user(username="chooser_e2e", password="Fake-pass-2468"))

    def answer_page(self, code):
        self.open(f"/questionnaire/{Questionnaire.objects.get(code=code).pk}")

    # Acceptance 1: each of the wizard's answers is a row of its own, as wide as the question, so
    # a tap anywhere on the row chooses it.
    def test_wizard_choices_are_one_full_row_each(self):
        with self.saving_artifacts():
            for params in ("wizard=1", "concern=life_impact"):
                with self.subTest(params=params):
                    self.open(f"/questionnaire_list?{params}")
                    group = self.main().locator("form div.choice-group")
                    labels = group.locator("label")
                    self.assertGreater(labels.count(), 1)
                    row = group.bounding_box()
                    boxes = [label.bounding_box() for label in labels.all()]
                    for above, below in pairwise(boxes):
                        self.assertGreaterEqual(below["y"], above["y"] + above["height"])
                    for box in boxes:
                        self.assertAlmostEqual(box["x"], row["x"], delta=1)
                        self.assertAlmostEqual(box["width"], row["width"], delta=1)
                    # The row's far right, away from the words, still chooses the answer.
                    last = labels.last
                    last.click(position={"x": boxes[-1]["width"] - 4, "y": boxes[-1]["height"] / 2})
                    expect(last.get_by_role("radio")).to_be_checked()

    # Acceptance 6: on a 390 phone the wearing question and both its answers are in the first
    # window; the source (and SSQ12's 怎麼計分 sentence) sits under the answers at its old size,
    # since #463 in the intro folded under the buttons (no tab bar while answering).
    def test_hhia_s_and_ssq12_question_on_the_first_screen_sources_below(self):
        moved = {
            "hhia-s": ("題目中譯來源",),
            "ssq12-tw": ("十二題都有分數才計算整體平均", "來源：婦聯聽覺健康基金會"),
        }
        with self.saving_artifacts():
            for code, texts in moved.items():
                with self.subTest(code=code):
                    self.answer_page(code)
                    app = self.main().locator(".answer-app")
                    group = app.get_by_role("group", name="這次填答時，您有沒有戴助聽器？")
                    expect(group).to_be_visible()
                    # The question and both answers in the first window.
                    for name in ("沒戴", "有戴"):
                        choice = group.locator("label").filter(has_text=name).bounding_box()
                        self.assertLessEqual(choice["y"] + choice["height"], self.PHONE[1], name)
                    buttons = app.locator(".answer-nav").bounding_box()
                    for text in texts:
                        expect(app.get_by_text(text)).to_have_count(0)
                    app.get_by_role("button", name="這份問卷在問什麼？").click()
                    for text in texts:
                        line = app.get_by_text(text)
                        expect(line).to_have_count(1)
                        self.assertGreater(line.bounding_box()["y"], buttons["y"])
                    source = app.locator(".q-intro-source")
                    self.assertEqual(
                        source.evaluate("e => getComputedStyle(e).fontSize"),
                        f"{0.875 * self.rem()}px",
                    )
                    if code == "ssq12-tw":
                        scoring = app.get_by_text(texts[0])
                        self.assertEqual(
                            scoring.evaluate("e => getComputedStyle(e).fontSize"), f"{self.rem()}px"
                        )

    # Acceptance 7: IOI-HA's first page had room between its intro and item 1, and no line.
    # #463 (the #462 mockup) put the norm basis there in a grey 提示框; ADR 0085 (the owner's
    # 2026-11-27 walkthrough) took it out, so item 1 opens the page, the intro folded below.
    def test_ioi_ha_first_page_opens_on_item_1(self):
        with self.saving_artifacts():
            self.answer_page("ioi-ha")
            app = self.main().locator(".answer-app")
            fieldset = app.locator("fieldset")
            expect(fieldset).to_contain_text("第 1 題，共 7 題")
            expect(app.locator(".answer-norm")).to_have_count(0)
            expect(app.locator("> fieldset").first).to_contain_text("第 1 題，共 7 題")
            self.assertEqual(fieldset.evaluate("e => getComputedStyle(e).borderTopWidth"), "0px")


def assert_address_only_without_javascript(test, path, button, url_end):
    """Spec #741 (the owner at acceptance, 2026-11-21): on a 320px phone without JavaScript the
    buttons stay hidden, so the address is written out whole, text to select that wraps anywhere
    and fits at 200% text; with JavaScript it is not, and the copy button (no share sheet) is."""
    address = re.compile(rf"^網址：http://\S+{url_end}$")
    for javascript in (False, True):
        with test.subTest(javascript=javascript):
            # LayoutOnAPhone's own open: ReportShareLearnT366Test's sets the script itself.
            LayoutOnAPhone.open(
                test, path, (320, 640), script=test.NO_SHARE_SHEET, java_script_enabled=javascript
            )
            line = test.main().get_by_text(address)
            copy = test.main().get_by_role("button", name=button, exact=True)
            if javascript:
                expect(line).to_have_count(0)
                expect(copy).to_be_visible()
                continue
            expect(line).to_be_visible()
            expect(copy).to_be_hidden()
            test.assertEqual(test.style(line, "userSelect"), "auto")
            test.assertEqual(test.style(line, "overflowWrap"), "anywhere")
            test.assert_fits_a_phone_at_double_text_size(f"{path} without javascript")


class ReportShareLearnT366Test(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """#366 (spec #354, 報告、了解與選配指引): the share page's buttons, the family's cover
    title and 「先看重點」 box, and the 了解 page's card titles."""

    PRIMARY = "rgb(0, 102, 204)"

    def setUp(self):
        self.sign_in(consented_user(username="report_share_e2e", password="Fake-pass-2468"))
        audiogram = Audiogram.objects.create(user=self.user, tested_on=date(2026, 9, 28))
        AudiogramPoint.objects.bulk_create(
            AudiogramPoint(audiogram=audiogram, ear=ear, conduction="air", frequency=f, db=40)
            for ear in ("right", "left")
            for f in (500, 1000, 2000, 4000)
        )
        self.share = ReportShare.objects.create(user=self.user)

    def open(self, path, size, signed_in=True, share_sheet=False):
        script = self.SHARE_SHEET if share_sheet else self.NO_SHARE_SHEET
        super().open(path, size, signed_in, script=script)

    # Acceptance 2: without the share sheet 複製連結 is the solid main button, and 取消分享 sits
    # under a dividing line with 1.25rem on both sides of it.
    def test_copy_is_the_main_button_and_cancel_stands_apart(self):
        self.open("/share", self.DESKTOP)
        with self.saving_artifacts():
            expect(self.main().get_by_role("button", name="再傳一次給家人")).to_be_hidden()
            copy = self.main().get_by_role("button", name="複製連結", exact=True)
            expect(copy).to_be_visible()
            self.assertEqual(self.style(copy, "backgroundColor"), self.PRIMARY)
            self.assertEqual(self.style(copy, "color"), "rgb(255, 255, 255)")
            cancel = self.main().get_by_role("button", name="取消分享", exact=True)
            form = cancel.locator("xpath=ancestor::form")
            self.assertEqual(self.style(form, "borderTopStyle"), "solid")
            line_top = form.bounding_box()["y"]
            line_bottom = line_top + float(self.style(form, "borderTopWidth")[:-2])
            gap = 1.25 * self.rem() - 0.5
            copy_box = copy.bounding_box()
            self.assertGreaterEqual(line_top - (copy_box["y"] + copy_box["height"]), gap)
            self.assertGreaterEqual(cancel.bounding_box()["y"] - line_bottom, gap)

    # Spec #741 (the owner at acceptance, 2026-11-21): with a live link, the address is written
    # out only without JavaScript.
    def test_address_written_out_only_without_javascript(self):
        path = f"/shared/{self.share.token}"
        assert_address_only_without_javascript(self, "/share", "複製連結", path)

    # With the share sheet, 再傳一次給家人 stays the main button and 複製連結 the outline one.
    def test_copy_stays_the_outline_button_beside_the_share_sheet(self):
        self.open("/share", self.DESKTOP, share_sheet=True)
        with self.saving_artifacts():
            share = self.main().get_by_role("button", name="再傳一次給家人")
            self.assertEqual(self.style(share, "backgroundColor"), self.PRIMARY)
            copy = self.main().get_by_role("button", name="複製連結", exact=True)
            self.assertEqual(self.style(copy, "color"), self.PRIMARY)

    # Acceptance 3: on a 390 phone the cover's title takes two even lines, 聽力 whole.
    def test_cover_title_takes_two_even_lines(self):
        self.open(f"/shared/{self.share.token}", self.PHONE, signed_in=False)
        with self.saving_artifacts():
            title = self.main().get_by_role("heading", level=1)
            expect(title).to_have_text("家人分享了一份聽伴聽力報告給您")
            lines = self.lines(title)
            self.assertIn(len(lines), (1, 2), lines)
            self.assertTrue(any("聽力" in words for words, _ in lines), lines)
            if len(lines) == 2:
                widths = sorted(width for _, width in lines)
                self.assertGreaterEqual(widths[0], widths[1] * 0.6, lines)

    # Acceptance 4 framed the family's 「先看重點」 like the owner's 「重點摘要」. #471 (mockup
    # #470 group 3): the summary is for paper and 「先看重點」 is flat on the page, each result a
    # block of its own colour (the audiogram's grey: its ears may differ in level).
    def test_family_highlights_are_flat_with_a_block_each(self):
        with self.saving_artifacts():
            self.open("/report", self.DESKTOP)
            expect(self.main().locator("#report-summary")).to_be_hidden()
            self.open(f"/shared/{self.share.token}/report", self.DESKTOP, signed_in=False)
            highlights = self.main().get_by_role("region", name="先看重點")
            self.assertEqual(self.style(highlights, "backgroundColor"), "rgba(0, 0, 0, 0)")
            self.assertEqual(self.style(highlights, "borderTopWidth"), "0px")
            block = highlights.locator(".family-level")
            self.assertEqual(self.style(block, "backgroundColor"), "rgb(245, 245, 247)")
            self.assertEqual(self.style(block, "borderTopWidth"), "0px")
            self.assertNotEqual(self.style(block, "borderTopLeftRadius"), "0px")

    # Acceptance 5: on a 390 phone no card title on the 了解 page ends with one character
    # alone, and 聽損 stays whole.
    def test_learn_card_titles_end_with_more_than_one_character(self):
        self.open("/learn", self.PHONE, signed_in=False)
        with self.saving_artifacts():
            # #487: the hearing loss simulator is the fourth; #640: 關於聽伴 the fifth.
            titles = self.main().locator(".link-card-title")
            expect(titles).to_have_count(5)
            for title in titles.all():
                lines = self.lines(title)
                with self.subTest(title=lines):
                    self.assertGreater(len(lines[-1][0]), 1)
                    if "聽損" in "".join(words for words, _ in lines):
                        self.assertTrue(any("聽損" in words for words, _ in lines))


class ResultPagesT363Test(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """#363 (spec #354): the result pages' spacing, the optional SSQ12-TW card and SSQ12-TW's
    lowest items, measured in the browser."""

    fixtures = ("questions_fixture.json",)
    REM = 18  # the site's 112.5% root

    # The white card rule's page-making helpers, borrowed as TypeSizesT357Test does.
    open = WhiteCardRuleTest.open
    visit = WhiteCardRuleTest.visit
    answered = WhiteCardRuleTest.answered
    result = WhiteCardRuleTest.result

    def setUp(self):
        call_command("seed_questionnaires", verbosity=0)
        self.sign_in(consented_user(username="result_pages_t363"))

    # Acceptance 2: HHIA-S's limits in small type, outside the folds; since #461 under the list
    # rows, which end at least 0.75rem above it.
    def test_hhia_s_limits_sit_apart_from_the_rows_above(self):
        self.visit(True, lambda test: test.result("hhia-s", 2), width=390)
        with self.saving_artifacts():
            rows = self.main().locator(".result-list").bounding_box()
            note = self.main().locator(".source-note")
            expect(note).to_be_visible()
            gap = note.bounding_box()["y"] - (rows["y"] + rows["height"])
            self.assertGreaterEqual(gap, 0.75 * self.REM - 0.5)
            self.assertEqual(self.font_size(note), 0.875 * self.REM)

    # Acceptance 3: on a 390 phone the SSQ12-TW card has its icon, and 「（SSQ12-TW）」 is on
    # one line, not broken at its hyphen; at 320 the title wraps, where it once broke there.
    def test_optional_ssq12_card_has_an_icon_and_keeps_its_name_whole(self):
        path = self.result("hhie-s", 2)
        for width in (390, 320):
            with self.subTest(width=width):
                self.visit(True, path, width=width)
                self.assert_ssq12_card_whole()

    def assert_ssq12_card_whole(self):
        with self.saving_artifacts():
            card = self.main().locator("a.link-card").filter(has_text="日常聆聽能力")
            expect(card).to_contain_text("選填，12 題")
            expect(card.locator(".action-card-icon")).to_be_visible()
            lines = self.lines(card.locator(".link-card-title"))
            self.assertTrue(any("（SSQ12-TW）" in words for words, _ in lines), lines)


class FittingGuideT367Test(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """#367 (spec #354): the guide's route and chapters, measured on a phone and a desktop."""

    fixtures = ("questions_fixture.json",)
    DESKTOP = (1024, 900)
    # The last line of a sentence: its width in ems, the line's fragments taken together.
    LAST_LINE_EMS = """el => {
        const range = document.createRange();
        range.selectNodeContents(el);
        const rects = [...range.getClientRects()].filter(r => r.width > 0);
        const bottom = Math.max(...rects.map(r => r.bottom));
        const last = rects.filter(r => r.bottom > bottom - 2);
        const width = Math.max(...last.map(r => r.right)) - Math.min(...last.map(r => r.left));
        return width / parseFloat(getComputedStyle(el).fontSize);
    }"""

    open = WhiteCardRuleTest.open
    visit = WhiteCardRuleTest.visit
    answering = WhiteCardRuleTest.answering

    def setUp(self):
        call_command("seed_questionnaires", verbosity=0)
        self.sign_in(consented_user(username="fitting_guide_t367_e2e"))

    def boxes(self, locator):
        expect(locator.first).to_be_visible()
        return [item.bounding_box() for item in locator.all()]

    # Acceptance 2: on a phone each answer fills its own row; on a desktop they share one row,
    # equally wide. The answer page keeps one answer a row.
    def test_single_choice_answers_are_equal_rows_on_a_phone_and_one_row_on_a_desktop(self):
        cases = (
            ("chapter", "/guide/assessment", "#stop-question fieldset .stop-answers", ".btn"),
            (
                "chapter radios",
                "/guide/after-fitting",
                "#stop-question fieldset:has(input[name=ear]) div.choice-group",
                "label",
            ),
        )
        for name, path, group, option in cases:
            for width in (self.PHONE[0], self.DESKTOP[0]):
                with self.subTest(page=name, width=width):
                    self.visit(True, path, width=width)
                    group_box = self.main().locator(group).bounding_box()
                    boxes = self.boxes(self.main().locator(group).locator(option))
                    self.assertGreater(len(boxes), 1)
                    widths = [box["width"] for box in boxes]
                    self.assertLessEqual(max(widths) - min(widths), 1, widths)
                    tops = [round(box["y"]) for box in boxes]
                    if width == self.PHONE[0]:
                        self.assertEqual(tops, sorted(set(tops)))
                        self.assertAlmostEqual(widths[0], group_box["width"], delta=1)
                    else:
                        self.assertEqual(len(set(tops)), 1, tops)
        for width in (self.PHONE[0], self.DESKTOP[0]):
            with self.subTest(page="answer page", width=width):
                self.visit(True, self.answering("hhie-s"), width=width)
                labels = self.main().locator("div.choice-group label:visible")
                tops = [round(box["y"]) for box in self.boxes(labels)]
                self.assertEqual(tops, sorted(set(tops)))

    # Acceptance 4: each group's meanings start at one line, none ending on a line of one or
    # two characters; at 200% they may drop under the numbers, the page still a phone's width.
    def test_large_number_rows_line_up_on_a_phone(self):
        for slug in ("assessment", "form-9", "types-and-prices"):
            with self.subTest(chapter=slug):
                self.visit(False, f"/guide/{slug}", width=self.PHONE[0])
                open_guide_folds(self.page)
                groups = self.main().locator(".fact-rows")
                expect(groups.first).to_be_visible()
                for group in groups.all():
                    values = self.boxes(group.locator(".fact-rows-value"))
                    meanings = group.locator("li > :last-child")
                    starts = {round(box["x"]) for box in self.boxes(meanings)}
                    self.assertEqual(len(starts), 1, starts)
                    for value, meaning in zip(values, self.boxes(meanings), strict=True):
                        # Stat cards stack the meaning cleanly under the large blue figure.
                        self.assertGreaterEqual(meaning["y"], value["y"] + value["height"] - 1)
                    for meaning in meanings.all():
                        self.assertGreater(meaning.evaluate(self.LAST_LINE_EMS), 2.5)
            with self.subTest(chapter=slug, double_text_size=True):
                self.assert_fits_a_phone_at_double_text_size(slug, width=self.PHONE[0])
                for row in self.main().locator(".fact-rows li").all():
                    value = row.locator(".fact-rows-value").bounding_box()
                    meaning = row.locator(":scope > :last-child").bounding_box()
                    self.assertGreaterEqual(meaning["y"], value["y"] + value["height"] - 1)

    # Acceptance 8: 1.5rem between 配戴之後's title and its first box (#467: the key cards).
    def test_after_fitting_keeps_its_title_off_the_first_box(self):
        for width in (self.PHONE[0], self.DESKTOP[0]):
            with self.subTest(width=width):
                self.visit(False, "/guide/after-fitting", width=width)
                # #749: the title is in the bird's bubble; from the bird on.
                title = self.main().locator("article > .bird-dialogue").bounding_box()
                box = self.main().locator("article > .bird-dialogue + *").bounding_box()
                self.assertGreaterEqual(box["y"] - (title["y"] + title["height"]), 18)


class FamilyAndAccountT361Test(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """#361 (spec #354): the family page's 複製網址, the delete-account form lined up with its
    text, the expired link's button set apart, and the phone makers under each phone choice."""

    HEADING = "rgb(29, 29, 31)"  # --color-heading

    def setUp(self):
        self.sign_in(consented_user(username="t361_e2e", password="Fake-pass-2468"))

    # Acceptance 3: on a computer (no share sheet) 複製網址 copies the address. #469 (the #468
    # mockup A): the button takes 傳給家人's place under the zone's list; the address is further
    # down, under the disclaimer.
    def test_copy_address_without_a_share_sheet(self):
        with self.saving_artifacts():
            self.open("/family", self.DESKTOP, script=self.NO_SHARE_SHEET)
            section = self.main()
            # Found by id: its name turns into 已複製 once pressed.
            button = section.locator("#copy-link")
            expect(button).to_be_visible()
            expect(button).to_have_accessible_name("複製網址")
            expect(section.get_by_role("button", name="傳給家人")).to_be_hidden()
            button.click()
            expect(button).to_have_text("已複製")
            expect(self.page.locator("#copy-status")).to_have_text("已複製")
            copied = self.page.evaluate("navigator.clipboard.readText()")
            self.assertRegex(copied, r"^http://.*/family$")

    # Acceptance 3: with the phone's share sheet, 傳給家人 is the only button.
    def test_no_copy_button_with_a_share_sheet(self):
        with self.saving_artifacts():
            self.open("/family", script=self.SHARE_SHEET)
            section = self.main()
            expect(section.get_by_role("button", name="傳給家人")).to_be_visible()
            expect(section.get_by_role("button", name="複製網址")).to_be_hidden()

    # Spec #741 (the owner at acceptance, 2026-11-21): without JavaScript neither button shows,
    # so the address is written out to copy by hand; with it, the page is as before.
    def test_address_written_out_only_without_javascript(self):
        assert_address_only_without_javascript(self, "/family", "複製網址", r"/family")

    # Acceptance 6: on a desktop the password field and the buttons start where the text does,
    # and 請輸入密碼確認 is a field name like login's and register's: bold, in the heading colour.
    def test_delete_account_form_lines_up_with_the_text(self):
        with self.saving_artifacts():
            self.open("/account/delete", self.DESKTOP)
            main = self.main()
            text = main.get_by_text(re.compile("^想留一份紀錄的話")).bounding_box()
            field = main.get_by_label("請輸入密碼確認")
            for part in (field, main.get_by_role("button", name="刪除帳號", exact=True)):
                self.assertAlmostEqual(part.bounding_box()["x"], text["x"], delta=1)
            label = main.locator("label[for=id_password]")
            self.assertEqual(label.evaluate("el => getComputedStyle(el).fontWeight"), "700")
            self.assertEqual(label.evaluate("el => getComputedStyle(el).color"), self.HEADING)

    # Acceptance 7: the words under the title keep the 回首頁 button well away from it.
    def test_expired_link_sets_the_button_apart(self):
        for size in (self.DESKTOP, self.PHONE):
            with self.subTest(width=size[0]):
                self.open("/shared/no-such-link", size, signed_in=False)
                main = self.main()
                words = main.get_by_text(re.compile("^分享連結 7 天後會失效")).bounding_box()
                button = main.get_by_role("link", name="回首頁").bounding_box()
                self.assertGreaterEqual(
                    button["y"] - (words["y"] + words["height"]), 2 * self.rem() - 1
                )
                card = main.get_by_role("link", name=re.compile("^家人專區"))
                expect(card).to_be_visible()
                self.assertGreater(card.bounding_box()["y"], button["y"] + button["height"])

    # Acceptance 4: each phone choice's makers are on a line of their own under its words.
    def test_phone_makers_under_each_choice(self):
        with self.saving_artifacts():
            self.open("/add_to_home", signed_in=False)
            for words, makers in (
                ("我用 iPhone", "蘋果手機"),
                ("我用 Android", "三星、小米、OPPO、華碩、Google 等"),
            ):
                with self.subTest(choice=words):
                    summary = self.main().locator("summary", has_text=words)
                    first = summary.get_by_text(words, exact=True).bounding_box()
                    second = summary.get_by_text(makers, exact=True).bounding_box()
                    self.assertGreaterEqual(second["y"], first["y"] + first["height"] - 1)
                    self.assertAlmostEqual(second["x"], first["x"], delta=1)


class SpeechBananaListTest(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """#440 (spec #436): the speech banana page, its six boxes and picking a group from the list."""

    DARK_BOX = "rgb(31, 78, 140)"  # the site's primary colour
    WHITE_BOX = "rgb(255, 255, 255)"
    PICKED = "rgb(230, 240, 251)"  # #759: the list's button picked, as a chosen option
    # Group 5 at 5500 Hz: the right ear's line is over it, the left ear has no marks that far up.
    RIGHT = ((500, 25), (1000, 30), (2000, 45), (4000, 60), (6000, 65))
    LEFT = ((500, 30), (1000, 35), (2000, 40), (4000, 50))
    GROUP_5 = "ㄈㄐㄑㄓㄔㄒㄕ"

    def setUp(self):
        self.sign_in(consented_user(username="speech_banana_e2e"))
        self.audiogram = Audiogram.objects.create(user=self.user, tested_on=date(2026, 9, 1))
        AudiogramPoint.objects.bulk_create(
            AudiogramPoint(audiogram=self.audiogram, ear=ear, conduction="air", frequency=f, db=db)
            for ear, marks in (("right", self.RIGHT), ("left", self.LEFT))
            for f, db in marks
        )
        self.path = f"/audiograms/{self.audiogram.pk}/speech-banana"

    def open_page(self, size=LayoutOnAPhone.PHONE):
        self.open(self.path, size)
        self.page.locator(".audiogram-plot svg").wait_for()

    def result(self):
        return self.main().get_by_role("status")

    def pick(self, name):
        return self.main().get_by_role("button", name=name)

    def open_list(self):
        self.main().locator("summary", has_text="用清單選").click()

    def green_bands(self):
        """How many of what each chart on the page draws is filled with the normal range's green."""
        charts = self.page.locator(".audiogram-plot svg")
        charts.first.wait_for()
        return charts.evaluate_all(
            """charts => charts.map((chart) => [...chart.querySelectorAll("*")].filter(
                (el) => getComputedStyle(el).fill === "rgb(233, 245, 236)",
            ).length)"""
        )

    # The owner's decision (#436): this page's chart has no green normal range. It is React that
    # draws it, so only the browser can tell; every other audiogram page keeps its band.
    def test_only_this_page_leaves_out_the_green_normal_range(self):
        older = Audiogram.objects.create(user=self.user, tested_on=date(2026, 1, 5))
        AudiogramPoint.objects.create(
            audiogram=older, ear="right", conduction="air", frequency=1000, db=40
        )
        with self.saving_artifacts():
            self.open_page()
            self.assertEqual(self.green_bands(), [0])
            for path in (f"/audiograms/{self.audiogram.pk}", "/audiograms/compare", "/report"):
                with self.subTest(path=path):
                    self.open(path, self.PHONE)
                    if path == "/report":  # #471: the audiogram waits in a closed fold
                        open_report_folds(self.page)
                    self.assertEqual(self.green_bands(), [1])
            # Marking an ear, and the read-only chart before saving.
            for step in (2, 4):
                with self.subTest(step=step):
                    audiogram_step(self.page, self.live_server_url, step)
                    self.assertEqual(self.green_bands(), [1])

    # Acceptance 2, 4: the card leads here; the title has the date; nothing picked, the hint shows.
    def test_card_opens_the_page_with_nothing_picked(self):
        with self.saving_artifacts():
            self.open(f"/audiograms/{self.audiogram.pk}")
            self.main().get_by_role("link", name=re.compile("^看語言香蕉區")).click()
            self.page.wait_for_url(f"**{self.path}")
            expect(self.main().get_by_role("heading", level=1)).to_have_text(
                "2026/09/01 聽力圖的語言香蕉區"
            )
            expect(self.result()).to_have_text("點圖上的注音，看那一群。")
            expect(self.page.locator('[data-selected="true"]')).to_have_count(0)

    # Acceptance 5: the banana and six boxes, each box apart from the others and inside the frame,
    # its words inside it, on a common phone and the smallest.
    def test_boxes_do_not_overlap_and_stay_in_the_frame(self):
        for size in (self.PHONE, (320, 640)):
            with self.subTest(width=size[0]), self.saving_artifacts():
                self.open_page(size)
                self.assertGreater(
                    self.page.locator(".speech-banana-area").bounding_box()["width"], 0
                )
                frame = self.page.locator(".audiogram-frame").bounding_box()
                boxes = self.page.locator("[data-group] rect")
                expect(boxes).to_have_count(6)
                boxes = [box.bounding_box() for box in boxes.all()]
                for i, box in enumerate(boxes, start=1):
                    self.assertGreaterEqual(box["x"], frame["x"], f"group {i} left")
                    self.assertGreaterEqual(box["y"], frame["y"], f"group {i} top")
                    self.assertLessEqual(
                        box["x"] + box["width"], frame["x"] + frame["width"], f"group {i} right"
                    )
                    self.assertLessEqual(
                        box["y"] + box["height"], frame["y"] + frame["height"], f"group {i} bottom"
                    )
                    for word in self.page.locator(f'[data-group="{i}"] text').all():
                        words = word.bounding_box()
                        self.assertGreaterEqual(words["x"], box["x"], f"group {i} words")
                        self.assertLessEqual(
                            words["x"] + words["width"], box["x"] + box["width"], f"group {i} words"
                        )
                for i, a in enumerate(boxes):
                    for j, b in enumerate(boxes[i + 1 :], start=i + 1):
                        apart = (
                            a["x"] + a["width"] <= b["x"]
                            or b["x"] + b["width"] <= a["x"]
                            or a["y"] + a["height"] <= b["y"]
                            or b["y"] + b["height"] <= a["y"]
                        )
                        self.assertTrue(apart, f"groups {i + 1} and {j + 1} overlap")

    # Acceptance 6: picked from the list, the box goes dark (the list's button the soft blue of a
    # chosen option, #759) and the result says the group's description, examples and a sentence
    # for each ear.
    def test_picking_from_the_list_darkens_the_box_and_writes_the_result(self):
        with self.saving_artifacts():
            self.open_page()
            self.open_list()
            self.pick(self.GROUP_5).click()
            expect(self.pick(self.GROUP_5)).to_have_css("background-color", self.PICKED)
            box = self.page.locator('[data-group="5"] rect')
            self.assertEqual(self.style(box, "fill"), self.DARK_BOX)
            self.assertEqual(
                self.style(self.page.locator('[data-group="4"] rect'), "fill"), self.WHITE_BOX
            )
            expect(self.result()).to_contain_text(self.GROUP_5)
            expect(self.result()).to_contain_text("高音的子音")
            expect(self.result()).to_contain_text("ㄕ「是」、ㄑ「七」、ㄒ「西」、ㄔ「吃」")
            expect(self.result()).to_contain_text("右耳：可能不容易聽到")
            expect(self.result()).to_contain_text("左耳：這個頻率沒有標記，無法估計")
            expect(self.result()).not_to_contain_text("點圖上的注音")

    # Acceptance 7: with the keyboard alone the list opens and a group is picked, each focus ring
    # shows, focus stays on the button pressed, and the chart has its text alternative.
    def test_the_keyboard_alone_picks_a_group_and_focus_stays_on_the_button(self):
        with self.saving_artifacts():
            self.open_page()
            summary = self.main().locator("summary", has_text="用清單選")
            for _ in range(40):
                self.page.keyboard.press("Tab")
                if summary.evaluate("el => el === document.activeElement"):
                    break
            else:
                self.fail("Tab never reached 用清單選")
            self.assertNotEqual(self.style(summary, "outlineStyle"), "none")
            self.page.keyboard.press("Enter")
            first = self.pick("ㄩㄧㄨㄝㄜㄛㄦ")
            expect(first).to_be_visible()
            self.page.keyboard.press("Tab")
            expect(first).to_be_focused()
            wait_until(
                self.page,
                "getComputedStyle(document.activeElement).boxShadow.includes('0px 0px 0px')",
            )
            self.page.keyboard.press("Enter")
            expect(first).to_be_focused()
            expect(first).to_have_attribute("aria-pressed", "true")
            expect(self.result()).to_contain_text("母音的低音部分")
            label = self.main().get_by_role("img").get_attribute("aria-label")
            self.assertIn("語言香蕉區", label)

    def assert_looks_chosen(self, pick, chosen):
        # Buttons fade between colours: waits for each to settle.
        for prop, value in chosen.items():
            css = re.sub(r"[A-Z]", lambda m: f"-{m[0].lower()}", prop)
            expect(pick).to_have_css(css, value)

    # #759 (the owner's mockup, A): the group picked from the list looks like every chosen
    # option, the soft blue with a double blue edge and a solid blue tick, with the mouse still
    # over it and with the keyboard's focus on it; the others stay white with no tick.
    def test_the_picked_group_looks_like_a_chosen_option(self):
        chosen = {
            "backgroundColor": "rgb(230, 240, 251)",
            "color": "rgb(29, 29, 31)",
            "borderTopColor": "rgb(0, 102, 204)",
        }
        with self.saving_artifacts():
            self.open_page()
            self.open_list()
            pick = self.pick(self.GROUP_5)
            pick.click()
            expect(pick).to_have_attribute("aria-pressed", "true")
            self.assert_looks_chosen(pick, chosen)
            self.assertEqual(
                self.style(pick, "boxShadow"), "rgb(0, 102, 204) 0px 0px 0px 2px inset"
            )
            self.assertEqual(pseudo_style(pick, "::after", "backgroundColor"), "rgb(0, 102, 204)")
            self.assertIn("svg", pseudo_style(pick, "::after", "backgroundImage"))
            # The result above grows, so the mouse may be over another button by now.
            self.page.mouse.move(0, 0)
            others = self.main().locator('.speech-banana-pick[aria-pressed="false"]')
            self.assertEqual(others.count(), 5)
            for other in others.all():
                expect(other).to_have_css("background-color", self.WHITE_BOX)
                self.assertEqual(pseudo_style(other, "::after", "backgroundImage"), "none")
            self.page.keyboard.press("Shift+Tab")
            self.page.keyboard.press("Tab")
            expect(pick).to_be_focused()
            self.assert_looks_chosen(pick, chosen)
            # The double edge and the keyboard's ring, both, once the ring has faded in.
            ring = (
                r"^rgb\(0, 102, 204\) 0px 0px 0px 2px inset, "
                r"rgba\(0, 113, 227, 0\.45\) 0px 0px 0px 4\.5px$"
            )
            expect(pick).to_have_css("box-shadow", re.compile(ring))

    # Acceptance 8: 320 wide at 200% text the page does not scroll sideways, the result and list
    # words double, and every button in the list is at least 44 pixels tall.
    def test_narrow_phone_at_double_text_size(self):
        with self.saving_artifacts():
            self.open_page((320, 640))
            self.open_list()
            self.pick(self.GROUP_5).click()
            words = self.result().locator("p").last
            pick = self.pick(self.GROUP_5)
            before = (self.font_size(words), self.font_size(pick))
            self.assert_fits_a_phone_at_double_text_size("speech banana")
            self.assertEqual(self.font_size(words), before[0] * 2)
            self.assertEqual(self.font_size(pick), before[1] * 2)
            for button in self.main().get_by_role("button").all():
                self.assertGreaterEqual(button.bounding_box()["height"], 44)
            self.assertGreaterEqual(
                self.main().locator("summary", has_text="用清單選").bounding_box()["height"], 44
            )
            self.double_text(False)
            for button in self.main().get_by_role("button").all():
                self.assertGreaterEqual(button.bounding_box()["height"], 44)


class SpeechBananaEarTest(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """#441 (spec #436): switching ears, the hatching and the dashed boxes."""

    # The right ear falls with frequency. The left ear's line stops at no response at 4000 Hz.
    RIGHT = ((250, 20), (500, 25), (1000, 30), (2000, 45), (4000, 60), (6000, 65), (8000, 70))
    LEFT = ((250, 20), (500, 30), (1000, 35), (2000, 50), (4000, 120))
    GROUP_5 = "ㄈㄐㄑㄓㄔㄒㄕ"
    # Where a chart unit lands (audiogram.js's CHART, x and y), and what is drawn there.
    WHAT_IS_AT = """([frequency, db]) => {
        const svg = document.querySelector(".audiogram-plot svg");
        svg.scrollIntoView({ block: "center", behavior: "instant" });
        const box = svg.getBoundingClientRect();
        const x = 36 + (Math.log2(frequency / 250) / 5) * 268;
        const y = 30 + ((db + 10) / 130) * 312;
        const found = document.elementFromPoint(
            box.x + (x * box.width) / 320,
            box.y + (y * box.height) / 380,
        );
        return found.closest("[data-point]")?.dataset.point ?? found.getAttribute("class");
    }"""

    def setUp(self):
        self.sign_in(consented_user(username="speech_banana_ears_e2e"))

    def open_page(self, right=RIGHT, left=LEFT, size=LayoutOnAPhone.PHONE):
        audiogram = Audiogram.objects.create(user=self.user, tested_on=date(2026, 9, 1))
        AudiogramPoint.objects.bulk_create(
            AudiogramPoint(
                audiogram=audiogram,
                ear=ear,
                conduction="air",
                frequency=f,
                db=db,
                no_response=db == 120,
            )
            for ear, marks in (("right", right), ("left", left))
            for f, db in marks
        )
        self.open(f"/audiograms/{audiogram.pk}/speech-banana", size)
        self.page.locator(".audiogram-plot svg").wait_for()

    def ear(self, name):
        return self.main().get_by_role("group", name="選耳朵").get_by_role("button", name=name)

    def at(self, frequency, db):
        return self.page.evaluate(self.WHAT_IS_AT, [frequency, db])

    def dashed(self):
        rects = self.page.locator("[data-group] rect").all()
        return [
            i for i, r in enumerate(rects, start=1) if self.style(r, "strokeDasharray") != "none"
        ]

    def assert_hatching_follows(self, stretch):
        """One hatched piece, up from stretch's marks to the chart's top, in chart units as in
        WHAT_IS_AT."""
        points = self.page.locator(".speech-banana-hatch").get_attribute("points")
        drawn = [tuple(map(float, point.split(","))) for point in points.split()]
        outline = [(stretch[0][0], -10), *stretch, (stretch[-1][0], -10)]
        self.assertEqual(len(drawn), len(outline))
        for (x, y), (frequency, db) in zip(drawn, outline, strict=True):
            self.assertAlmostEqual(x, 36 + log2(frequency / 250) / 5 * 268, delta=0.01)
            self.assertAlmostEqual(y, 30 + (db + 10) / 130 * 312, delta=0.01)

    # Acceptance 1, spec 畫面與操作: the page and its scroll stay, the group stays, both ears'
    # sentences stay; the marks, the hatching, the dashes and the chart's words follow the ear.
    def test_switching_stays_put_and_keeps_the_group(self):
        with self.saving_artifacts():
            self.open_page()
            expect(self.ear("右耳")).to_have_attribute("aria-pressed", "true")
            expect(self.ear("左耳")).to_have_attribute("aria-pressed", "false")
            self.main().locator("summary", has_text="用清單選").click()
            self.main().get_by_role("button", name=self.GROUP_5).click()
            wait_until(
                self.page,
                f"{TIMED_ANIMATIONS}.length === 0",
            )
            result = self.main().get_by_role("status")
            sentences = result.text_content()
            self.assertIn("右耳：可能不容易聽到", sentences)
            self.assertIn("左耳：這個頻率沒有標記，無法估計", sentences)
            # Group 5 is picked, so it is the one hard box that is solid.
            self.assertEqual(self.dashed(), [3, 4, 6])
            expect(self.page.locator(".speech-banana-hatch")).to_have_count(1)
            self.ear("右耳").evaluate(
                "el => { window.stillThisPage = true;"
                " window.scrollTo({ top: el.getBoundingClientRect().top + window.scrollY - 120,"
                " behavior: 'instant' }); }"
            )
            scrolled = self.page.evaluate("window.scrollY")
            self.assertGreater(scrolled, 0)
            url = self.page.url

            self.ear("左耳").click()

            expect(self.ear("左耳")).to_have_attribute("aria-pressed", "true")
            expect(self.ear("右耳")).to_have_attribute("aria-pressed", "false")
            self.assertTrue(self.page.evaluate("window.stillThisPage === true"))
            self.assertEqual(self.page.url, url)
            self.assertAlmostEqual(self.page.evaluate("window.scrollY"), scrolled, delta=5)
            expect(self.page.locator('[data-selected="true"]')).to_have_attribute("data-group", "5")
            self.assertEqual(result.text_content(), sentences)
            self.assertEqual(self.dashed(), [])
            expect(self.page.locator(".speech-banana-hatch")).to_have_count(1)
            expect(self.page.locator('[data-point="left-air-500"]')).to_have_count(1)
            expect(self.page.locator('[data-point="right-air-500"]')).to_have_count(0)
            self.assertEqual(
                self.main().get_by_role("img").get_attribute("aria-label"),
                "聽力圖，畫出語言香蕉區、六群注音和左耳的標記。"
                "要看每一群的結果，請用圖下的「用清單選」。",
            )

    # Spec 畫面與操作: the hatching on show is this ear's own, by its shape and where it lands.
    def test_switching_ears_draws_that_ears_hatching(self):
        with self.saving_artifacts():
            self.open_page()
            # Same number of pieces in both ears, so only the shape tells them apart. The left
            # ear's line ends at 2000 Hz, where no response breaks it.
            self.assert_hatching_follows(self.RIGHT)
            self.assertEqual(self.at(2800, 42), "speech-banana-hatch")
            self.assertEqual(self.at(1500, 42), "speech-banana-area")

            self.ear("左耳").click()
            expect(self.ear("左耳")).to_have_attribute("aria-pressed", "true")
            self.assert_hatching_follows(self.LEFT[:-1])
            self.assertEqual(self.at(2800, 42), "speech-banana-area")
            self.assertEqual(self.at(1500, 42), "speech-banana-hatch")

            self.ear("右耳").click()
            expect(self.ear("右耳")).to_have_attribute("aria-pressed", "true")
            self.assert_hatching_follows(self.RIGHT)

    # Acceptance 2: over the line, inside the banana, between the marks of one stretch only.
    # The line is low enough to hatch the whole banana where it runs, so nothing but the rule
    # keeps the hatching out of the places below.
    def test_hatching_stays_over_the_line_inside_the_banana(self):
        with self.saving_artifacts():
            self.open_page(right=((500, 70), (1000, 70), (2000, 70), (4000, 70)), left=())
            self.assertEqual(self.at(2800, 42), "speech-banana-hatch")
            # Over the banana's top edge at 2800 Hz, still over the line.
            self.assertNotIn(self.at(2800, 36), ("speech-banana-hatch", "speech-banana-area"))
            # Past the lowest and the highest mark.
            self.assertEqual(self.at(400, 45), "speech-banana-area")
            self.assertEqual(self.at(4700, 40), "speech-banana-area")

    def test_hatching_stops_under_the_line_and_where_no_response_breaks_it(self):
        with self.saving_artifacts():
            self.open_page(right=((1000, 30), (2000, 45), (4000, 60)), left=())
            self.assertEqual(self.at(2800, 42), "speech-banana-hatch")
            # At 2000 Hz the line is at 45 dB: 50 dB is under it, still in the banana.
            self.assertEqual(self.at(2000, 50), "speech-banana-area")
        with self.saving_artifacts():
            self.open_page(
                right=((500, 70), (1000, 70), (2000, 120), (4000, 70), (6000, 70)), left=()
            )
            expect(self.page.locator(".speech-banana-hatch")).to_have_count(2)
            self.assertEqual(self.at(700, 48), "speech-banana-hatch")
            self.assertEqual(self.at(5000, 38), "speech-banana-hatch")
            self.assertEqual(self.at(1500, 48), "speech-banana-area")

    # Acceptance 3, 4: dashes only on the hard ones, by the line's shape, not its colour.
    def test_only_hard_boxes_are_dashed_in_the_same_blue(self):
        with self.saving_artifacts():
            self.open_page()
            # Right: heard, heard, hard, hard, hard, hard. Left: heard, heard, broken, broken,
            # no mark, no mark, so the three other results are all solid.
            self.assertEqual(self.dashed(), [3, 4, 5, 6])
            rects = self.page.locator("[data-group] rect").all()
            self.assertEqual({self.style(r, "stroke") for r in rects}, {"rgb(31, 78, 140)"})
            self.ear("左耳").click()
            expect(self.ear("左耳")).to_have_attribute("aria-pressed", "true")
            self.assertEqual(self.dashed(), [])

    # The owner's decision (#436): picked, a hard box is solid dark blue; only one not picked is
    # dashed, and it goes back to dashed once another is picked.
    def test_a_picked_hard_box_is_solid_dark_blue(self):
        with self.saving_artifacts():
            self.open_page()
            self.assertEqual(self.dashed(), [3, 4, 5, 6])
            self.main().locator("summary", has_text="用清單選").click()
            self.main().get_by_role("button", name=self.GROUP_5).click()
            box = self.page.locator('[data-group="5"] rect')
            expect(self.page.locator('[data-group="5"]')).to_have_attribute("data-selected", "true")
            self.assertEqual(self.style(box, "fill"), "rgb(31, 78, 140)")
            self.assertEqual(self.style(box, "stroke"), "rgb(31, 78, 140)")
            self.assertEqual(self.dashed(), [3, 4, 6])
            # A box that is not hard stays solid when picked too.
            self.main().get_by_role("button", name="ㄚㄨㄛㄚㄜㄦ").click()
            expect(self.page.locator('[data-group="2"]')).to_have_attribute("data-selected", "true")
            self.assertEqual(self.dashed(), [3, 4, 5, 6])

    # #441, the owner's decision: a mark or the line under a box still shows, picked or not.
    def test_marks_and_the_line_are_drawn_over_the_boxes(self):
        # 6000 Hz at 25 dB sits inside group 6's box; so does the line coming to it from 4000 Hz.
        marks = ((4000, 25), (6000, 25))
        for ear, name in (("right", "右耳"), ("left", "左耳")):
            with self.subTest(ear=ear), self.saving_artifacts():
                self.open_page(right=marks, left=marks)
                self.ear(name).click()
                expect(self.ear(name)).to_have_attribute("aria-pressed", "true")
                self.main().locator("summary", has_text="用清單選").click()
                for picked in (False, True):
                    if picked:
                        self.main().get_by_role("button", name="ㄗㄙㄘ").click()
                        expect(self.page.locator('[data-group="6"]')).to_have_attribute(
                            "data-selected", "true"
                        )
                    self.assertEqual(self.at(6000, 25), f"{ear}-air-6000")
                    self.assertEqual(self.at(5000, 25), f"air-line-{ear}")

    # Acceptance 5: the keyboard alone, a ring in sight, focus stays on the button pressed.
    def test_the_keyboard_alone_switches_ears(self):
        with self.saving_artifacts():
            self.open_page()
            right = self.ear("右耳")
            for _ in range(40):
                self.page.keyboard.press("Tab")
                if right.evaluate("el => el === document.activeElement"):
                    break
            else:
                self.fail("Tab never reached 右耳")
            self.assertEqual(self.style(right, "outlineStyle"), "solid")
            self.assertEqual(self.style(right, "outlineColor"), "rgb(0, 102, 204)")
            self.page.keyboard.press("Tab")
            left = self.ear("左耳")
            expect(left).to_be_focused()
            self.page.keyboard.press("Enter")
            expect(left).to_be_focused()
            expect(left).to_have_attribute("aria-pressed", "true")
            self.assertEqual(self.style(left, "outlineStyle"), "solid")
            self.page.keyboard.press("Shift+Tab")
            self.page.keyboard.press("Space")
            expect(right).to_be_focused()
            expect(right).to_have_attribute("aria-pressed", "true")

    # Acceptance 5: at least 44 pixels, at both text sizes, and 320 wide at 200% fits; the legend
    # grows with the text.
    def test_narrow_phone_at_double_text_size(self):
        with self.saving_artifacts():
            self.open_page(size=(320, 640))
            legend = self.main().get_by_text("黃色是語言香蕉區，是說話聲通常落在的範圍。")
            before = self.font_size(legend)
            self.assertGreaterEqual(before, 18)
            for name in ("右耳", "左耳"):
                self.assertGreaterEqual(self.ear(name).bounding_box()["height"], 44)
            self.assert_fits_a_phone_at_double_text_size("speech banana ears")
            self.assertEqual(self.font_size(legend), before * 2)
            for name in ("右耳", "左耳"):
                self.assertGreaterEqual(self.ear(name).bounding_box()["height"], 44)

    # Acceptance 6: nothing is moving or fading the moment after the switch.
    def test_switching_has_no_animation(self):
        with self.saving_artifacts():
            self.open_page()
            self.assertEqual(self.style(self.ear("左耳"), "transitionDuration"), "0s")
            self.ear("左耳").click()
            self.assertEqual(
                self.main().evaluate("el => el.getAnimations({ subtree: true }).length"), 0
            )


class SpeechBananaTapTest(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """#442 (spec #436): tapping the chart picks the nearest group; a swipe stays a scroll."""

    DARK_BOX = "rgb(31, 78, 140)"  # the site's primary colour
    PICKED = SpeechBananaListTest.PICKED
    GROUP_5 = "ㄈㄐㄑㄓㄔㄒㄕ"
    HINT = "點圖上的注音，看那一群。"
    # In chart units. Empty space: 46 from box 5's centre, 58 from box 6's. The other is on box 5.
    NEAR_GROUP_5 = (285, 170)
    ON_BOX_5 = (272, 214)
    # Where a chart unit is on the screen, read from the browser, not worked out as the page does.
    ON_SCREEN = """(svg, [x, y]) => {
        const m = svg.getScreenCTM();
        return [m.a * x + m.e, m.d * y + m.f];
    }"""
    # What is under a point on the screen: in the chart at all, and on a group's drawing.
    UNDER = """([x, y]) => {
        const el = document.elementFromPoint(x, y);
        return [Boolean(el?.closest(".audiogram-plot svg")), Boolean(el?.closest("[data-group]"))];
    }"""

    def setUp(self):
        self.sign_in(consented_user(username="speech_banana_tap_e2e"))
        audiogram = Audiogram.objects.create(user=self.user, tested_on=date(2026, 9, 1))
        AudiogramPoint.objects.bulk_create(
            AudiogramPoint(audiogram=audiogram, ear=ear, conduction="air", frequency=f, db=db)
            for ear, marks in (
                ("right", ((500, 25), (1000, 30), (2000, 45), (4000, 60), (6000, 65))),
                ("left", ((500, 30), (1000, 35), (2000, 40), (4000, 50))),
            )
            for f, db in marks
        )
        self.path = f"/audiograms/{audiogram.pk}/speech-banana"

    def open_page(self, size=LayoutOnAPhone.PHONE, touch=False):
        self.open(self.path, size, touch=touch)
        self.page.locator(".audiogram-plot svg").wait_for()

    def on_screen(self, chart_point):
        return self.page.locator(".audiogram-plot svg").evaluate(self.ON_SCREEN, list(chart_point))

    def empty_chart_spot(self):
        """NEAR_GROUP_5 on the screen, checked to be on the chart and off every group."""
        # Opening the list scrolls the page, which can leave the chart above the screen.
        self.page.locator(".audiogram-plot svg").scroll_into_view_if_needed()
        spot = self.on_screen(self.NEAR_GROUP_5)
        self.assertEqual(self.page.evaluate(self.UNDER, spot), [True, False])
        return spot

    def result(self):
        return self.main().get_by_role("status")

    def pick(self, name):
        return self.main().get_by_role("button", name=name)

    def open_list(self):
        self.main().locator("summary", has_text="用清單選").click()

    def assert_group_5_picked(self):
        expect(self.result()).to_contain_text(self.GROUP_5)
        expect(self.result()).to_contain_text("高音的子音")
        expect(self.result()).to_contain_text("ㄕ「是」、ㄑ「七」、ㄒ「西」、ㄔ「吃」")
        expect(self.result()).to_contain_text("右耳：可能不容易聽到")
        expect(self.result()).to_contain_text("左耳：這個頻率沒有標記，無法估計")
        expect(self.page.locator('[data-selected="true"]')).to_have_count(1)
        box = self.page.locator('[data-group="5"] rect')
        self.assertEqual(self.style(box, "fill"), self.DARK_BOX)
        self.open_list()
        expect(self.pick(self.GROUP_5)).to_have_attribute("aria-pressed", "true")
        expect(self.pick(self.GROUP_5)).to_have_css("background-color", self.PICKED)

    def assert_nothing_picked(self):
        expect(self.result()).to_have_text(self.HINT)
        expect(self.page.locator('[data-selected="true"]')).to_have_count(0)

    def swipe(self, start, distance):
        """A finger pressed at start and dragged by distance down the screen (up when negative),
        through the browser's own touch input, as a phone sends it."""
        x, y = start
        devtools = self.context.new_cdp_session(self.page)

        def touch(kind, points):
            devtools.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": points})

        touch("touchStart", [{"x": x, "y": y}])
        for step in range(1, 11):
            touch("touchMove", [{"x": x, "y": y + distance * step / 10}])
        touch("touchEnd", [])

    def settled_scroll(self):
        """Where the page stops: the browser carries a swipe on for a moment after the lift."""
        wait_until(
            self.page,
            "() => { const still = scrollY === window.lastY; window.lastY = scrollY; "
            "return still; }",
            polling=200,
        )
        return self.page.evaluate("window.scrollY")

    # Acceptance 1: a finger on empty space picks the nearest group; its box goes dark, the
    # result appears, and the list marks the same group.
    def test_a_finger_on_empty_space_picks_the_nearest_group(self):
        with self.saving_artifacts():
            self.open_page(touch=True)
            self.assert_nothing_picked()
            self.page.touchscreen.tap(*self.empty_chart_spot())
            self.assert_group_5_picked()

    # Acceptance 2: one click of a mouse does the same, on a phone-sized window and a wide one,
    # where the chart is drawn at another scale.
    def test_a_mouse_click_picks_the_nearest_group(self):
        for size in (self.PHONE, self.DESKTOP):
            with self.subTest(width=size[0]), self.saving_artifacts():
                self.open_page(size)
                self.page.mouse.click(*self.empty_chart_spot())
                self.assert_group_5_picked()

    # Acceptance 3: a finger pressed on a box and swiped either way moves the page and picks
    # nothing. The tap at the end shows the same finger does pick.
    def test_a_swipe_on_the_chart_scrolls_the_page_and_picks_nothing(self):
        with self.saving_artifacts():
            self.open_page(touch=True)
            start = self.on_screen(self.ON_BOX_5)
            self.assertEqual(self.page.evaluate(self.UNDER, start), [True, True])
            self.assertEqual(self.page.evaluate("window.scrollY"), 0)
            self.swipe(start, -200)
            wait_until(self.page, "window.scrollY > 100")
            self.assert_nothing_picked()

            # The page runs on after the lift by a varying amount, at times past box 5.
            self.settled_scroll()
            self.page.locator('[data-group="5"] rect').scroll_into_view_if_needed()
            scrolled = self.settled_scroll()
            start = self.on_screen(self.ON_BOX_5)
            self.assertEqual(self.page.evaluate(self.UNDER, start), [True, True])
            self.swipe(start, 100)
            wait_until(self.page, "y => window.scrollY < y", arg=scrolled - 50)
            self.settled_scroll()
            self.assert_nothing_picked()

            self.page.touchscreen.tap(*self.on_screen(self.ON_BOX_5))
            self.assert_group_5_picked()

    # Acceptance 4: the same group picked from the list and on the chart leaves the same screen.
    def test_picking_on_the_chart_and_from_the_list_look_the_same(self):
        with self.saving_artifacts():
            self.open_page()
            self.open_list()
            self.pick(self.GROUP_5).click()
            from_the_list = self.main().inner_html()

            self.open_page()
            self.open_list()
            self.page.mouse.click(*self.empty_chart_spot())
            expect(self.result()).to_contain_text(self.GROUP_5)
            self.assertEqual(self.main().inner_html(), from_the_list)

    # The chart adds to the list and takes nothing from the keyboard: Tab never lands on it,
    # and the list still reaches every group.
    def test_the_keyboard_passes_over_the_chart(self):
        with self.saving_artifacts():
            self.open_page()
            self.open_list()
            for _ in range(40):
                self.page.keyboard.press("Tab")
                self.assertFalse(
                    self.page.evaluate("Boolean(document.activeElement.closest('.audiogram-plot'))")
                )
            expect(self.main().locator(".speech-banana-pick")).to_have_count(6)


class SpeechBananaReminderTest(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """#443 (spec #436): the reminders and source under the speech banana, and the way on."""

    REMINDER = "這是依您輸入的聽力圖估算的結果"
    ALARM = "這張圖沒有列火警和煙霧警報。"
    SOURCE = "本頁資料查核於 2026/11/06。"

    def setUp(self):
        self.sign_in(consented_user(username="speech_banana_reminder_e2e"))

    def page_for(self, db, size=LayoutOnAPhone.PHONE, java_script_enabled=True):
        """Both ears flat at db, so each ear's PTA is db: over 40 dB is the guide's condition."""
        audiogram = Audiogram.objects.create(user=self.user, tested_on=date(2026, 9, 1))
        AudiogramPoint.objects.bulk_create(
            AudiogramPoint(audiogram=audiogram, ear=ear, conduction="air", frequency=f, db=db)
            for ear in ("right", "left")
            for f in (500, 1000, 2000, 4000)
        )
        self.open(
            f"/audiograms/{audiogram.pk}/speech-banana",
            size,
            java_script_enabled=java_script_enabled,
        )
        return audiogram

    def words(self, text):
        return self.main().get_by_text(text)

    def guide_card(self):
        return self.main().get_by_role("link", name=re.compile("^看助聽器選配與補助"))

    def way_back(self):
        return self.main().get_by_role("link", name="回這張聽力圖")

    def assert_the_reminders_show(self):
        # #465 (the #464 mockup 4): the reminders wait in the 看懂這張圖 fold, the source stays in
        # sight (ADR 0040).
        expect(self.words(self.SOURCE)).to_be_visible()
        self.main().locator("summary", has_text="看懂這張圖").click()
        for text in (self.REMINDER, self.ALARM, self.SOURCE):
            expect(self.words(text)).to_be_visible()

    # Acceptance 1: under the chart, and the chart itself says nothing of alarms.
    def test_the_reminders_are_under_the_chart_and_no_alarm_is_on_it(self):
        with self.saving_artifacts():
            self.page_for(45)
            plot = self.page.locator(".audiogram-plot")
            plot.locator("svg").wait_for()
            self.assert_the_reminders_show()
            bottom = plot.bounding_box()
            bottom = bottom["y"] + bottom["height"]
            for text in (self.REMINDER, self.ALARM, self.SOURCE):
                self.assertGreaterEqual(self.words(text).bounding_box()["y"], bottom, text)
            drawn = plot.evaluate("el => el.outerHTML")
            for alarm in ("火警", "煙霧", "警報"):
                self.assertNotIn(alarm, drawn)

    # Acceptance 4 (ADR 0031): the reminders at 1rem or more and the source small print; at 200%
    # on 320 they all double, the page does not scroll sideways, and the way on is big enough.
    def test_the_words_follow_the_text_size_on_a_narrow_phone(self):
        with self.saving_artifacts():
            self.page_for(45, (320, 640))
            reminder, alarm, source = (
                self.words(text) for text in (self.REMINDER, self.ALARM, self.SOURCE)
            )
            links = (self.guide_card(), self.way_back())
            self.assertGreaterEqual(self.font_size(reminder), self.rem())
            self.assertGreaterEqual(self.font_size(alarm), self.rem())
            before = [self.font_size(words) for words in (reminder, alarm, source)]
            self.assert_fits_a_phone_at_double_text_size("speech banana reminders")
            self.assertEqual(
                [self.font_size(words) for words in (reminder, alarm, source)],
                [size * 2 for size in before],
            )
            for link in links:
                self.assertGreaterEqual(link.bounding_box()["height"], 44)
            self.double_text(False)
            for link in links:
                self.assertGreaterEqual(link.bounding_box()["height"], 44)


class FamilyScenarioTest(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """#428 (spec #426): the scenarios, on /family/talk since #469, picked in a real browser.
    Every explanation is in the page from the server; the script folds them away and shows the
    chosen one."""

    SECTION = "遇到這些情況，您會怎麼做？"
    SCENARIO = COMMUNICATION_SCENARIOS[0]
    CHOSEN_BLUE = "rgb(230, 240, 251)"  # #759: --color-brand-selected, a chosen option

    def section(self):
        return self.main().get_by_role("region", name=self.SECTION)

    def group(self, scenario=SCENARIO):
        return self.section().get_by_role("group", name=scenario.prompt)

    def live(self):
        return self.group().locator('[aria-live="polite"]')

    def assert_only_shows(self, chosen):
        """Only the chosen option's explanation is on screen, in the live region."""
        for option in self.SCENARIO.options:
            with self.subTest(option=option.label):
                words = (
                    self.group().get_by_text(option.explanation, exact=True).locator("visible=true")
                )
                expect(words).to_have_count(1 if option is chosen else 0)
        expect(self.live()).to_have_text(chosen.explanation if chosen else "")

    # From the first home page's card to the zone, on to a scenario, a pick and a change of mind.
    def test_walks_from_the_zone_home_to_a_pick_and_changes_it(self):
        first, second, _ = self.SCENARIO.options
        with self.saving_artifacts():
            self.open("/", signed_in=False)
            # Spec #655 (#673): the visitor's door to the zone.
            self.main().get_by_role("link", name=re.compile("^擔心家人的聽力")).click()
            expect(self.page).to_have_url(f"{self.live_server_url}/family")
            self.main().get_by_role("navigation", name="專區內容").get_by_role(
                "link", name=re.compile("怎麼跟他說話")
            ).click()
            expect(self.page).to_have_url(f"{self.live_server_url}/family/talk")
            expect(self.section().get_by_role("group")).to_have_count(len(COMMUNICATION_SCENARIOS))
            self.assert_only_shows(None)

            sent = []
            self.page.on("request", lambda request: sent.append(request.url))
            stored = "JSON.stringify([{...localStorage}, {...sessionStorage}])"
            stored_before = self.page.evaluate(stored)
            self.group().get_by_label(first.label).check()
            self.assert_only_shows(first)
            self.assertEqual(
                self.style(self.group().locator("label", has_text=first.label), "backgroundColor"),
                self.CHOSEN_BLUE,
            )

            self.group().get_by_label(second.label).check()
            self.assert_only_shows(second)
            expect(self.group().get_by_label(first.label)).not_to_be_checked()
            self.assertEqual(
                self.style(self.group().locator("label", has_text=first.label), "backgroundColor"),
                "rgb(255, 255, 255)",
            )

            # Nothing is kept or sent, and the next question is still untouched.
            self.assertEqual(sent, [])
            self.assertEqual(self.page.evaluate(stored), stored_before)
            other = self.group(COMMUNICATION_SCENARIOS[1])
            expect(other.locator('[aria-live="polite"]')).to_have_text("")

    # Native radios: Space picks the one with focus, an arrow key moves on and picks that one.
    def test_keyboard_picks_and_changes(self):
        first, second, _ = self.SCENARIO.options
        with self.saving_artifacts():
            self.open("/family/talk", signed_in=False)
            self.group().get_by_label(first.label).focus()
            self.page.keyboard.press("Space")
            self.assert_only_shows(first)
            self.page.keyboard.press("ArrowDown")
            expect(self.group().get_by_label(second.label)).to_be_focused()
            self.assert_only_shows(second)

    def test_without_javascript_every_explanation_shows_and_fits_a_phone(self):
        with self.saving_artifacts():
            self.open("/family/talk", (320, 640), signed_in=False, java_script_enabled=False)
            for scenario in COMMUNICATION_SCENARIOS:
                for option in scenario.options:
                    with self.subTest(option=option.label):
                        expect(
                            self.group(scenario).get_by_text(option.explanation, exact=True)
                        ).to_be_visible()
            self.assert_fits_a_phone_at_double_text_size("/family/talk without javascript")

    def test_phone_at_double_text_fits_with_big_targets_and_readable_words(self):
        first = self.SCENARIO.options[0]
        with self.saving_artifacts():
            self.open("/family/talk", (320, 640), signed_in=False)
            self.group().get_by_label(first.label).check()
            self.assert_only_shows(first)

            def assert_sizes():
                rem = self.rem()
                for label in self.section().locator("label").all():
                    self.assertGreaterEqual(label.bounding_box()["height"], 44)
                for words in (
                    self.group().locator("legend"),
                    self.group().locator("label").first,
                    self.live().locator("p"),
                ):
                    self.assertGreaterEqual(self.font_size(words), rem)

            assert_sizes()
            self.assert_fits_a_phone_at_double_text_size("/family/talk with a choice made")
            assert_sizes()
            # It fits by more than squeezing: an option's words keep a few characters a line.
            words = self.group().locator("label > span").first
            self.assertGreaterEqual(words.bounding_box()["width"], 3 * self.font_size(words))

    # Nothing moves as the explanation appears, whether or not less motion is asked for.
    def test_explanation_appears_without_animation(self):
        first = self.SCENARIO.options[0]
        with self.saving_artifacts():
            for reduced_motion in ("reduce", "no-preference"):
                with self.subTest(reduced_motion=reduced_motion):
                    self.open("/family/talk", signed_in=False)
                    self.page.emulate_media(reduced_motion=reduced_motion)
                    self.group().get_by_label(first.label).check()
                    expect(self.live()).to_have_text(first.explanation)
                    self.assertEqual(
                        self.live().evaluate("el => el.getAnimations({subtree: true}).length"), 0
                    )

    # Old links: the script folds the scenarios above these after the page opens, and the jump
    # still lands on its section.
    def test_old_links_land_on_their_sections(self):
        with self.saving_artifacts():
            # Readability batch 2: aid-title went to the hearing aids page.
            for path, anchor in (
                ("/family/hearing-aids", "aid-title"),
                ("/family", "urgent-title"),
            ):
                with self.subTest(anchor=anchor):
                    self.open(f"{path}#{anchor}", signed_in=False)
                    wait_until(self.page, LANDED_UNDER_THE_HEADER, arg=anchor)


class FamilyReluctantTest(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """#429 (spec #426): 長輩不肯去怎麼說 in a real browser. Every situation is in the page from the
    server; the script folds them away and shows the chosen one."""

    PATH = "/family/reluctant"
    SITUATIONS = RELUCTANT_SITUATIONS.options

    def group(self):
        return self.main().get_by_role("group", name=RELUCTANT_SITUATIONS.prompt)

    def live(self):
        return self.group().locator('[aria-live="polite"]')

    def assert_shows(self, chosen):
        """The chosen situation's words, its things to try and avoid and next steps, read out from
        the live region; nothing of the others is on screen."""
        for option in self.SITUATIONS:
            with self.subTest(option=option.label):
                for words in (option.explanation, *option.try_saying, *option.avoid_saying):
                    shown = self.group().get_by_text(words, exact=True).locator("visible=true")
                    expect(shown).to_have_count(1 if option is chosen else 0)
        # #469 (the #468 mockup): bold labels, not section titles.
        for label in ("可以試的說法", "容易有反效果的說法", "下一步"):
            expect(self.live().get_by_text(label, exact=True)).to_be_visible()
        for words, _ in chosen.next_steps:
            expect(self.live().get_by_role("link", name=words)).to_be_visible()

    # From the zone's entry, to a pick and a change of mind, on to a next step and the way back.
    def test_walks_from_the_zone_home_to_a_situation_and_back(self):
        first, second, third = self.SITUATIONS
        with self.saving_artifacts():
            self.open("/family", signed_in=False)
            self.main().get_by_role("navigation", name="專區內容").get_by_role(
                "link", name=re.compile("長輩不肯去怎麼說")
            ).click()
            expect(self.page).to_have_url(f"{self.live_server_url}{self.PATH}")
            expect(self.main().get_by_role("heading", level=1)).to_have_text("長輩不肯去怎麼說")
            current = self.page.get_by_role("navigation", name="主要導覽").locator(
                '[aria-current="page"]'
            )
            expect(current).to_have_text("了解")
            expect(self.live()).to_have_text("")
            expect(
                self.group().get_by_text(first.explanation, exact=True).locator("visible=true")
            ).to_have_count(0)

            self.group().get_by_label(second.label).check()
            self.assert_shows(second)
            self.group().get_by_label(first.label).check()
            self.assert_shows(first)

            self.group().get_by_label(third.label).check()
            self.assert_shows(third)
            self.live().get_by_role("link", name=third.next_steps[0][0]).click()
            expect(self.page).to_have_url(f"{self.live_server_url}/guide")

            self.page.goto(f"{self.live_server_url}{self.PATH}")
            expect(self.main().get_by_text("內容查核於 2026/11/06。")).to_be_visible()
            self.main().get_by_role("link", name="回到家人專區").click()
            expect(self.page).to_have_url(f"{self.live_server_url}/family")

    def test_keyboard_picks_and_changes(self):
        first, second, _ = self.SITUATIONS
        with self.saving_artifacts():
            self.open(self.PATH, signed_in=False)
            self.group().get_by_label(first.label).focus()
            self.page.keyboard.press("Space")
            self.assert_shows(first)
            self.page.keyboard.press("ArrowDown")
            expect(self.group().get_by_label(second.label)).to_be_focused()
            self.assert_shows(second)

    def test_without_javascript_everything_shows_and_fits_a_phone(self):
        with self.saving_artifacts():
            self.open(self.PATH, (320, 640), signed_in=False, java_script_enabled=False)
            for option in self.SITUATIONS:
                for words in (option.explanation, *option.try_saying, *option.avoid_saying):
                    with self.subTest(words=words):
                        expect(self.group().get_by_text(words, exact=True)).to_be_visible()
                for words, _ in option.next_steps:
                    with self.subTest(words=words):
                        expect(self.group().get_by_role("link", name=words).first).to_be_visible()
            self.assert_fits_a_phone_at_double_text_size(f"{self.PATH} without javascript")

    def test_phone_at_double_text_fits_with_big_targets_and_readable_words(self):
        chosen = self.SITUATIONS[1]
        with self.saving_artifacts():
            self.open(self.PATH, (320, 640), signed_in=False)
            self.group().get_by_label(chosen.label).check()
            self.assert_shows(chosen)

            def assert_sizes():
                rem = self.rem()
                targets = (
                    *self.group().locator("label").all(),
                    *self.live().get_by_role("link").all(),
                    self.main().get_by_role("link", name="回到家人專區"),
                )
                for target in targets:
                    self.assertGreaterEqual(target.bounding_box()["height"], 44)
                for words in (
                    self.group().locator("legend"),
                    self.group().locator("label").first,
                    self.live().locator("p:not(.part-label)"),
                    # #469: bold labels, not section titles.
                    self.live().locator(".part-label").first,
                    self.live().locator("li").first,
                    self.live().get_by_role("link").first,
                ):
                    self.assertGreaterEqual(self.font_size(words), rem)

            assert_sizes()
            self.assert_fits_a_phone_at_double_text_size(f"{self.PATH} with a situation picked")
            assert_sizes()
            # It fits by more than squeezing: the words keep a few characters a line.
            for words in (
                self.group().locator("label > span").first,
                self.live().locator("li").first,
                self.live().locator(".link-card-title").first,
            ):
                self.assertGreaterEqual(words.bounding_box()["width"], 3 * self.font_size(words))


class FamilyHearingAidsTest(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """#433 (spec #426): 助聽器怪怪的 in a real browser. Every problem is in the page from the
    server; the script folds them away and shows the chosen one."""

    PATH = "/family/hearing-aids"
    URGENT, NO_SOUND, *_ = HEARING_AID_PROBLEMS.options

    def group(self):
        return self.main().get_by_role("group", name=HEARING_AID_PROBLEMS.prompt)

    def live(self):
        return self.group().locator('[aria-live="polite"]')

    def problem_lines(self, option):
        return [line for _, lines in option.sections for line in lines]

    def assert_shows(self, chosen):
        """The chosen problem's lines, read out from the live region; none of the others'."""
        for option in HEARING_AID_PROBLEMS.options:
            for words in self.problem_lines(option):
                with self.subTest(words=words):
                    shown = self.group().get_by_text(words, exact=True).locator("visible=true")
                    expect(shown).to_have_count(1 if option is chosen else 0)
        for title, lines in chosen.sections:
            # #469: a bold label, not a section title.
            expect(self.live().get_by_text(title, exact=True)).to_be_visible()
            for words in lines:
                expect(self.live().get_by_text(words, exact=True)).to_be_visible()

    # From the zone's entry, to a pick and a change of mind, on to the doctor and the way back.
    def test_walks_from_the_zone_home_to_a_problem_and_on_to_a_doctor(self):
        with self.saving_artifacts():
            self.open("/family", signed_in=False)
            self.main().get_by_role("navigation", name="專區內容").get_by_role(
                "link", name=re.compile("怪怪的怎麼辦")
            ).click()
            expect(self.page).to_have_url(f"{self.live_server_url}{self.PATH}")
            expect(self.main().get_by_role("heading", level=1)).to_have_text("助聽器")
            current = self.page.get_by_role("navigation", name="主要導覽").locator(
                '[aria-current="page"]'
            )
            expect(current).to_have_text("了解")
            expect(self.live()).to_have_text("")
            self.assert_nothing_shown()

            self.group().get_by_label(self.NO_SOUND.label).check()
            self.assert_shows(self.NO_SOUND)
            expect(self.live().get_by_role("link", name=self.NO_SOUND.links[0][0])).to_be_visible()

            self.group().get_by_label(self.URGENT.label).check()
            self.assert_shows(self.URGENT)
            expect(self.live().get_by_text(self.URGENT.urgent, exact=True)).to_be_visible()
            expect(self.live().locator(".part-label")).to_have_count(0)
            self.live().get_by_role("link", name="什麼時候要馬上就醫").click()
            expect(self.page).to_have_url(f"{self.live_server_url}/family#urgent-title")

            self.page.goto(f"{self.live_server_url}{self.PATH}")
            expect(self.main().get_by_text("內容查核於 2026/11/14。")).to_be_visible()
            self.main().get_by_role("link", name="回到家人專區").click()
            expect(self.page).to_have_url(f"{self.live_server_url}/family")

    def assert_nothing_shown(self):
        for option in HEARING_AID_PROBLEMS.options:
            for words in self.problem_lines(option):
                shown = self.group().get_by_text(words, exact=True).locator("visible=true")
                expect(shown).to_have_count(0)

    def test_keyboard_picks_and_changes(self):
        with self.saving_artifacts():
            self.open(self.PATH, signed_in=False)
            self.group().get_by_label(self.URGENT.label).focus()
            self.page.keyboard.press("Space")
            expect(self.live().get_by_text(self.URGENT.urgent, exact=True)).to_be_visible()
            self.page.keyboard.press("ArrowDown")
            expect(self.group().get_by_label(self.NO_SOUND.label)).to_be_focused()
            self.assert_shows(self.NO_SOUND)

    def test_without_javascript_everything_shows_and_fits_a_phone(self):
        with self.saving_artifacts():
            self.open(self.PATH, (320, 640), signed_in=False, java_script_enabled=False)
            expect(self.group().get_by_text(self.URGENT.urgent, exact=True)).to_be_visible()
            for option in HEARING_AID_PROBLEMS.options:
                for words in self.problem_lines(option):
                    with self.subTest(words=words):
                        expect(self.group().get_by_text(words, exact=True)).to_be_visible()
            self.assert_fits_a_phone_at_double_text_size(f"{self.PATH} without javascript")

    def test_phone_at_double_text_fits_with_big_targets_and_readable_words(self):
        with self.saving_artifacts():
            self.open(self.PATH, (320, 640), signed_in=False)
            self.group().get_by_label(self.NO_SOUND.label).check()
            self.assert_shows(self.NO_SOUND)

            def assert_sizes():
                rem = self.rem()
                targets = (
                    *self.group().locator("label").all(),
                    *self.live().get_by_role("link").all(),
                    self.main().get_by_role("link", name="「助聽器的種類與價格」"),
                    *self.main()
                    .get_by_role("navigation", name="這一頁的內容")
                    .get_by_role("link")
                    .all(),
                    self.main().get_by_role("link", name="回到家人專區"),
                )
                for target in targets:
                    self.assertGreaterEqual(target.bounding_box()["height"], 44)
                for words in (
                    self.main().get_by_text("各廠牌的按鍵"),
                    self.group().locator("legend"),
                    self.group().locator("label").first,
                    self.live().locator(".part-label").first,
                    self.live().locator("li").first,
                    self.live().get_by_role("link").first,
                ):
                    self.assertGreaterEqual(self.font_size(words), rem)

            assert_sizes()
            self.assert_fits_a_phone_at_double_text_size(f"{self.PATH} with a problem picked")
            assert_sizes()
            # It fits by more than squeezing: the words keep a few characters a line.
            for words in (
                self.group().locator("label > span").first,
                self.live().locator("li").first,
                self.live().locator(".link-card-title").first,
            ):
                self.assertGreaterEqual(words.bounding_box()["width"], 3 * self.font_size(words))

    def test_urgent_words_and_link_fit_a_phone_at_double_text_size(self):
        with self.saving_artifacts():
            self.open(self.PATH, (320, 640), signed_in=False)
            self.group().get_by_label(self.URGENT.label).check()
            self.assert_fits_a_phone_at_double_text_size(f"{self.PATH} with the urgent one picked")
            link = self.live().get_by_role("link")
            self.assertGreaterEqual(link.bounding_box()["height"], 44)
            words = self.live().get_by_text(self.URGENT.urgent, exact=True)
            self.assertGreaterEqual(self.font_size(words), self.rem())


class FamilyVisitsTest(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """#430 (spec #426): 陪診清單 in a real browser: ticks stay on the page until it reloads,
    nothing is sent or kept, and the page prints with them."""

    PATH = "/family/visits"
    ITEMS = (
        *VISIT_BRING,
        *(question for _, questions in VISIT_QUESTIONS for question in questions),
    )
    STORED = "JSON.stringify([{...localStorage}, {...sessionStorage}])"

    def check(self, words):
        return self.main().get_by_role("checkbox", name=words, exact=True)

    def assert_prints_only_the_list(self):
        """On paper: the list and reminder, without the site's bars or what is for the screen."""
        for bar in (
            self.page.locator(".site-header"),
            self.page.get_by_role("navigation", name="主要導覽"),
            self.page.locator("footer"),
            self.main().get_by_role("link", name="回到家人專區"),
            self.main().get_by_role("link", name="看九號表的流程"),
            self.main().get_by_role("link", name=re.compile("補助檢核")),
            self.main().get_by_role("button", name="列印或存成 PDF"),
            self.main().get_by_text("勾選不會留下，可以列印帶去。"),
        ):
            expect(bar).to_be_hidden()
        expect(self.main().get_by_role("heading", level=1)).to_have_text("陪診與代辦")
        expect(self.main().get_by_text("一定要先拿到核定通知再買")).to_be_visible()
        expect(self.main().get_by_text("內容查核於 2026/10/22。")).to_be_visible()

    def test_print_button_opens_printing(self):
        with self.saving_artifacts():
            self.open(self.PATH, signed_in=False)
            self.page.evaluate("window.print = () => { window.printAsked = true; }")
            self.main().get_by_role("button", name="列印或存成 PDF").click()
            self.assertTrue(self.page.evaluate("window.printAsked"))

    def test_reminder_link_is_tall_enough_to_tap(self):
        with self.saving_artifacts():
            self.open(self.PATH, signed_in=False)
            link = self.main().get_by_role("link", name="看九號表的流程")
            self.assertGreaterEqual(link.bounding_box()["height"], 44)

    # From the zone's entry to ticks and the printed page: every item, the ticked ones ticked.
    def test_walks_from_the_zone_home_to_ticking_and_printing(self):
        ticked = (VISIT_BRING[0], VISIT_QUESTIONS[2][1][1])
        with self.saving_artifacts():
            self.open("/family", signed_in=False)
            self.main().get_by_role("navigation", name="專區內容").get_by_role(
                "link", name=re.compile("陪診與代辦")
            ).click()
            expect(self.page).to_have_url(f"{self.live_server_url}{self.PATH}")
            expect(self.main().get_by_role("heading", level=1)).to_have_text("陪診與代辦")
            current = self.page.get_by_role("navigation", name="主要導覽").locator(
                '[aria-current="page"]'
            )
            expect(current).to_have_text("了解")
            expect(self.main().get_by_role("checkbox")).to_have_count(12)
            for words in self.ITEMS:
                with self.subTest(words=words):
                    expect(self.check(words)).not_to_be_checked()

            # Every group has a name for screen readers.
            for name in ("要帶的東西", "想問聽力師的問題", "適不適合", "價格與保固", "補助"):
                with self.subTest(group=name):
                    expect(self.main().get_by_role("group", name=name, exact=True)).to_be_visible()

            for words in ticked:
                self.check(words).check()

            self.page.emulate_media(media="print")
            self.assert_prints_only_the_list()
            for words in self.ITEMS:
                with self.subTest(words=words):
                    expect(self.check(words)).to_be_visible()
                    if words in ticked:
                        expect(self.check(words)).to_be_checked()
                    else:
                        expect(self.check(words)).not_to_be_checked()

            self.page.emulate_media(media="screen")
            self.main().get_by_role("link", name="回到家人專區").click()
            expect(self.page).to_have_url(f"{self.live_server_url}/family")

    # On paper a tick can be seen: the same box, looked at before and after, is drawn differently.
    def test_a_tick_shows_on_the_printed_page(self):
        with self.saving_artifacts():
            self.open(self.PATH, signed_in=False)
            box = self.check(VISIT_BRING[0])
            self.page.emulate_media(media="print")
            empty = box.screenshot()
            box.check()
            box.blur()
            self.assertNotEqual(box.screenshot(), empty)

    # A real reload, in Chromium: browsers can put a form's values back on their own.
    def test_ticks_are_gone_after_a_reload_and_nothing_was_sent_or_kept(self):
        with self.saving_artifacts():
            self.open(self.PATH, signed_in=False)
            stored = self.page.evaluate(self.STORED)
            cookies = self.context.cookies()
            sent = []
            self.page.on("request", lambda request: sent.append(request.url))

            for words in self.ITEMS:
                self.check(words).check()
            self.assertEqual(sent, [])
            self.assertEqual(self.page.evaluate(self.STORED), stored)
            self.assertEqual(self.context.cookies(), cookies)

            self.page.reload()
            self.page.wait_for_load_state("load")
            for words in self.ITEMS:
                with self.subTest(words=words):
                    expect(self.check(words)).not_to_be_checked()
            self.assertEqual(self.page.evaluate(self.STORED), stored)
            self.assertEqual(self.context.cookies(), cookies)

    # Where Chromium does put a page's boxes back on its own, without autocomplete="off": leaving
    # and pressing back. (Playwright's browser has no back-forward cache, which keeps a whole page.)
    def test_ticks_are_gone_after_leaving_and_coming_back(self):
        words = VISIT_BRING[0]
        with self.saving_artifacts():
            self.open(self.PATH, signed_in=False)
            self.check(words).check()
            self.main().get_by_role("link", name="回到家人專區").click()
            expect(self.page).to_have_url(f"{self.live_server_url}/family")
            self.page.go_back()
            expect(self.page).to_have_url(f"{self.live_server_url}{self.PATH}")
            self.page.wait_for_load_state("load")
            expect(self.check(words)).not_to_be_checked()

    # Tapping the words ticks too, and a second tap takes it off.
    def test_the_words_tick_and_untick_their_box(self):
        words = VISIT_BRING[1]
        with self.saving_artifacts():
            self.open(self.PATH, signed_in=False)
            self.main().locator("label", has_text=words).click()
            expect(self.check(words)).to_be_checked()
            self.main().locator("label", has_text=words).click()
            expect(self.check(words)).not_to_be_checked()

    def test_keyboard_ticks_and_moves_on(self):
        with self.saving_artifacts():
            self.open(self.PATH, signed_in=False)
            self.check(VISIT_BRING[0]).focus()
            self.page.keyboard.press("Space")
            expect(self.check(VISIT_BRING[0])).to_be_checked()
            self.page.keyboard.press("Tab")
            expect(self.check(VISIT_BRING[1])).to_be_focused()

    def test_without_javascript_it_ticks_and_prints(self):
        words = VISIT_BRING[0]
        with self.saving_artifacts():
            self.open(self.PATH, (320, 640), signed_in=False, java_script_enabled=False)
            self.check(words).check()
            self.page.emulate_media(media="print")
            self.assert_prints_only_the_list()
            expect(self.check(words)).to_be_checked()

    def test_phone_at_double_text_fits_with_big_targets_and_readable_words(self):
        with self.saving_artifacts():
            self.open(self.PATH, (320, 640), signed_in=False)
            self.check(VISIT_BRING[0]).check()

            def assert_sizes():
                rem = self.rem()
                for target in (
                    *self.main().locator("label").all(),
                    self.main().get_by_role("link", name="回到家人專區"),
                ):
                    self.assertGreaterEqual(target.bounding_box()["height"], 44)
                for words in (
                    *self.main().locator("legend").all(),
                    *self.main().locator("label").all(),
                    self.main().get_by_text("勾選不會留下，可以列印帶去。"),
                    self.main().locator(".tip-box"),
                ):
                    self.assertGreaterEqual(self.font_size(words), rem)

            assert_sizes()
            self.assert_fits_a_phone_at_double_text_size(f"{self.PATH} with a tick")
            assert_sizes()
            # It fits by more than squeezing: the words keep a few characters a line.
            for words in self.main().locator("label > span").all():
                self.assertGreaterEqual(words.bounding_box()["width"], 3 * self.font_size(words))


class FamilyDeadlinesTest(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """#432 (spec #426): 期限試算 in a real browser: the real form (with its CSRF token) sends the
    days by POST, the results come back on the same page, and the page prints with them."""

    PATH = "/family/visits/deadlines"
    # Worked out by hand. 2020 is long past, so it also says the deadline has passed.
    NOTICE_ON = "2020-08-31"
    NOTICE_RESULT = "購買並請款的期限：2021/02/28（收到核定通知後 6 個月內）。"
    PASSED = "這個日期已過，請向公所或聽力師確認。"

    def field(self, label):
        return self.main().get_by_label(label, exact=True)

    def send(self):
        self.main().get_by_role("button", name="試算", exact=True).click()
        self.page.wait_for_load_state("load")

    def assert_prints_only_the_results(self):
        for bar in (
            self.page.locator(".site-header"),
            self.page.get_by_role("navigation", name="主要導覽"),
            self.page.locator("footer"),
            self.main().locator("form"),
            self.main().get_by_role("link", name="回到家人專區"),
            self.main().get_by_role("button", name="列印或存成 PDF"),
            self.main().get_by_text("輸入手上有的日期"),
        ):
            expect(bar).to_be_hidden()
        expect(self.main().get_by_role("heading", level=1)).to_have_text("期限試算")
        expect(self.main().get_by_text(self.NOTICE_RESULT)).to_be_visible()
        expect(self.main().get_by_text(self.PASSED)).to_be_visible()
        expect(self.main().get_by_text("實際期限以主管機關的通知為準")).to_be_visible()
        expect(self.main().get_by_text("內容查核於 2026/10/22。")).to_be_visible()

    # From the checklist's entry through the real form to the results and the printed page.
    def test_walks_from_the_visits_page_to_results_and_printing(self):
        with self.saving_artifacts():
            self.open("/family/visits", signed_in=False)
            self.main().get_by_role("link", name=re.compile("期限試算")).click()
            expect(self.page).to_have_url(f"{self.live_server_url}{self.PATH}")
            expect(self.main().get_by_role("heading", level=1)).to_have_text("期限試算")
            current = self.page.get_by_role("navigation", name="主要導覽").locator(
                '[aria-current="page"]'
            )
            expect(current).to_have_text("了解")
            expect(self.main().get_by_role("button", name="列印或存成 PDF")).to_have_count(0)

            self.field("收到核定通知日期").fill(self.NOTICE_ON)
            self.send()

            # The days stay out of the address, and only the one given is answered.
            expect(self.page).to_have_url(f"{self.live_server_url}{self.PATH}")
            expect(self.main().get_by_text(self.NOTICE_RESULT)).to_be_visible()
            expect(self.main().get_by_text(self.PASSED)).to_have_count(1)
            expect(self.main().get_by_text("九號表有效到")).to_have_count(0)
            expect(self.main().get_by_text("二十五號表可以做的日期")).to_have_count(0)
            expect(self.field("收到核定通知日期")).to_have_value(self.NOTICE_ON)
            expect(self.main().locator("#error-summary")).to_have_count(0)

            self.page.emulate_media(media="print")
            self.assert_prints_only_the_results()
            self.page.emulate_media(media="screen")

            self.main().get_by_role("link", name="回到家人專區").click()
            expect(self.page).to_have_url(f"{self.live_server_url}/family")

    def test_print_button_opens_printing(self):
        with self.saving_artifacts():
            self.open(self.PATH, signed_in=False)
            self.field("開始配戴日期").fill(self.NOTICE_ON)
            self.send()
            self.page.evaluate("window.print = () => { window.printAsked = true; }")
            self.main().get_by_role("button", name="列印或存成 PDF").click()
            self.assertTrue(self.page.evaluate("window.printAsked"))

    def test_errors_take_the_focus_and_the_dates_stay(self):
        tomorrow = (timezone.localdate() + timedelta(days=1)).isoformat()
        summary = "#error-summary"
        with self.saving_artifacts():
            self.open(self.PATH, signed_in=False)
            self.send()
            expect(self.page.locator(summary)).to_be_focused()
            expect(self.page.locator(summary)).to_have_text("請至少填一個日期。")

            self.field("九號表開立日期").fill(self.NOTICE_ON)
            self.field("開始配戴日期").fill(tomorrow)
            self.send()
            expect(self.page.locator(summary)).to_be_focused()
            expect(self.page.locator(summary)).to_contain_text("這個日期不能是未來。")
            expect(self.field("九號表開立日期")).to_have_value(self.NOTICE_ON)
            expect(self.field("開始配戴日期")).to_have_value(tomorrow)
            expect(self.main().get_by_text("試算結果")).to_have_count(0)

            # The summary's link leads to the date to change, tall enough to tap.
            link = self.page.locator(summary).get_by_role("link", name="開始配戴日期")
            self.assertGreaterEqual(link.bounding_box()["height"], 44)
            link.click()
            expect(self.field("開始配戴日期")).to_be_focused()

    def test_without_javascript_it_answers_and_prints(self):
        with self.saving_artifacts():
            self.open(self.PATH, (320, 640), signed_in=False, java_script_enabled=False)
            self.field("收到核定通知日期").fill(self.NOTICE_ON)
            self.send()
            expect(self.main().get_by_text(self.NOTICE_RESULT)).to_be_visible()
            self.page.emulate_media(media="print")
            self.assert_prints_only_the_results()

    def test_nothing_is_left_after_going_back_or_in_the_browser(self):
        stored = "JSON.stringify([{...localStorage}, {...sessionStorage}])"
        with self.saving_artifacts():
            self.open(self.PATH, signed_in=False)
            before = self.page.evaluate(stored)
            self.field("收到核定通知日期").fill(self.NOTICE_ON)
            self.send()
            expect(self.main().get_by_text(self.NOTICE_RESULT)).to_be_visible()
            self.assertEqual(self.page.evaluate(stored), before)
            self.assertEqual(
                [cookie["name"] for cookie in self.context.cookies()],
                [settings.CSRF_COOKIE_NAME],
            )

            self.page.go_back()
            self.page.wait_for_load_state("load")
            expect(self.field("收到核定通知日期")).to_have_value("")
            expect(self.main().get_by_text(self.NOTICE_RESULT)).to_have_count(0)

    def test_phone_at_double_text_fits_with_big_targets_and_readable_words(self):
        def assert_sizes():
            rem = self.rem()
            for target in (
                *self.main().locator("input[type=date]").all(),
                self.main().get_by_role("button", name="試算", exact=True),
                self.main().get_by_role("button", name="列印或存成 PDF"),
                self.main().get_by_role("link", name="回到家人專區"),
            ):
                self.assertGreaterEqual(target.bounding_box()["height"], 44)
            for words in (
                *self.main().locator("label").all(),
                *self.main().locator("input[type=date]").all(),
                self.main().get_by_text(self.NOTICE_RESULT),
                self.main().get_by_text(self.PASSED),
                self.main().get_by_text("實際期限以主管機關的通知為準"),
                self.main().get_by_text("輸入手上有的日期"),
            ):
                self.assertGreaterEqual(self.font_size(words), rem)

        with self.saving_artifacts():
            self.open(self.PATH, (320, 640), signed_in=False)
            self.assert_fits_a_phone_at_double_text_size(self.PATH)
            self.double_text(False)
            self.field("收到核定通知日期").fill(self.NOTICE_ON)
            self.send()
            assert_sizes()
            self.assert_fits_a_phone_at_double_text_size(f"{self.PATH} with results")
            assert_sizes()
            self.field("收到核定通知日期").fill("")
            self.send()
            self.assert_fits_a_phone_at_double_text_size(f"{self.PATH} with an error")

    def test_the_visits_entry_stays_off_the_printed_checklist(self):
        with self.saving_artifacts():
            self.open("/family/visits", signed_in=False)
            entry = self.main().get_by_role("link", name=re.compile("期限試算"))
            expect(entry).to_be_visible()
            self.assertGreaterEqual(entry.bounding_box()["height"], 44)
            self.page.emulate_media(media="print")
            expect(entry).to_be_hidden()

    def test_the_form_25_chapter_leads_here(self):
        with self.saving_artifacts():
            self.open("/guide/form-25", signed_in=False)
            link = self.main().get_by_role("link", name="期限試算", exact=True)
            self.assertGreaterEqual(link.bounding_box()["height"], 44)
            self.assert_fits_a_phone_at_double_text_size("/guide/form-25", width=390)
            self.assertGreaterEqual(link.bounding_box()["height"], 44)
            link.click()
            expect(self.page).to_have_url(f"{self.live_server_url}{self.PATH}")


class FamilySubsidyCheckTest(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """#431 (spec #426): 補助檢核 in a real browser: the real form, the summary's focus, paper."""

    PATH = "/family/visits/subsidy"
    IN_PLACE: ClassVar[dict[int, str]] = {
        1: "聽覺機能（第二類 b230、s260，或舊制 02）",
        2: "是",
        3: "有九號表，還沒到公所申請",
        4: "還沒買",
        5: "沒有",
    }

    def radio(self, number, words):
        return self.main().locator(f"#question-{number}").get_by_role("radio", name=words)

    def fill(self, answers):
        for number, words in answers.items():
            self.radio(number, words).check()

    def send(self, answers):
        self.fill(answers)
        self.main().get_by_role("button", name="送出").click()
        self.page.wait_for_load_state("load")

    def assert_every_target_is_big_enough(self):
        for target in (
            *self.main().locator("label").all(),
            *self.main().locator("a:not(.family-sources a)").all(),
            *self.main().get_by_role("button").all(),
        ):
            self.assertGreaterEqual(target.bounding_box()["height"], 44)

    # From the checklist page's card to what is still missing, by the real form and its CSRF token.
    def test_walks_from_the_visits_page_to_what_is_missing(self):
        with self.saving_artifacts():
            self.open("/family/visits", signed_in=False)
            self.main().get_by_role("link", name=re.compile("補助檢核")).click()
            expect(self.page).to_have_url(f"{self.live_server_url}{self.PATH}")
            expect(self.main().get_by_role("heading", level=1)).to_have_text("補助檢核")
            current = self.page.get_by_role("navigation", name="主要導覽").locator(
                '[aria-current="page"]'
            )
            expect(current).to_have_text("了解")
            expect(self.main().get_by_role("button", name="列印或存成 PDF")).to_have_count(0)

            sent = []
            self.page.on("request", lambda request: sent.append(request))
            self.send({**self.IN_PLACE, 1: "上面兩種都沒有"})

            # The answers went in the POST's body: the address is still the page's own.
            self.assertEqual(sent[0].method, "POST")
            self.assertEqual(sent[0].url, f"{self.live_server_url}{self.PATH}")
            expect(self.page).to_have_url(f"{self.live_server_url}{self.PATH}")
            expect(self.main().get_by_text("下面這些要先辦好或確認。")).to_be_visible()
            # #469: the groups are bold labels, not section titles.
            expect(self.main().get_by_text("還缺", exact=True)).to_be_visible()
            expect(self.main().get_by_text("才能申請這項補助")).to_be_visible()
            expect(self.main().get_by_role("link", name="沒有身障證明怎麼辦？")).to_have_attribute(
                "href", "/guide/form-9#without-certificate"
            )
            # Still missing a certificate: the step to apply, with its link, waits for it.
            expect(self.main().get_by_text("帶申請表")).to_have_count(0)
            expect(self.main().get_by_role("link", name="期限試算")).to_have_count(0)
            # The form stays under the result, as it was answered, folded into 改答案，再檢核一次
            # (#469); opened, its 送出 is a blue outline, print the one solid button.
            fold = self.main().locator("details", has_text="改答案，再檢核一次")
            expect(fold.locator("fieldset").first).to_be_hidden()
            fold.locator("summary").click()
            for number, words in {**self.IN_PLACE, 1: "上面兩種都沒有"}.items():
                with self.subTest(question=number):
                    expect(self.radio(number, words)).to_be_checked()

            # Changing an answer changes the result.
            self.send({1: self.IN_PLACE[1]})
            expect(
                self.main().get_by_text("可以去申請，是否補助以主管機關核定為準。")
            ).to_be_visible()
            expect(self.main().get_by_text("還缺", exact=True)).to_have_count(0)

            self.main().get_by_role("link", name="回到家人專區").click()
            expect(self.page).to_have_url(f"{self.live_server_url}/family")

    def test_unanswered_questions_stay_on_the_page_with_focus_on_the_summary(self):
        with self.saving_artifacts():
            self.open(self.PATH, signed_in=False)
            self.send({1: self.IN_PLACE[1], 4: self.IN_PLACE[4]})

            expect(self.page).to_have_url(f"{self.live_server_url}{self.PATH}")
            summary = self.page.locator("#error-summary")
            expect(summary).to_be_focused()
            expect(summary).to_contain_text("還有 3 題沒有回答")
            expect(self.main().get_by_text("檢核結果")).to_have_count(0)
            expect(self.radio(1, self.IN_PLACE[1])).to_be_checked()
            expect(self.radio(4, self.IN_PLACE[4])).to_be_checked()

            # The summary's links lead to the questions, which say so themselves.
            summary.get_by_role("link", name="第 3 題").click()
            expect(self.page).to_have_url(re.compile(r"#question-3$"))
            expect(self.page.locator("#question-3")).to_be_focused()
            expect(self.page.locator("#question-3").get_by_text("這一題還沒有回答")).to_be_visible()

    # No script needed for any of it, the summary's focus included.
    def test_without_javascript_it_answers_and_points_out_what_is_unanswered(self):
        with self.saving_artifacts():
            self.open(self.PATH, signed_in=False, java_script_enabled=False)
            self.send({1: self.IN_PLACE[1]})
            expect(self.page.locator("#error-summary")).to_be_focused()
            expect(self.page.locator("#error-summary")).to_contain_text("還有 4 題沒有回答")
            expect(self.radio(1, self.IN_PLACE[1])).to_be_checked()

            self.send(self.IN_PLACE)
            expect(
                self.main().get_by_text("可以去申請，是否補助以主管機關核定為準。")
            ).to_be_visible()

    def test_opening_the_page_again_shows_no_answers_and_nothing_was_stored(self):
        stored = "JSON.stringify([{...localStorage}, {...sessionStorage}])"
        with self.saving_artifacts():
            self.open(self.PATH, signed_in=False)
            before = self.page.evaluate(stored)
            self.send(self.IN_PLACE)
            self.assertEqual(self.page.evaluate(stored), before)
            self.assertEqual([cookie["name"] for cookie in self.context.cookies()], ["csrftoken"])
            self.page.goto(f"{self.live_server_url}{self.PATH}")
            self.page.wait_for_load_state("load")
            expect(self.main().get_by_role("radio", checked=True)).to_have_count(0)
            expect(self.main().get_by_text("檢核結果")).to_have_count(0)

    def test_the_result_prints_whole_without_the_form_or_the_sites_bars(self):
        with self.saving_artifacts():
            self.open(self.PATH, signed_in=False)
            self.send({**self.IN_PLACE, 1: "上面兩種都沒有", 5: "領過，還沒滿"})
            self.page.evaluate("window.print = () => { window.printAsked = true; }")
            self.main().get_by_role("button", name="列印或存成 PDF").click()
            self.assertTrue(self.page.evaluate("window.printAsked"))

            # #469: the folded sources open for paper (print-button.js), as printing would ask.
            self.page.evaluate("dispatchEvent(new Event('beforeprint'))")
            self.page.emulate_media(media="print")
            for gone in (
                self.page.locator(".site-header"),
                self.page.get_by_role("navigation", name="主要導覽"),
                self.page.locator("footer"),
                self.main().locator("form"),
                self.main().get_by_role("button", name="列印或存成 PDF"),
                self.main().get_by_role("link", name="回到家人專區"),
            ):
                expect(gone).to_be_hidden()
            for shown in (
                "補助檢核",
                "下面這些要先辦好或確認。",
                "還缺",
                "才能申請這項補助",
                "滿 4 年可再申請（12 歲以下每 2 年）。",
                "提醒",
                "一定要先拿到核定通知再買",
                "下一步",
                "申請身障鑑定",
                "看九號表的流程",
                "身心障礙者輔具費用補助辦法",
                "內容查核於 2026/10/23。",
            ):
                with self.subTest(shown=shown):
                    expect(self.main().get_by_text(shown).first).to_be_visible()

    def test_the_form_9_chapter_leads_here_with_a_link_big_enough(self):
        with self.saving_artifacts():
            self.open("/guide/form-9", signed_in=False)
            link = self.main().get_by_role("link", name="補助檢核")
            self.assertGreaterEqual(link.bounding_box()["height"], 44)
            self.assert_fits_a_phone_at_double_text_size("/guide/form-9", width=390)
            self.assertGreaterEqual(link.bounding_box()["height"], 44)
            link.click()
            expect(self.page).to_have_url(f"{self.live_server_url}{self.PATH}")

    def test_phone_at_double_text_fits_with_big_targets_and_readable_words(self):
        def assert_sizes():
            self.assert_every_target_is_big_enough()
            rem = self.rem()
            for words in (
                *self.main().locator("legend, label, h3, li, p").all(),
                *self.main().locator(".question-progress").all(),
            ):
                # Only 出處類 may be smaller, as everywhere (CODING_STANDARDS.md 16).
                # #469: the check date sits just outside the folded sources.
                if not words.evaluate("el => !!el.closest('.family-sources, .guide-checked')"):
                    self.assertGreaterEqual(self.font_size(words), rem)

        with self.saving_artifacts():
            self.open(self.PATH, (320, 640), signed_in=False)
            assert_sizes()
            self.assert_fits_a_phone_at_double_text_size(self.PATH)
            assert_sizes()
            self.double_text(on=False)

            self.send({1: self.IN_PLACE[1]})
            self.assert_fits_a_phone_at_double_text_size(f"{self.PATH} with its summary")
            self.double_text(on=False)

            # Every kind of link and group a result has.
            self.send(
                {
                    **self.IN_PLACE,
                    1: "上面兩種都沒有",
                    2: "不確定",
                    3: "已經收到核定通知",
                }
            )
            assert_sizes()
            self.assert_fits_a_phone_at_double_text_size(f"{self.PATH} with a result")
            assert_sizes()


class SubsidyEstimateTest(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """#775 (spec #774): 補助引導與試算 in a real browser, one question a page by plain POST."""

    PATH = "/guide/subsidy"
    # Spec #774 acceptance 12's case, question by question.
    ANSWERS = (
        ("有聽覺機能的身心障礙證明嗎？", "有"),
        ("補助申請辦到哪一步了？", "已經收到核定公文"),
        ("預計買哪一級的助聽器？", "中階型"),
        ("預計配單耳還是雙耳？", "雙耳"),
        ("戶籍的福利身分是哪一種？", "一般戶"),
    )

    def group(self):
        """The one question in the form (the sources' fold below is a group too)."""
        group = self.main().locator("form").get_by_role("group")
        expect(group).to_have_count(1)
        return group

    def answer(self, title, words):
        expect(self.group()).to_have_accessible_name(re.compile(re.escape(title)))
        self.group().get_by_role("radio", name=words, exact=True).check()
        self.main().get_by_role("button", name="下一題").click()
        self.page.wait_for_load_state("load")

    def assert_every_target_is_big_enough(self):
        for target in (
            *self.main().locator("label").all(),
            *self.main().locator("a:not(.guide-sources a)").all(),
            *self.main().get_by_role("button").all(),
        ):
            self.assertGreaterEqual(target.bounding_box()["height"], 44)

    # Spec #774 acceptance 11, 12, 20: no script, each question alone with focus on its title,
    # 上一題 once, the address the page's own all along, and the result focused at the end.
    def test_walks_to_the_result_without_javascript(self):
        with self.saving_artifacts():
            self.open(self.PATH, signed_in=False, java_script_enabled=False)
            expect(self.main().get_by_role("heading", level=1)).to_have_text("補助引導與試算")
            expect(self.main().get_by_role("button", name="上一題")).to_have_count(0)
            sent = []
            self.page.on("request", lambda request: sent.append(request))

            for number, (title, words) in enumerate(self.ANSWERS[:2], start=1):
                self.answer(title, words)
                expect(self.group()).to_contain_text(f"第 {number + 1} 題")
                expect(self.page.locator("#question-title")).to_be_focused()

            # 上一題 goes back with the answer still chosen.
            self.main().get_by_role("button", name="上一題").click()
            self.page.wait_for_load_state("load")
            expect(self.page.locator("#question-title")).to_have_text(self.ANSWERS[1][0])
            expect(self.page.locator("#question-title")).to_be_focused()
            expect(self.group().get_by_role("radio", name="已經收到核定公文")).to_be_checked()

            for title, words in self.ANSWERS[1:]:
                self.answer(title, words)

            result = self.page.locator("#result-title")
            expect(result).to_be_focused()
            card = self.main().locator(".hero-card")
            expect(card).to_contain_text("10,000 元")
            expect(card).to_contain_text("以實際購買金額為上限，是否補助以主管機關核定為準。")
            expect(card).to_contain_text("6 個月內購買")
            expect(card).to_contain_text("二十五號表")
            expect(card).to_contain_text("18 歲以下或 25 歲以下在學的人另有規定")
            self.assertTrue(sent)
            for request in sent:
                if request.resource_type == "document":
                    self.assertEqual(request.method, "POST")
                    self.assertEqual(request.url, f"{self.live_server_url}{self.PATH}")
            expect(self.page).to_have_url(f"{self.live_server_url}{self.PATH}")

            self.main().get_by_role("link", name="重新試算").click()
            expect(self.group()).to_contain_text("第 1 題")
            expect(self.main().get_by_role("radio", checked=True)).to_have_count(0)

    def test_planning_to_apply_leads_to_the_hospital_list(self):
        with self.saving_artifacts():
            self.open(self.PATH, signed_in=False)
            self.answer(self.ANSWERS[0][0], "打算申請或正在申請鑑定")
            # The owner's pick after #775: not asked how far the application has got.
            for title, words in self.ANSWERS[2:]:
                self.answer(title, words)
            self.main().get_by_role("link", name="看各縣市的鑑定醫院").click()
            expect(self.page).to_have_url(
                f"{self.live_server_url}/guide/assessment#hospitals-title"
            )

    # Spec #774 acceptance 14 (#776): 進階型 is asked one more question, and 是 caps the total.
    def test_advanced_mild_at_65_caps_the_total(self):
        with self.saving_artifacts():
            self.open(self.PATH, signed_in=False)
            for title, words in (
                *self.ANSWERS[:2],
                ("預計買哪一級的助聽器？", "進階型"),
                *self.ANSWERS[3:],
                ("是不是滿 65 歲以後才第一次鑑定為輕度？", "是"),
            ):
                self.answer(title, words)
            expect(self.page.locator("#result-title")).to_be_focused()
            card = self.main().locator(".hero-card")
            expect(card).to_contain_text("10,000 元")
            expect(card).not_to_contain_text("20,000 元")

    # Spec #774 acceptance 16 (#776): without a certificate, one question and then the result.
    def test_no_certificate_leads_to_booking_a_fitting(self):
        with self.saving_artifacts():
            self.open(self.PATH, signed_in=False)
            self.answer(self.ANSWERS[0][0], "沒有")
            self.answer("是不是 65 歲以上（原住民 55 歲以上）的低收入戶？", "不是")
            expect(self.page.locator("#result-title")).to_be_focused()
            card = self.main().locator(".hero-card")
            expect(card).to_contain_text("直接預約聽力師試戴")
            expect(card).not_to_contain_text("預估最高補助")
            card.get_by_role("link", name="看沒有身障證明時").click()
            expect(self.page).to_have_url(
                f"{self.live_server_url}/guide/form-9#without-certificate"
            )

    # #775: readable at 320px and 200% text, a question and the result.
    def test_phone_at_double_text_fits_with_big_targets(self):
        with self.saving_artifacts():
            self.open(self.PATH, (320, 640), signed_in=False)
            self.answer(*self.ANSWERS[0])
            self.assert_every_target_is_big_enough()
            self.assert_fits_a_phone_at_double_text_size(f"{self.PATH} with a question")
            self.assert_every_target_is_big_enough()
            self.double_text(on=False)
            for title, words in self.ANSWERS[1:]:
                self.answer(title, words)
            self.assert_every_target_is_big_enough()
            self.assert_fits_a_phone_at_double_text_size(f"{self.PATH} with a result")
            self.assert_every_target_is_big_enough()


class FamilyAdjustingTest(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """#434 (spec #426): 陪長輩適應 in a real browser: pick a stage, change it, and the survey's
    link under them stays whichever is picked."""

    fixtures = ("questions_fixture.json",)
    PATH = "/family/hearing-aids"
    STARTING, UNUSED, WONT_WEAR = HEARING_AID_STAGES.options
    SURVEY = "配戴效果問卷"

    def group(self):
        return self.main().get_by_role("group", name=HEARING_AID_STAGES.prompt)

    def live(self):
        return self.group().locator('[aria-live="polite"]')

    def survey(self):
        return self.main().get_by_role("link", name=self.SURVEY)

    def stage_lines(self, option):
        return [line for _, lines in option.sections for line in lines]

    def assert_shows(self, chosen):
        """The chosen stage's lines, read out from the live region; none of the others'."""
        for option in HEARING_AID_STAGES.options:
            for words in self.stage_lines(option):
                with self.subTest(words=words):
                    shown = self.group().get_by_text(words, exact=True).locator("visible=true")
                    expect(shown).to_have_count(1 if option is chosen else 0)
        # #469: a bold label, not a section title.
        expect(self.live().get_by_text("您可以做的事", exact=True)).to_be_visible()
        for words in self.stage_lines(chosen):
            expect(self.live().get_by_text(words, exact=True)).to_be_visible()

    def test_picks_a_stage_changes_it_and_goes_on_to_the_survey(self):
        with self.saving_artifacts():
            self.open(self.PATH, signed_in=False)
            current = self.page.get_by_role("navigation", name="主要導覽").locator(
                '[aria-current="page"]'
            )
            expect(current).to_have_text("了解")
            expect(self.live()).to_have_text("")
            expect(self.survey()).to_be_visible()

            self.group().get_by_label(self.STARTING.label).check()
            self.assert_shows(self.STARTING)
            expect(self.survey()).to_be_visible()

            self.group().get_by_label(self.UNUSED.label).check()
            self.assert_shows(self.UNUSED)
            expect(self.survey()).to_be_visible()

            self.survey().click()
            survey = Questionnaire.objects.get(code="ioi-ha")
            expect(self.page).to_have_url(
                f"{self.live_server_url}/login?next=/questionnaire/{survey.pk}"
            )

    def test_stages_link_to_the_talking_tips_and_the_reluctant_page(self):
        with self.saving_artifacts():
            self.open(self.PATH, signed_in=False)
            self.group().get_by_label(self.UNUSED.label).check()
            self.click_mid_screen(self.live().get_by_role("link", name="怎麼跟聽損的家人說話"))
            expect(self.page).to_have_url(f"{self.live_server_url}/family/talk")

            self.page.goto(f"{self.live_server_url}{self.PATH}")
            self.group().get_by_label(self.WONT_WEAR.label).check()
            self.live().get_by_role("link", name="長輩不肯去怎麼說").click()
            expect(self.page).to_have_url(f"{self.live_server_url}/family/reluctant")

    def test_without_javascript_everything_shows_and_fits_a_phone(self):
        with self.saving_artifacts():
            self.open(self.PATH, (320, 640), signed_in=False, java_script_enabled=False)
            for option in HEARING_AID_STAGES.options:
                for words in self.stage_lines(option):
                    with self.subTest(words=words):
                        expect(self.group().get_by_text(words, exact=True)).to_be_visible()
                for words, _ in option.links:
                    expect(self.group().get_by_role("link", name=words)).to_be_visible()
            expect(self.survey()).to_be_visible()
            self.assert_fits_a_phone_at_double_text_size(f"{self.PATH} without javascript")

    def test_phone_at_double_text_fits_with_big_targets_and_readable_words(self):
        with self.saving_artifacts():
            self.open(self.PATH, (320, 640), signed_in=False)
            self.group().get_by_label(self.UNUSED.label).check()
            self.assert_shows(self.UNUSED)

            def assert_sizes():
                rem = self.rem()
                targets = (
                    *self.group().locator("label").all(),
                    self.live().get_by_role("link"),
                    self.main()
                    .get_by_role("navigation", name="這一頁的內容")
                    .get_by_role("link", name="陪長輩適應"),
                    self.survey(),
                )
                for target in targets:
                    self.assertGreaterEqual(target.bounding_box()["height"], 44)
                for words in (
                    self.group().locator("legend"),
                    self.group().locator("label").first,
                    self.live().locator(".part-label").first,
                    self.live().locator("li").first,
                    self.live().get_by_role("link"),
                    self.survey(),
                    self.main().get_by_text("想記錄戴起來的效果"),
                ):
                    self.assertGreaterEqual(self.font_size(words), rem)

            assert_sizes()
            self.assert_fits_a_phone_at_double_text_size(f"{self.PATH} with a stage picked")
            assert_sizes()
            # It fits by more than squeezing: the words keep a few characters a line.
            for words in (
                self.group().locator("label > span").first,
                self.live().locator("li").first,
                self.live().locator(".link-card-title").first,
                self.main().get_by_text("想記錄戴起來的效果"),
            ):
                self.assertGreaterEqual(words.bounding_box()["width"], 3 * self.font_size(words))


class FamilyCareTest(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """#435 (spec #426): 日常保養 in a real browser. Both shapes are in the page from the server;
    the script folds them away and copies the chosen one's steps, boxes and drawings into the live
    region. Ticks stay there until the page reloads or another shape is picked."""

    PATH = "/family/hearing-aids"
    BEHIND_THE_EAR, IN_THE_EAR = HEARING_AID_CARE.options
    STORED = "JSON.stringify([{...localStorage}, {...sessionStorage}])"

    def group(self):
        # 怎麼戴上、拿下 (#504) asks the same question: find it under its own section's title.
        return (
            self.main()
            .get_by_role("region", name="日常保養")
            .get_by_role("group", name=HEARING_AID_CARE.prompt)
        )

    def live(self):
        return self.group().locator('[aria-live="polite"]')

    def shape(self, option):
        return self.group().get_by_label(option.label)

    def boxes(self):
        return self.live().get_by_role("checkbox")

    def assert_shows(self, chosen):
        """The chosen shape's steps, each with its box and drawing; none of the other's. Both
        shapes' 關機收好 has the same words, so count how many of the chosen shape's say them."""
        chosen_words = [step.words for step in chosen.steps]
        for option in HEARING_AID_CARE.options:
            for step in option.steps:
                with self.subTest(words=step.words):
                    shown = self.group().get_by_text(step.words).locator("visible=true")
                    expect(shown).to_have_count(chosen_words.count(step.words))
        for step in chosen.steps:
            expect(self.live()).to_contain_text(f"{step.title}（{step.frequency}）")
            expect(self.live()).to_contain_text(step.words)
        expect(self.boxes()).to_have_count(len(chosen.steps))
        expect(self.live().locator("svg")).to_have_count(len(chosen.steps))

    def assert_no_ticks(self):
        for box in self.boxes().all():
            expect(box).not_to_be_checked()

    # Acceptance 33: from the page's jump link, to a shape, to the other one.
    def test_picking_a_shape_shows_only_its_steps(self):
        with self.saving_artifacts():
            self.open(self.PATH, signed_in=False)
            self.main().get_by_role("navigation", name="這一頁的內容").get_by_role(
                "link", name="日常保養"
            ).click()
            expect(self.page).to_have_url(re.compile("#care-title$"))
            expect(self.live()).to_have_text("")
            expect(self.group().get_by_role("checkbox")).to_have_count(0)

            self.shape(self.BEHIND_THE_EAR).check()
            self.assert_shows(self.BEHIND_THE_EAR)
            expect(self.live().get_by_text(self.IN_THE_EAR.steps_note)).to_have_count(0)

            self.shape(self.IN_THE_EAR).check()
            self.assert_shows(self.IN_THE_EAR)
            expect(self.live().get_by_text(self.IN_THE_EAR.steps_note)).to_be_visible()

            for words in HEARING_AID_CARE_REMINDERS:
                with self.subTest(words=words):
                    expect(self.main().get_by_text(words)).to_be_visible()

    # The other question on the page keeps to itself.
    def test_picking_a_shape_leaves_the_problems_question_alone(self):
        problem = HEARING_AID_PROBLEMS.options[1].label
        with self.saving_artifacts():
            self.open(self.PATH, signed_in=False)
            problems = self.main().get_by_role("group", name=HEARING_AID_PROBLEMS.prompt)
            problems.get_by_label(problem).check()
            self.shape(self.IN_THE_EAR).check()
            expect(problems.get_by_label(problem)).to_be_checked()
            expect(problems.locator('[aria-live="polite"]')).to_contain_text("可以先檢查")
            expect(problems.get_by_role("checkbox")).to_have_count(0)

    # A screen reader hears the words: the drawings are hidden from it, and say nothing.
    def test_drawings_show_in_the_site_blue_and_are_hidden_from_screen_readers(self):
        with self.saving_artifacts():
            self.open(self.PATH, signed_in=False)
            self.shape(self.BEHIND_THE_EAR).check()
            drawings = self.live().locator("svg")
            expect(drawings).to_have_count(5)
            for drawing in drawings.all():
                expect(drawing).to_have_attribute("aria-hidden", "true")
                expect(drawing).to_have_attribute("focusable", "false")
                box = drawing.bounding_box()
                self.assertGreater(box["width"], 100)
                self.assertGreater(box["height"], 60)
                self.assertEqual(
                    self.style(drawing.locator("path").first, "stroke"), "rgb(0, 102, 204)"
                )
            expect(self.live().get_by_role("img")).to_have_count(0)

    # The boxes are copies of what the server sent: a tick and an untick work on the copy.
    def test_boxes_tick_by_box_and_by_words_and_untick(self):
        step = self.BEHIND_THE_EAR.steps[1]
        with self.saving_artifacts():
            self.open(self.PATH, signed_in=False)
            self.shape(self.BEHIND_THE_EAR).check()
            first = self.boxes().first
            first.check()
            expect(first).to_be_checked()
            first.uncheck()
            expect(first).not_to_be_checked()

            self.live().locator("label", has_text=step.words).click()
            expect(self.boxes().nth(1)).to_be_checked()
            self.live().locator("label", has_text=step.words).click()
            expect(self.boxes().nth(1)).not_to_be_checked()

    # Another shape's steps start empty, and so do these when coming back to them.
    def test_ticks_do_not_carry_over_when_the_shape_changes(self):
        with self.saving_artifacts():
            self.open(self.PATH, signed_in=False)
            self.shape(self.BEHIND_THE_EAR).check()
            for box in self.boxes().all():
                box.check()
            self.shape(self.IN_THE_EAR).check()
            expect(self.boxes()).to_have_count(4)
            self.assert_no_ticks()
            self.shape(self.BEHIND_THE_EAR).check()
            expect(self.boxes()).to_have_count(5)
            self.assert_no_ticks()

    # What is folded away cannot be reached: from the shape, Tab goes through the shown boxes alone,
    # and on out of the question.
    def test_keyboard_reaches_only_the_shown_boxes(self):
        in_shown = "document.activeElement.closest('[data-pick-live]') !== null"
        with self.saving_artifacts():
            self.open(self.PATH, signed_in=False)
            self.shape(self.IN_THE_EAR).focus()
            self.page.keyboard.press("Space")
            self.assert_shows(self.IN_THE_EAR)
            for box in self.boxes().all():
                self.page.keyboard.press("Tab")
                expect(box).to_be_focused()
                self.assertTrue(self.page.evaluate(in_shown))
            self.page.keyboard.press("Tab")
            self.assertFalse(self.page.evaluate("document.activeElement.type === 'checkbox'"))
            originals = self.group().locator("[data-pick-explanations] input")
            expect(originals).to_have_count(9)
            for original in originals.all():
                expect(original).to_be_hidden()

    def test_keyboard_changes_the_shape_and_ticks(self):
        with self.saving_artifacts():
            self.open(self.PATH, signed_in=False)
            self.shape(self.BEHIND_THE_EAR).focus()
            self.page.keyboard.press("Space")
            self.page.keyboard.press("ArrowDown")
            expect(self.shape(self.IN_THE_EAR)).to_be_focused()
            self.assert_shows(self.IN_THE_EAR)
            self.page.keyboard.press("Tab")
            self.page.keyboard.press("Space")
            expect(self.boxes().first).to_be_checked()

    # A real reload, in Chromium: browsers can put a form's values back on their own.
    def test_ticks_are_gone_after_a_reload_and_nothing_was_sent_or_kept(self):
        with self.saving_artifacts():
            self.open(self.PATH, signed_in=False)
            stored = self.page.evaluate(self.STORED)
            cookies = self.context.cookies()
            sent = []
            self.page.on("request", lambda request: sent.append(request.url))

            self.shape(self.BEHIND_THE_EAR).check()
            for box in self.boxes().all():
                box.check()
            self.assertEqual(sent, [])
            self.assertEqual(self.page.evaluate(self.STORED), stored)
            self.assertEqual(self.context.cookies(), cookies)

            self.page.reload()
            self.page.wait_for_load_state("load")
            self.shape(self.BEHIND_THE_EAR).check()
            expect(self.boxes()).to_have_count(5)
            self.assert_no_ticks()
            self.assertEqual(self.page.evaluate(self.STORED), stored)
            self.assertEqual(self.context.cookies(), cookies)

    # Where Chromium does put a page's controls back on its own: leaving and pressing back, a moment
    # after the load event. The shape may come back; its steps must not come back ticked.
    def test_ticks_are_gone_after_leaving_and_coming_back(self):
        with self.saving_artifacts():
            self.open(self.PATH, signed_in=False)
            self.shape(self.BEHIND_THE_EAR).check()
            for box in self.boxes().all():
                box.check()
            self.main().get_by_role("link", name="回到家人專區").click()
            expect(self.page).to_have_url(f"{self.live_server_url}/family")
            self.page.go_back()
            expect(self.page).to_have_url(f"{self.live_server_url}{self.PATH}")
            self.page.wait_for_load_state("load")
            self.page.wait_for_timeout(500)
            expect(self.main().locator("input[type=checkbox]:checked")).to_have_count(0)
            self.shape(self.IN_THE_EAR).check()
            expect(self.boxes()).to_have_count(4)
            self.shape(self.BEHIND_THE_EAR).check()
            expect(self.boxes()).to_have_count(5)
            self.assert_no_ticks()

    # With no script the ticks are on the boxes the server sent, which the browser could put back.
    def test_without_javascript_ticks_are_gone_after_leaving_and_coming_back(self):
        with self.saving_artifacts():
            self.open(self.PATH, signed_in=False, java_script_enabled=False)
            boxes = self.group().get_by_role("checkbox")
            expect(boxes).to_have_count(9)
            for box in boxes.all():
                box.check()
            self.main().get_by_role("link", name="回到家人專區").click()
            expect(self.page).to_have_url(f"{self.live_server_url}/family")
            self.page.go_back()
            expect(self.page).to_have_url(f"{self.live_server_url}{self.PATH}")
            self.page.wait_for_load_state("load")
            self.page.wait_for_timeout(500)
            expect(boxes).to_have_count(9)
            expect(self.main().locator("input[type=checkbox]:checked")).to_have_count(0)

    # Acceptance 33: with no script, both shapes in full, and the boxes still tick.
    def test_without_javascript_both_shapes_show_tick_and_fit_a_phone(self):
        with self.saving_artifacts():
            self.open(self.PATH, (320, 640), signed_in=False, java_script_enabled=False)
            every_step = [step for option in HEARING_AID_CARE.options for step in option.steps]
            all_words = [step.words for step in every_step]
            for step in every_step:
                with self.subTest(words=step.words):
                    shown = self.group().get_by_text(step.words).locator("visible=true")
                    expect(shown).to_have_count(all_words.count(step.words))
            expect(self.group().get_by_text(self.IN_THE_EAR.steps_note)).to_be_visible()
            boxes = self.group().get_by_role("checkbox")
            expect(boxes).to_have_count(9)
            drawings = self.group().locator("svg")
            expect(drawings).to_have_count(9)
            for drawing in drawings.all():
                expect(drawing).to_be_visible()
            boxes.first.check()
            expect(boxes.first).to_be_checked()
            self.assert_fits_a_phone_at_double_text_size(f"{self.PATH} without javascript")

    def test_phone_at_double_text_fits_with_big_targets_readable_words_and_whole_drawings(self):
        for option in HEARING_AID_CARE.options:
            with self.saving_artifacts(), self.subTest(shape=option.label):
                self.open(self.PATH, (320, 640), signed_in=False)
                self.shape(option).check()
                self.assert_shows(option)

                def assert_sizes():
                    rem = self.rem()
                    for target in (
                        *self.group().locator(".choice-group label").all(),
                        *self.live().locator("label").all(),
                        self.main().get_by_role("link", name="日常保養"),
                    ):
                        self.assertGreaterEqual(target.bounding_box()["height"], 44)
                    for words in (
                        self.group().locator("legend"),
                        *self.live().locator("label > span").all(),
                        *self.live().locator("strong").all(),
                        self.main().get_by_role("heading", name="兩種都適用的提醒"),
                        self.main().get_by_text(HEARING_AID_CARE_REMINDERS[0]),
                    ):
                        self.assertGreaterEqual(self.font_size(words), rem)

                assert_sizes()
                self.assert_fits_a_phone_at_double_text_size(f"{self.PATH}, {option.label}")
                assert_sizes()
                # It fits by more than squeezing: the words keep a few characters a line, and
                # each drawing stays whole and big enough to read, inside the page.
                for words in self.live().locator("label > span").all():
                    self.assertGreaterEqual(
                        words.bounding_box()["width"], 3 * self.font_size(words)
                    )
                for drawing in self.live().locator("svg").all():
                    box = drawing.bounding_box()
                    self.assertGreaterEqual(box["x"], 0)
                    self.assertLessEqual(box["x"] + box["width"], 320)
                    self.assertGreater(box["width"], 150)
                    pad = drawing.evaluate(
                        "el => { const s = getComputedStyle(el);"
                        " return [parseFloat(s.paddingLeft) + parseFloat(s.paddingRight),"
                        " parseFloat(s.paddingTop) + parseFloat(s.paddingBottom)]; }"
                    )
                    self.assertAlmostEqual(
                        (box["height"] - pad[1]) / (box["width"] - pad[0]), 160 / 240, delta=0.01
                    )


class FamilyWearTest(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """#504 (spec #502): 怎麼戴上、拿下 in a real browser. It is 日常保養's question and boxes,
    whose script and keyboard are tested in FamilyCareTest; this is what is new: a shape's two
    groups, only its own, ticks cleared on a change, and a phone at 200% text."""

    PATH = "/family/hearing-aids"

    def group(self):
        # 日常保養 asks the same question: find it under its own section's title.
        return (
            self.main()
            .get_by_role("region", name="怎麼戴上、拿下")
            .get_by_role("group", name=HEARING_AID_WEAR.prompt)
        )

    def live(self):
        return self.group().locator('[aria-live="polite"]')

    def boxes(self):
        return self.live().get_by_role("checkbox")

    def assert_shows(self, chosen):
        """The chosen shape's 戴上 and 拿下, each step with its box and drawing, and none of the
        other shapes' steps. Some words are in more than one shape: count the chosen one's."""
        steps = [step for group in chosen.step_groups for step in group.steps]
        chosen_words = [step.words for step in steps]
        for option in HEARING_AID_WEAR.options:
            for group in option.step_groups:
                for step in group.steps:
                    with self.subTest(shape=option.label, words=step.words):
                        shown = self.group().get_by_text(step.words).locator("visible=true")
                        expect(shown).to_have_count(chosen_words.count(step.words))
        expect(self.live().get_by_role("heading")).to_have_text(["戴上", "拿下"])
        expect(self.boxes()).to_have_count(len(steps))
        expect(self.live().locator("svg")).to_have_count(len(steps))

    # Acceptance 5, 6 and 13: from the jump link, each shape in turn on a 390px phone at 200% text.
    def test_a_shape_shows_only_its_steps_clears_ticks_on_a_change_and_fits_a_phone(self):
        with self.saving_artifacts():
            self.open(self.PATH, signed_in=False)
            self.main().get_by_role("navigation", name="這一頁的內容").get_by_role(
                "link", name="怎麼戴上、拿下"
            ).click()
            expect(self.page).to_have_url(re.compile("#wear-title$"))
            expect(self.live()).to_have_text("")
            expect(self.group().get_by_role("checkbox")).to_have_count(0)

            previous = None
            for option in HEARING_AID_WEAR.options:
                with self.subTest(shape=option.label):
                    self.double_text(on=False)
                    if previous:
                        for box in self.boxes().all():
                            box.check()
                    self.group().get_by_label(option.label).check()
                    self.assert_shows(option)
                    expect(self.live().locator("input[type=checkbox]:checked")).to_have_count(0)
                    # At the usual text size and at 200%, as 日常保養's.
                    self.assert_sizes()
                    self.assert_fits_a_phone_at_double_text_size(
                        f"{self.PATH}, {option.label}", width=390
                    )
                    self.assert_sizes()
                    previous = option

    def assert_sizes(self):
        """Every box, choice and link at least 44px each way, every word at least 1rem, and every
        drawing inside the page."""
        rem = self.rem()
        for target in (
            *self.group().locator(".choice-group label").all(),
            *self.live().locator("label").all(),
            *self.live().get_by_role("link").all(),
            # #519: 看動作 under the drawings that move.
            *self.live().get_by_role("button").all(),
        ):
            box = target.bounding_box()
            self.assertGreaterEqual(box["height"], 44)
            self.assertGreaterEqual(box["width"], 44)
        for words in (
            self.group().locator("legend"),
            *self.live().get_by_role("heading").all(),
            *self.live().locator("label > span").all(),
            *self.live().locator("strong").all(),
            *self.live().locator("p").all(),
            *self.live().get_by_role("button").all(),
        ):
            self.assertGreaterEqual(self.font_size(words), rem)
        for drawing in self.live().locator("svg").all():
            box = drawing.bounding_box()
            self.assertGreaterEqual(box["x"], 0)
            self.assertLessEqual(box["x"] + box["width"], 390)


class WearMotionTest(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """#519 (tickets #521, #522): 看動作 under a 怎麼戴上、拿下 drawing in a real browser. Which
    drawings carry a motion is test_wear_motion's; how the player counts is wear-motion.test.js's;
    this is that it really moves on the page and stops where it should."""

    PATH = "/family/hearing-aids"
    SHAPE = "耳掛（耳塞和細線）"
    TITLES = ("先掛機身", "推進耳塞", "塞好固定線", "拉出固定線", "拉出耳塞", "拿下機身")
    # 推進耳塞's tube, dome and first arrow, and 先掛機身's first arrow (wear-motion-review.md's
    # pieces 8, 10, 15 and 14).
    TUBE = 8
    DOME = 10
    ARROW = 15
    HOOK_ON_ARROW = 14
    # Any day will do; the page's clock starts here and is paused later on.
    CLOCK = datetime(2026, 1, 1, 8, 0)
    # Where a piece is on the page, so scrolling to the button does not count as moving.
    WHERE = """el => {
        const box = el.getBoundingClientRect();
        return [box.x + scrollX, box.y + scrollY];
    }"""

    def live(self):
        return (
            self.main()
            .get_by_role("region", name="怎麼戴上、拿下")
            .get_by_role("group", name=HEARING_AID_WEAR.prompt)
            .locator('[aria-live="polite"]')
        )

    def pick(self):
        self.main().get_by_role("region", name="怎麼戴上、拿下").get_by_label(self.SHAPE).check()

    # Acceptance 1, 3, 4, 10, 11 and 12 on 推進耳塞: pressed from the keyboard it starts outside
    # the ear, moves, and stops on the reviewed drawing with its arrows gone; it plays again.
    def test_push_in_plays_once_and_stops_on_the_reviewed_drawing(self):
        with self.saving_artifacts():
            self.open(self.PATH, signed_in=False)
            # The page's own clock, so each press can be read with time held still: the dome
            # waits at its start for 360 ms, and a busy machine once read it 530 ms late.
            self.page.clock.install(time=self.CLOCK)
            self.page.reload()
            self.pick()
            self.assertEqual(self.live().get_by_role("button").count(), len(self.TITLES))
            for title in self.TITLES:
                expect(self.live().get_by_role("button", name=f"看動作：{title}")).to_have_count(1)

            # Found by its title: the button's name changes once it has played.
            step = self.live().locator("li", has=self.page.get_by_text("4. 推進耳塞"))
            button = step.get_by_role("button")
            pieces = step.locator("svg > g > *")
            dome, arrow = pieces.nth(self.DOME), pieces.nth(self.ARROW)
            tube = pieces.nth(self.TUBE)
            drawn = dome.evaluate(self.WHERE)
            tube_drawn = tube.bounding_box()
            expect(arrow).to_be_visible()

            # From the step before's box, Tab reaches it.
            before = self.live().locator("li", has=self.page.get_by_text("3. 先掛機身"))
            before.get_by_role("checkbox").focus()
            self.page.keyboard.press("Tab")
            expect(button).to_be_focused()
            self.page.clock.pause_at(self.CLOCK + timedelta(hours=1))
            self.page.keyboard.press("Enter")
            start = dome.evaluate(self.WHERE)
            self.assertNotEqual(start, drawn)
            # Acceptance 7: the thin tube goes with the dome.
            self.assertNotEqual(tube.bounding_box(), tube_drawn)
            expect(arrow).to_be_hidden()
            self.page.clock.resume()
            # On its way: neither where it started nor where it is drawn.
            wait_until(
                self.page,
                """([el, start, drawn]) => {
                    const box = el.getBoundingClientRect();
                    const [left, top] = [box.x + scrollX, box.y + scrollY];
                    const at = ([x, y]) => Math.abs(left - x) < 0.5 && Math.abs(top - y) < 0.5;
                    return !at(start) && !at(drawn);
                }""",
                arg=[dome.element_handle(), start, drawn],
            )
            expect(button).to_have_accessible_name("再看一次：推進耳塞")
            for now, then in zip(dome.evaluate(self.WHERE), drawn, strict=True):
                self.assertAlmostEqual(now, then, delta=0.5)
            for side in ("width", "height"):
                self.assertAlmostEqual(tube.bounding_box()[side], tube_drawn[side], delta=0.5)
            expect(arrow).to_be_hidden()
            expect(button).to_be_focused()
            self.assertNotEqual(self.style(button, "boxShadow"), "none")

            self.page.clock.pause_at(self.CLOCK + timedelta(hours=2))
            self.page.keyboard.press("Space")
            for now, then in zip(dome.evaluate(self.WHERE), start, strict=True):
                self.assertAlmostEqual(now, then, delta=0.1)
            expect(button).to_have_accessible_name("再看一次：推進耳塞")

            box = button.bounding_box()
            self.assertGreaterEqual(box["height"], 44)
            self.assertGreaterEqual(box["width"], 44)
            self.assertGreaterEqual(self.font_size(button), self.rem())

    # Acceptance 8: with reduced motion there is no button, and the drawings keep their arrows.
    def test_reduced_motion_has_no_button(self):
        with self.saving_artifacts():
            self.open(self.PATH, signed_in=False)
            self.page.emulate_media(reduced_motion="reduce")
            self.page.reload()
            self.pick()
            expect(self.live().locator("svg[data-motion]")).to_have_count(len(self.TITLES))
            expect(self.live().get_by_role("button")).to_have_count(0)
            first = self.live().locator("svg[data-motion]").first.locator("> g > *")
            expect(first.nth(self.HOOK_ON_ARROW)).to_be_visible()


class PickExplainBackTest(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """The browser puts a radio back only after the script has looked, and says nothing, so a choice
    that comes back on 上一頁 would sit there with no explanation. It should not come back."""

    def test_back_shows_no_choice_without_its_explanation(self):
        with self.saving_artifacts():
            for path in ("/family/talk", "/family/reluctant", "/family/hearing-aids"):
                with self.subTest(path=path):
                    self.open(path, signed_in=False)
                    question = self.main().locator("[data-pick-explain]").first
                    question.get_by_role("radio").first.check()
                    live = question.locator("[data-pick-live]")
                    expect(live).not_to_be_empty()

                    self.page.goto(f"{self.live_server_url}/privacy")
                    self.page.go_back()
                    expect(self.page).to_have_url(f"{self.live_server_url}{path}")
                    self.page.wait_for_load_state("load")
                    for radio in question.get_by_role("radio").all():
                        expect(radio).not_to_be_checked()
                    expect(live).to_be_empty()


class ResultPagesT461Test(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """#461 (spec #453, the #460 mockup R1): the level block with the line against last time,
    then the 建議下一步's one solid button; since #750 (canvas ProResult) the block holds the
    gauge, the score in its bowl and the two bars. Since 2026-11-21 (the owner relaxed the first
    screen) 這個分數怎麼算 is open between them and the button may be on the second screen. The
    rest is folded in the rows, and every result page fits a phone at 200% text."""

    fixtures = ("questions_fixture.json",)
    TAIPEI = ZoneInfo("Asia/Taipei")
    SCORES: ClassVar = {"hhie-s": 2, "hhia-s": 2, "thi": 2, "ssq12-tw": 6, "ioi-ha": 3, "sadl": 4}

    def setUp(self):
        call_command("seed_questionnaires", verbosity=0)
        self.sign_in(consented_user(username="result_pages_t461"))

    def record(self, code, scores, day=None, **fields):
        questionnaire = Questionnaire.objects.get(code=code)
        record = Submission.objects.create(user=self.user, questionnaire=questionnaire, **fields)
        Answer.objects.bulk_create(
            Answer(submission=record, question=question, score=score)
            for question, score in zip(
                questionnaire.questions.order_by("question_number"), scores, strict=True
            )
        )
        if day:
            moment = datetime(*day, 10, 0, tzinfo=self.TAIPEI)
            Submission.objects.filter(pk=record.pk).update(created_at=moment)
        return record

    def test_the_block_then_how_the_score_is_counted_then_one_solid_button(self):
        self.record("hhie-s", [4, 4, 4, 4, 2] + [0] * 5, (2026, 3, 26), wearing_hearing_aid=False)
        latest = self.record("hhie-s", [4, 4, 4, 2] + [0] * 6, wearing_hearing_aid=False)
        # Just sent, the green line on top: the first screen at its fullest.
        self.just_sent(latest)
        self.open(f"/submission/{latest.pk}")
        with self.saving_artifacts():
            banner = self.main().locator(".result-banner")
            expect(banner).to_contain_text("輕度到中度影響")
            # #646's label went in the owner's 2026-11-28 walkthrough: the sentence alone.
            expect(banner.locator(".result-since-last p")).to_have_text(
                ["上次 2026/03/26 是 18 分"]
            )
            expect(banner.locator(".change-label")).to_have_count(0)
            # 48px for the number on screen (2.6667rem; #750: in the gauge, the read one
            # hidden), at least the body size for every other word.
            self.assertGreaterEqual(self.font_size(banner.locator(".band-hero-score")), 48)
            for words in (
                *banner.locator(".result-since-last p").all(),
                *self.main().locator(".score-ruler-names > span").all(),
                banner.locator(".result-level-short"),
            ):
                self.assertGreaterEqual(self.font_size(words), self.rem())
            expect(self.main().locator(".btn-primary")).to_have_count(0)
            solid = self.main().locator(".btn-hero")
            expect(solid).to_have_count(1)
            box = solid.bounding_box()
            self.assertGreaterEqual(box["height"], 55.9)
            ruler = self.main().locator(".band-scale .score-ruler")
            expect(ruler).to_be_visible()
            how = self.main().locator(".score-explain")
            block, counted = banner.bounding_box(), how.bounding_box()
            self.assertLessEqual(block["y"] + block["height"], counted["y"])
            self.assertLessEqual(counted["y"] + counted["height"], box["y"])
            self.assertLessEqual(ruler.bounding_box()["y"], box["y"])
            for summary in self.main().locator(".result-details > summary").all():
                self.assertGreaterEqual(summary.bounding_box()["height"], 44)
                summary.click()
            expect(self.page.locator(".score-ruler")).to_have_count(1)

    def test_the_score_block_is_centred(self):
        # The owner (2026-11-21, 黃色卡片用置中): the gauge in the middle, the score inside its
        # bowl, the level under it; the bars full width. The tag against last time went in the
        # owner's 2026-11-28 walkthrough.
        # At 200% text the bowl has no room: the score goes under the gauge, still centred.
        for code, earlier, now in (
            ("hhie-s", [4, 4, 4, 4, 2] + [0] * 5, [4, 4, 4, 2] + [0] * 6),
            ("thi", [4] * 25, [4] * 24 + [0]),
        ):
            self.record(code, earlier, (2026, 3, 26), wearing_hearing_aid=False)
            latest = self.record(code, now, wearing_hearing_aid=False)
            for width, double in ((390, False), (320, False), (320, True)):
                with self.subTest(code=code, width=width, double=double), self.saving_artifacts():
                    self.open(f"/submission/{latest.pk}", (width, 844))
                    if double:
                        self.double_text()
                    banner = self.main().locator(".result-banner")
                    inside = banner.evaluate(
                        "e => { const r = e.getBoundingClientRect(), s = getComputedStyle(e);"
                        " return [r.left + parseFloat(s.paddingLeft),"
                        " r.right - parseFloat(s.paddingRight)]; }"
                    )
                    middle = (inside[0] + inside[1]) / 2
                    score = banner.locator(".band-hero-score").bounding_box()
                    level = banner.locator(".result-level-short").bounding_box()
                    scale = self.main().locator(".band-scale").bounding_box()
                    expect(banner.locator(".change-label")).to_have_count(0)
                    for box in (score, level, scale):
                        self.assertAlmostEqual(box["x"] + box["width"] / 2, middle, delta=2)
                    self.assertGreaterEqual(level["y"], score["y"] + score["height"] - 0.5)
                    self.assertGreaterEqual(scale["y"], level["y"] + level["height"] - 0.5)
                    self.assert_fits_a_phone_at_double_text_size(code, width)

    def test_every_result_page_fits_a_phone_at_double_text_size(self):
        basis = None
        for code, score in self.SCORES.items():
            count = Questionnaire.objects.get(code=code).questions.count()
            fields = {"wearing_hearing_aid": code in ("ioi-ha", "sadl")}
            if code == "ioi-ha":
                fields |= {"norm_group": NormGroup.MILD_MODERATE, "norm_basis": basis}
            self.record(code, [score] * count, (2026, 3, 26), **fields)
            record = self.record(code, [score] * count, **fields)
            basis = basis or record
            with self.subTest(code=code), self.saving_artifacts():
                self.open(f"/submission/{record.pk}", (320, 640))
                # The answers' fold and, since 2026-11-21, 這個分數怎麼算's dropdowns, opened.
                for summary in (
                    self.main()
                    .locator(".result-details > summary, .score-explain .dropdown-line > summary")
                    .all()
                ):
                    summary.click()
                self.assert_fits_a_phone_at_double_text_size(code)


class ScoreExplainTest(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """Spec #741 (實作中本人補充, 2026-11-21, compare-impact.html's A): 這個分數怎麼算 open on a
    graded result page: a ruler whose dot sits at the score and cannot be moved, and for HHIE-S
    and HHIA-S 情緒 and 社交, a tap (or a key) showing that part's answers, with JavaScript or
    without, the higher part open at first."""

    fixtures = ("questions_fixture.json",)
    record = ResultPagesT461Test.record
    TAIPEI = ResultPagesT461Test.TAIPEI
    # HHIE-S: items 1, 2, 4, 7, 9 情緒, 3, 5, 6, 8, 10 社交. 情緒 10, 社交 2: 12 of 40.
    SCORES = (4, 4, 2, 2, 0, 0, 0, 0, 0, 0)

    def setUp(self):
        call_command("seed_questionnaires", verbosity=0)
        self.sign_in(consented_user(username="score_explain_e2e"))
        self.latest = self.record("hhie-s", list(self.SCORES), wearing_hearing_aid=False)

    def parts(self):
        # By the row's name: an answer may say 社交 (item 9, a 情緒 one).
        parts = self.main().locator("details.score-impact")
        return [
            parts.filter(has=self.page.locator(".score-impact-name", has_text=name))
            for name in ("情緒", "社交")
        ]

    def test_the_dot_sits_at_the_score_and_nothing_can_be_dragged(self):
        self.open(f"/submission/{self.latest.pk}")
        with self.saving_artifacts():
            how = self.main().locator(".band-scale")
            track = how.locator(".score-ruler-track").bounding_box()
            dot = how.locator(".score-ruler-dot")
            box = dot.bounding_box()
            self.assertAlmostEqual(
                box["x"] + box["width"] / 2, track["x"] + track["width"] * 0.3, delta=1
            )
            expect(how.locator(".score-ruler-you")).to_have_text("您 12 分")
            # 「您 N 分」 over the dot, inside the ruler's width.
            you = how.locator(".score-ruler-you").bounding_box()
            self.assertLessEqual(you["y"] + you["height"], box["y"])
            self.assertTrue(you["x"] <= box["x"] + box["width"] / 2 <= you["x"] + you["width"])
            expect(how.locator("input, [role=slider]")).to_have_count(0)
            # Dragging it moves nothing.
            self.page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
            self.page.mouse.down()
            self.page.mouse.move(track["x"] + track["width"] * 0.9, box["y"] + box["height"] / 2)
            self.page.mouse.up()
            self.assertEqual(dot.bounding_box(), box)
            expect(how.locator(".score-ruler-names > span")).to_have_text(
                ["極輕微", "輕到中度", "顯著"]
            )

    def test_a_tap_or_a_key_shows_a_part_s_answers_one_at_a_time(self):
        self.open(f"/submission/{self.latest.pk}")
        with self.saving_artifacts():
            emotional, social = self.parts()
            # The higher, 情緒, open at first.
            expect(emotional.locator("li")).to_have_count(5)
            expect(emotional.locator("li").first).to_be_visible()
            expect(emotional.locator("li").first).to_contain_text("常常")
            expect(social.locator("li").first).to_be_hidden()
            summary = social.locator(":scope > summary")
            self.assertGreaterEqual(summary.bounding_box()["height"], 44)
            summary.click()
            expect(social.locator("li").first).to_be_visible()
            expect(social.locator("li").first).to_contain_text("有時")
            # One open at a time.
            expect(emotional.locator("li").first).to_be_hidden()
            # By keyboard.
            emotional.locator(":scope > summary").focus()
            self.page.keyboard.press("Enter")
            expect(emotional.locator("li").first).to_be_visible()
            expect(social.locator("li").first).to_be_hidden()
            # #461's reviewed step 1 under the two parts, shown.
            expect(self.main().locator(".score-explain-advice")).to_be_visible()

    def test_without_javascript_the_parts_still_open(self):
        self.open(f"/submission/{self.latest.pk}", java_script_enabled=False)
        with self.saving_artifacts():
            emotional, social = self.parts()
            expect(emotional.locator("li").first).to_be_visible()
            social.locator(":scope > summary").click()
            expect(social.locator("li").first).to_be_visible()

    def test_fits_a_phone_at_double_text_size(self):
        for code, scores in (("hhie-s", list(self.SCORES)), ("thi", [2] * 25)):
            record = self.record(code, scores, wearing_hearing_aid=False)
            for width in (320, 390):
                with self.subTest(code=code, width=width), self.saving_artifacts():
                    self.open(f"/submission/{record.pk}", (width, 844))
                    for summary in self.main().locator(".score-explain details > summary").all():
                        summary.click()
                    self.assert_fits_a_phone_at_double_text_size(code, width)


class TabBarHidesOnScrollT457Test(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """#457 (ADR 0045, #453 acceptance 27-31): on a phone the tab bar is 88% white frosted glass,
    makes way while the page scrolls down and comes back on the way up; it stays with reduced
    motion, on the tabs' keyboard focus and at the page's bottom; solid white with reduced
    transparency; its words readable over the darkest page behind it."""

    PAGE = "/privacy"
    # Where the bar is against the window's foot: "shown" with its foot at the window's, or
    # "hidden" wholly below the window, the capsule's shadow too; else (sliding) "moving".
    WHERE = """() => {
        const nav = document.querySelector(".site-nav").getBoundingClientRect();
        if (Math.abs(nav.bottom - innerHeight) < 1) return "shown";
        const capsule = document.querySelector(".site-nav ul").getBoundingClientRect();
        return capsule.top >= innerHeight ? "hidden" : "moving";
    }"""

    def open_phone(self, reduced_motion="no-preference", java_script_enabled=True, path=PAGE):
        width, height = self.PHONE
        self.context = self.browser.new_context(
            viewport={"width": width, "height": height},
            reduced_motion=reduced_motion,
            java_script_enabled=java_script_enabled,
        )
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.page = self.context.new_page()
        self.addCleanup(self.context.close)
        self.page.goto(f"{self.live_server_url}{path}")
        self.page.wait_for_load_state("load")
        if path == self.PAGE and java_script_enabled:
            # #471: the notice's sections fold into rows; open, it is long enough to scroll.
            self.page.evaluate("document.querySelectorAll('details').forEach(d => d.open = true)")

    def wait_for_bar(self, where):
        wait_until(self.page, f"({self.WHERE})() === {where!r}")

    def scroll_y(self):
        return self.page.evaluate("scrollY")

    # Acceptance 27 and 29 (the bottom): a real scroll with the mouse wheel.
    def test_scrolling_down_hides_the_bar_up_and_the_bottom_bring_it_back(self):
        self.open_phone()
        with self.saving_artifacts():
            self.assertEqual(self.page.evaluate(self.WHERE), "shown")
            self.page.mouse.wheel(0, 600)
            self.wait_for_bar("hidden")
            self.page.mouse.wheel(0, -200)
            self.wait_for_bar("shown")
            self.page.mouse.wheel(0, 200)
            self.wait_for_bar("hidden")
            self.page.mouse.wheel(0, 100_000)
            wait_until(
                self.page, "scrollY + innerHeight >= document.documentElement.scrollHeight - 1"
            )
            self.wait_for_bar("shown")

    # Acceptance 29: Tab from the header's last link moves onto the first tab; the bar comes
    # back where the page is, without scrolling it. That link: the avatar or 登入 since #748.
    def test_keyboard_focus_on_a_tab_brings_the_bar_back(self):
        self.open_phone()
        with self.saving_artifacts():
            self.page.mouse.wheel(0, 600)
            self.wait_for_bar("hidden")
            scrolled = self.scroll_y()
            expect(self.page.locator(".site-brand")).to_be_hidden()
            back = self.page.locator(".site-header-start a.site-back")
            back.evaluate("el => el.focus({preventScroll: true})")
            self.page.keyboard.press("Tab")
            first_tab = self.page.get_by_role("navigation", name="主要導覽").get_by_role(
                "link", name="首頁"
            )
            expect(first_tab).to_be_focused()
            self.wait_for_bar("shown")
            self.assertEqual(self.scroll_y(), scrolled)
            # Still there while the focus stays on the tabs, whichever way the page goes.
            self.page.mouse.wheel(0, 300)
            wait_until(self.page, f"scrollY > {scrolled}")
            self.page.wait_for_timeout(400)
            self.assertEqual(self.page.evaluate(self.WHERE), "shown")

    # The owner after #457 (2026-11-12): back to top follows the bar down while it is away and
    # goes back above it when it returns, so no gap is left under the button.
    def test_back_to_top_follows_the_bar(self):
        self.open_phone()
        with self.saving_artifacts():
            button = self.page.locator(".back-to-top")
            self.page.mouse.wheel(0, 3000)
            expect(button).to_have_attribute("data-shown", "")
            self.wait_for_bar("hidden")
            self.page.wait_for_timeout(400)  # past the slide
            gap = self.page.evaluate(
                "innerHeight - document.querySelector('.back-to-top')"
                ".getBoundingClientRect().bottom"
            )
            self.assertLess(gap, 24)
            self.page.mouse.wheel(0, -200)
            self.wait_for_bar("shown")
            self.page.wait_for_timeout(400)
            button_bottom, capsule_top = self.page.evaluate(
                "[document.querySelector('.back-to-top').getBoundingClientRect().bottom,"
                " document.querySelector('.site-nav ul').getBoundingClientRect().top]"
            )
            self.assertLessEqual(button_bottom, capsule_top)

    # Acceptance 28; and without JavaScript the bar never goes either.
    def test_bar_stays_with_reduced_motion_or_without_javascript(self):
        for options in ({"reduced_motion": "reduce"}, {"java_script_enabled": False}):
            with self.subTest(**options):
                self.open_phone(**options)
                self.page.mouse.wheel(0, 600)
                # Longer than the slide would take. (No wait_for_function: it needs the page's
                # JavaScript.)
                self.page.wait_for_timeout(400)
                self.assertGreater(self.scroll_y(), 0)
                self.assertEqual(self.page.evaluate(self.WHERE), "shown")
                self.assertIsNone(self.page.locator(".site-nav").get_attribute("data-hidden"))

    # Acceptance 30: frosted glass where the browser blurs, solid white with reduced
    # transparency, and solid white too where it cannot blur (the glass is only set inside an
    # @supports for backdrop-filter).
    def test_glass_falls_back_to_solid_white(self):
        self.open_phone()
        with self.saving_artifacts():
            capsule = self.page.locator(".site-nav ul")
            self.assertEqual(self.style(capsule, "backgroundColor"), "rgba(255, 255, 255, 0.88)")
            self.assertEqual(self.style(capsule, "backdropFilter"), "blur(18px) saturate(1.6)")
            glass_rules = self.page.evaluate(
                """() => {
                    const found = [];
                    const walk = (rules, inside) => {
                        for (const rule of rules) {
                            const here = rule instanceof CSSSupportsRule
                                ? [...inside, rule.conditionText] : inside;
                            if (rule.style?.backgroundColor === "rgba(255, 255, 255, 0.88)"
                                && rule.selectorText === ".site-nav ul") found.push(here);
                            if (rule.cssRules) walk(rule.cssRules, here);
                        }
                    };
                    for (const sheet of document.styleSheets) walk(sheet.cssRules, []);
                    return found;
                }"""
            )
            self.assertEqual(len(glass_rules), 1, glass_rules)
            self.assertTrue(all("backdrop-filter" in c for c in glass_rules[0]), glass_rules)
            self.assertTrue(glass_rules[0], "the glass is set outside any @supports")

            devtools = self.context.new_cdp_session(self.page)
            devtools.send(
                "Emulation.setEmulatedMedia",
                {"features": [{"name": "prefers-reduced-transparency", "value": "reduce"}]},
            )
            self.assertEqual(self.style(capsule, "backgroundColor"), "rgb(255, 255, 255)")
            self.assertEqual(self.style(capsule, "backdropFilter"), "none")

    # Acceptance 31: the darkest a page can be behind the bar is black; 88% white over it, the
    # colour the glass shows at worst (a blur only mixes what is behind), still gives each tab's
    # words 4.5:1. The current tab is on its own solid pale blue pill.
    def test_tab_words_keep_their_contrast_over_dark_content(self):
        self.open_phone(path="/")  # 首頁 is the current tab
        with self.saving_artifacts():
            capsule = self.page.locator(".site-nav ul")
            alpha = float(
                re.fullmatch(
                    r"rgba\(255, 255, 255, ([\d.]+)\)", self.style(capsule, "backgroundColor")
                )[1]
            )
            worst = round(255 * alpha)
            over_black = f"rgb({worst}, {worst}, {worst})"
            tabs = self.page.locator(".site-nav a")
            self.assertGreater(tabs.count(), 1)
            expect(tabs.and_(self.page.locator("[aria-current=page]"))).to_have_count(1)
            for tab in tabs.all():
                with self.subTest(tab=tab.inner_text()):
                    if tab.get_attribute("aria-current") == "page":
                        background = self.style(tab, "backgroundColor")
                    else:
                        self.assertEqual(self.style(tab, "backgroundColor"), "rgba(0, 0, 0, 0)")
                        background = over_black
                    contrast = StyleInBrowserTest.lowest_contrast(
                        self.style(tab, "color"), background
                    )
                    self.assertGreaterEqual(contrast, 4.5, background)


class RecordsT465Test(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """#465 (spec #453, the #464 mockup): 我的紀錄 and the audiogram pages in the browser: the
    switches' current half a pale blue pill, older records folded, no tab bar while marking an
    audiogram, and every page fitting a phone at 200% text."""

    fixtures = ("questions_fixture.json",)
    PRIMARY = "rgb(0, 102, 204)"

    # The white card rule's page-making helpers, borrowed rather than inherited so its own tests
    # do not run twice.
    open = WhiteCardRuleTest.open
    visit = WhiteCardRuleTest.visit
    answered = WhiteCardRuleTest.answered
    audiogram = WhiteCardRuleTest.audiogram
    hhi_comparison = WhiteCardRuleTest.hhi_comparison
    assert_fits_uncut = WhiteCardRuleTest.assert_fits_uncut
    CUT_OFF = WhiteCardRuleTest.CUT_OFF

    def setUp(self):
        call_command("seed_questionnaires", verbosity=0)
        self.sign_in(consented_user(username="records_t465"))

    def five_records(self):
        for score in (0, 1, 2, 3, 4):
            self.answered("hhie-s", score)
        return "/my_hearing?questionnaire=hhie-s"

    # D5: marking an audiogram on a phone has no tab bar, and the page's end leaves no room for
    # it; the list keeps it, and a wide screen keeps its top bar.
    def test_marking_an_audiogram_has_no_tab_bar_on_a_phone(self):
        with self.saving_artifacts():
            self.visit(True, "/audiograms/new", width=390)
            expect(self.page.locator(".site-nav")).to_be_hidden()
            type_audiogram_date(self.main(), "115", "9", "1")
            self.page.get_by_role("main").get_by_role("button", name=AUDIOGRAM_FORWARD).click()
            expect(self.main().get_by_role("img", name=re.compile("聽力圖"))).to_be_visible()
            expect(self.page.locator(".site-nav")).to_be_hidden()
            footer = self.page.locator(".site-footer")
            room = footer.evaluate(
                "el => getComputedStyle(el).getPropertyValue('--tab-bar-height')"
            )
            self.assertEqual(room.strip(), "0px")
            expect(self.main().get_by_role("link", name="不新增了，回聽力圖清單")).to_be_visible()
            self.visit(True, "/audiograms", width=390)
            expect(self.page.locator(".site-nav")).to_be_visible()
            self.visit(True, "/audiograms/new", width=1024)
            expect(self.page.locator(".site-nav")).to_be_visible()

    # D1 A: the current half of 問卷 and 聽力圖 is the tab bar's pale blue pill with bold blue words
    # in a 2px blue frame, on a pale grey track; the other half's words stay readable.
    def test_the_switch_marks_the_current_half_with_a_framed_pale_pill(self):
        with self.saving_artifacts():
            self.visit(True, lambda test: test.five_records(), width=390)
            switch = self.page.get_by_role("navigation", name="紀錄種類")
            current = switch.locator('[aria-current="page"]')
            other = switch.locator("a:not([aria-current])")
            self.assertEqual(self.style(switch, "backgroundColor"), "rgb(229, 229, 234)")
            self.assertEqual(self.style(current, "backgroundColor"), "rgb(255, 255, 255)")
            self.assertEqual(self.style(current, "color"), "rgb(29, 29, 31)")
            self.assertEqual(self.style(current, "fontWeight"), "700")
            self.assertGreaterEqual(
                StyleInBrowserTest.lowest_contrast(
                    self.style(other, "color"), "rgb(229, 229, 234)"
                ),
                4.5,
            )

    # 8A: the newest three records show; the others open under 看以前的 N 筆.
    def test_older_records_open_from_their_fold(self):
        with self.saving_artifacts():
            self.visit(True, lambda test: test.five_records(), width=390)
            rows = self.main().locator('a.link-card[href^="/submission/"]')
            expect(rows.filter(visible=True)).to_have_count(3)
            fold = self.main().locator("summary", has_text="看以前的 2 筆")
            self.assertGreaterEqual(fold.bounding_box()["height"], 44)
            fold.click()
            expect(rows.filter(visible=True)).to_have_count(5)

    # #453 acceptance: no sideways scrolling and nothing cut at 200% text on the smallest phone,
    # with the folds open.
    def test_the_records_pages_fit_a_phone_at_double_text_size(self):
        def comparison(test):
            return test.hhi_comparison()

        def banana(test):
            return f"/audiograms/{test.audiogram().pk}/speech-banana"

        def detail(test):
            return f"/audiograms/{test.audiogram().pk}"

        pages = (
            ("my records", lambda test: test.five_records()),
            ("aided comparison", comparison),
            ("audiogram", detail),
            ("speech banana", banana),
        )
        with self.saving_artifacts():
            for name, path in pages:
                with self.subTest(page=name):
                    self.visit(True, path, width=320)
                    for summary in self.main().locator("details > summary").all():
                        summary.click()
                    self.assert_fits_uncut(name)


class ScreeningAnsweringT463Test(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """#463 (spec #453, the #462 mockup): no tab bar on a phone while answering, so 下一題 is in
    the first screen even on IOI-HA; the intro folded under the buttons without round icons;
    answer and wizard choices with the fields' darker edge; 接著答 and 重新開始 one above the
    other; and the catalogue, wizard and answer pages fit a phone at 200% text."""

    fixtures = ("questions_fixture.json",)
    EDGE = "rgb(108, 117, 125)"  # #6c757d, the fields' edge (#272)

    def setUp(self):
        call_command("seed_questionnaires", verbosity=0)
        self.sign_in(consented_user(username="screening_t463", birth_year=1950))

    def record(self, code, *, wearing=None, days_ago=1):
        questionnaire = Questionnaire.objects.get(code=code)
        record = Submission.objects.create(
            user=self.user, questionnaire=questionnaire, wearing_hearing_aid=wearing
        )
        Answer.objects.bulk_create(
            Answer(submission=record, question=question, score=0)
            for question in questionnaire.questions.all()
        )
        Submission.objects.filter(pk=record.pk).update(
            created_at=timezone.now() - timedelta(days=days_ago)
        )
        return record

    def answer_page(self, code):
        return f"/questionnaire/{Questionnaire.objects.get(code=code).pk}"

    def nav(self):
        return self.page.get_by_role("navigation", name="主要導覽")

    def wait_for_questions(self):
        expect(self.page.locator("html.answer-loading")).to_have_count(0)
        expect(self.main().locator(".answer-app")).to_be_visible()

    def test_answering_on_a_phone_has_no_tab_bar(self):
        with self.saving_artifacts():
            for code in ("hhie-s", "sadl"):
                with self.subTest(code=code):
                    self.open(self.answer_page(code))
                    self.wait_for_questions()
                    expect(self.nav()).to_be_hidden()
                    # 離開 at the top left leads out (#755, was 聽伴).
                    expect(
                        self.page.get_by_role("banner").get_by_role("link", name="離開")
                    ).to_be_visible()
            # Wide screens keep their top bar; other pages keep the phone's tab bar.
            self.open(self.answer_page("hhie-s"), self.DESKTOP)
            expect(self.nav()).to_be_visible()
            self.open("/questionnaire_list")
            expect(self.nav()).to_be_visible()

    def test_nothing_covers_next_on_ioi_ha_items_1_and_2(self):
        self.record("hhie-s", wearing=False, days_ago=30)
        self.open(self.answer_page("ioi-ha"))
        with self.saving_artifacts():
            self.wait_for_questions()
            # ADR 0085: no norm basis box over item 1; the fold says it, once.
            app = self.main().locator(".answer-app")
            expect(app.locator(".answer-norm")).to_have_count(0)
            app.get_by_role("button", name="這份問卷在問什麼？").click()
            fold = app.locator("#answer-intro-text")
            expect(fold).to_contain_text("本次常模依據：HHIE-S")
            expect(app.get_by_text("本次常模依據", exact=False)).to_have_count(1)
            app.get_by_role("button", name="這份問卷在問什麼？").click()
            # Item 1, and item 2, the longest question: nothing over
            # 下一題 at the window's foot (the tab bar used to float there).
            for item in (1, 2):
                with self.subTest(item=item):
                    button = self.main().get_by_role("button", name="下一題")
                    button.scroll_into_view_if_needed()
                    box = button.bounding_box()
                    on_top = self.page.evaluate(
                        "([x, y]) => document.elementFromPoint(x, y).closest('button')"
                        "?.textContent",
                        [box["x"] + box["width"] / 2, box["y"] + box["height"] - 2],
                    )
                    self.assertEqual(on_top, "下一題")
                    self.main().get_by_role("radio").first.check()
                    button.click()
                    expect(app.locator(".question-progress")).to_contain_text(f"第 {item + 1} 題")
            expect(app.locator(".answer-norm")).to_have_count(0)

    def test_the_intro_folds_under_the_buttons_without_round_icons(self):
        self.open(self.answer_page("hhie-s"))
        with self.saving_artifacts():
            self.wait_for_questions()
            about = self.main().get_by_role("button", name="這份問卷在問什麼？")
            expect(about).to_have_attribute("aria-expanded", "false")
            app = self.main().locator(".answer-app")
            expect(app.get_by_text("本問卷的目的", exact=False)).to_have_count(0)
            below = self.main().get_by_role("button", name="下一題").bounding_box()
            self.assertGreater(about.bounding_box()["y"], below["y"] + below["height"])
            self.assertGreaterEqual(about.bounding_box()["height"], 44)
            about.click()
            row = app.locator(".q-intro-row").first
            expect(row).to_contain_text("本問卷的目的")
            self.assertEqual(row.evaluate("el => getComputedStyle(el, '::before').content"), "none")
            # The small titles at the body size.
            self.assertEqual(self.font_size(row.locator(".q-intro-title")), self.rem())

    def test_choices_have_the_fields_darker_edge(self):
        with self.saving_artifacts():
            for path in (self.answer_page("hhie-s"), "/questionnaire_list?wizard=1"):
                with self.subTest(path=path):
                    self.open(path)
                    if path.startswith("/questionnaire/"):
                        self.wait_for_questions()
                    choice = self.main().locator("div.choice-group label").first
                    self.assertEqual(self.style(choice, "borderTopColor"), self.EDGE)
                    choice.locator("input").check()
                    # Read once the fill from the left has played (#816, spec #812 F4b).
                    choice.evaluate(
                        "el => Promise.all(el.getAnimations({ subtree: true })"
                        ".map((a) => a.finished))"
                    )
                    # #755 (canvas ProAnswer), and the wizard's too since #759: chosen is the
                    # soft blue with a double blue edge, the headings' dark words and a tick.
                    self.assertEqual(self.style(choice, "borderTopColor"), "rgb(0, 102, 204)")
                    self.assertEqual(
                        self.style(choice, "boxShadow"), "rgb(0, 102, 204) 0px 0px 0px 2px inset"
                    )
                    tick = choice.evaluate("el => getComputedStyle(el, '::after').backgroundColor")
                    self.assertEqual(tick, "rgb(0, 102, 204)")
                    self.assertEqual(self.style(choice, "backgroundColor"), "rgb(230, 240, 251)")
                    self.assertEqual(self.style(choice, "color"), "rgb(29, 29, 31)")

    def test_continue_and_start_over_stack_the_whole_width(self):
        self.open(self.answer_page("hhie-s"))
        with self.saving_artifacts():
            self.wait_for_questions()
            self.main().get_by_role("radio", name="沒戴").check()
            self.main().get_by_role("button", name="下一題").click()
            self.page.reload()
            go_on = self.main().get_by_role("button", name="接著答")
            again = self.main().get_by_role("button", name="重新開始")
            expect(go_on).to_be_visible()
            first, second = go_on.bounding_box(), again.bounding_box()
            self.assertGreater(second["y"], first["y"] + first["height"] - 1)
            width = self.main().locator(".answer-app").bounding_box()["width"]
            for box in (first, second):
                self.assertAlmostEqual(box["width"], width, delta=1)

    def test_one_solid_button_on_the_catalogue_and_the_wizards_result(self):
        with self.saving_artifacts():
            # Two recommended (no birth year): the first two stacked cards (#753), no solid
            # blue button.
            self.user.birth_year = None
            self.user.save()
            self.record("thi")
            self.open("/questionnaire_list")
            cards = self.main().locator(".card-stack-card", has_text="推薦您做這一份")
            expect(cards).to_have_count(2)
            expect(self.main().locator(".btn-primary")).to_have_count(0)
            # Due for a retest: one 開始作答 to reach in the first screen, white on the front
            # stacked card (#749, #753).
            self.record("hhie-s", wearing=False, days_ago=200)
            self.open("/questionnaire_list")
            expect(self.main().locator(".btn-primary")).to_have_count(0)
            solid = self.main().get_by_role("link", name="開始作答")
            expect(solid).to_have_count(1)
            box = solid.bounding_box()
            tab_bar = self.page.locator(".site-nav ul").bounding_box()
            self.assertLessEqual(box["y"] + box["height"], tab_bar["y"])
            self.open("/questionnaire_list?concern=hearing_aid")
            expect(self.main().locator(".btn-hero")).to_have_count(1)

    def test_pages_fit_a_phone_at_double_text_size(self):
        self.record("hhie-s", wearing=False, days_ago=200)
        self.record("sadl", wearing=True, days_ago=10)
        with self.saving_artifacts():
            for path in (
                "/questionnaire_list",
                "/questionnaire_list?wizard=1",
                "/questionnaire_list?concern=hearing_aid",
                self.answer_page("ioi-ha"),
                self.answer_page("hhia-s"),
            ):
                with self.subTest(path=path):
                    self.open(path, (320, 640))
                    if path.startswith("/questionnaire/"):
                        self.wait_for_questions()
                        self.main().get_by_role("button", name="這份問卷在問什麼？").click()
                    else:
                        for fold in self.main().locator("details > summary").all():
                            fold.click()
                    self.assert_fits_a_phone_at_double_text_size(path)


class GuideRedesign467Test(SavesFailureArtifacts, OnAPhone, StaticLiveServerTestCase):
    """#467 (the #466 mockup A, the owner's picks H1 + H2): my guide's long paragraphs folded;
    the chapters' folds open where a jump lands, and without JavaScript every part shows. (#779:
    the picks I1 + I2 went with the route.)"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def setUp(self):
        # 55 dB in both ears and 去找聽力師之前 read: 記錄聽力圖 and it are done, 您在這裡 is the
        # assessment, the second stop (ADR 0074).
        self.user = consented_user(username="guide_467")
        audiogram = Audiogram.objects.create(user=self.user, tested_on=date(2026, 10, 1))
        AudiogramPoint.objects.bulk_create(
            AudiogramPoint(audiogram=audiogram, ear=ear, conduction="air", frequency=f, db=55)
            for ear in ("right", "left")
            for f in (500, 1000, 2000, 4000)
        )
        GuideChapterView.objects.create(user=self.user, chapter="before-you-go")
        self.client.force_login(self.user)
        self.cookie = {
            "name": settings.SESSION_COOKIE_NAME,
            "value": self.client.cookies[settings.SESSION_COOKIE_NAME].value,
            "url": self.live_server_url,
        }

    def open(self, width=390, height=844, javascript=True, motion="no-preference"):
        self.context = self.browser.new_context(
            viewport={"width": width, "height": height},
            java_script_enabled=javascript,
            reduced_motion=motion,
        )
        self.context.add_cookies([self.cookie])
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.page = self.context.new_page()
        self.addCleanup(self.context.close)

    # The audiogram's long paragraphs wait behind 看完整說明. #779: the route's 您在這裡 card and
    # its solid button, its entrance and its rows that opened one at a time went with the route.
    def test_the_full_explanation_folded(self):
        self.open()
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/guide")
            open_audiogram_numbers(self.page)  # #780: its fold first
            threshold = self.main().get_by_role("region", name="身障鑑定門檻")
            certificate = threshold.get_by_text("身障補助要先有身心障礙證明", exact=False)
            expect(certificate).to_be_hidden()
            threshold.get_by_text("看完整說明").click()
            expect(certificate).to_be_visible()
            expect(threshold.get_by_text("怎麼算的", exact=True)).to_be_visible()

    LINKED_PARTS = (
        # A step's words, shown only with the fold open (readability batch 2); step 1's are on
        # a key card too, so step 2's.
        (
            "form-9",
            "steps-title",
            "帶申請表、身分證正本和九號表，到戶籍所在地的公所，也可以線上申請。",
        ),
        ("form-9", "issuer-title", "各縣市輔具中心"),
        ("form-9", "reapply", "再次申請簡易型，不需要重新評估。"),
        ("form-9", "without-certificate", "低收入戶老人配戴助聽器補助"),
        ("assessment", "apply-title", "帶公所給的鑑定表，到鑑定醫院"),
        ("types-and-prices", "sound-amplifier-title", "助聽器是醫療器材"),
        ("after-fitting", "record-title", "也可以戴著助聽器再做一次生活影響問卷"),
    )

    # H2: a jump from the route, 補助檢核 or the assistant lands on its part open, the others
    # folded; without JavaScript every part shows in full.
    def test_a_jump_lands_on_its_part_open(self):
        for javascript in (True, False):
            self.open(javascript=javascript)
            with self.saving_artifacts():
                for slug, anchor, inside in self.LINKED_PARTS:
                    with self.subTest(javascript=javascript, anchor=anchor):
                        # A new page each time: within one page a later jump opens its part
                        # and leaves the one open before.
                        self.page.goto("about:blank")
                        self.page.goto(f"{self.live_server_url}/guide/{slug}#{anchor}")
                        heading = self.main().locator(f"#{anchor}")
                        expect(heading).to_be_in_viewport()
                        expect(self.main().get_by_text(inside).first).to_be_visible()
                        folds = self.main().locator("[data-guide-fold]")
                        opened = self.main().locator("[data-guide-fold][open]")
                        if javascript:
                            mine = self.main().locator(f"section:has(#{anchor}) [data-guide-fold]")
                            expect(opened).to_have_count(mine.count())
                        else:
                            expect(opened).to_have_count(folds.count())

    # Readability batch 2 (the owner's A): 要怎麼辦？ shows the six steps' titles and time limits
    # and step 4's warning; each step's words show once 看每一步的說明 is opened.
    def test_form_9_steps_in_sight_their_words_behind_the_fold(self):
        self.open()
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/guide/form-9")
            section = self.main().locator("section", has=self.page.locator("#steps-title"))
            expect(section.locator("ol.step-list > li")).to_have_count(6)
            for words in (
                "做評估，拿到九號表",
                "到公所申請",
                "等核定通知",
                "購買並請款",
                "使用效益驗證",
                "核銷",
                "3 個月內有效",
                "10 天內核定",
                "6 個月內",
                "配戴 1–3 個月內",
                "1 個月內撥款",
                "先拿到核定通知再買，沒核定就先買的不補助。",
            ):
                with self.subTest(words=words):
                    expect(section.get_by_text(words, exact=True)).to_be_visible()
            words = section.get_by_text("找聽力師或縣市輔具中心。九號表 3 個月內有效。")
            expect(words).to_be_hidden()
            expect(section.get_by_text("身心障礙者輔具費用補助辦法").first).to_be_visible()
            section.get_by_text("看每一步的說明", exact=True).click()
            expect(words).to_be_visible()

    # The steps' words are outside their fold, so they wait unseen while the guide's folds are
    # pending too (the self-review): with guide.js held back they never show before the page's
    # 3-second fallback, then show as the open fold says.
    def test_form_9_steps_words_do_not_flash_before_the_folds_settle(self):
        self.open()
        with self.saving_artifacts():
            self.page.route("**/guide.js", lambda route: route.abort())
            self.page.goto(f"{self.live_server_url}/guide/form-9")
            expect(self.page.locator("html")).to_have_class(re.compile(r"\bguide-folds-pending\b"))
            words = self.main().get_by_text("帶申請表、身分證正本和九號表")
            expect(words).to_be_hidden()
            expect(self.main().get_by_text("做評估，拿到九號表", exact=True)).to_be_visible()
            expect(self.page.locator("html")).not_to_have_class(
                re.compile(r"\bguide-folds-pending\b"), timeout=5000
            )
            expect(words).to_be_visible()

    def test_a_chapter_opened_at_its_top_has_its_parts_folded(self):
        self.open()
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/guide/form-9")
            expect(self.main().locator("[data-guide-fold][open]")).to_have_count(0)
            expect(self.main().locator(".key-card")).to_have_count(3)
            expect(self.page.locator("html")).not_to_have_class(
                re.compile(r"\bguide-folds-pending\b")
            )

    # Source links in small print are 44px tall to tap, in the parts and in the footer's list.
    def test_source_links_are_tall_enough_to_tap(self):
        self.open(javascript=False)
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/guide/form-9")
            self.main().get_by_text("資料來源", exact=True).click()
            links = self.main().locator(".guide-source a, .guide-sources li > a")
            self.assertGreater(links.count(), 5)
            for link in links.all():
                with self.subTest(link=link.inner_text()):
                    self.assertGreaterEqual(link.bounding_box()["height"], 44)

    # The owner's decision (2026-11-12, #463's --choice-border): a stop question's choices are
    # framed in the fields' grey, 4.7:1 on white, at a chapter's foot (#779: no longer a route).
    def test_stop_question_choices_have_the_fields_edge(self):
        Submission.objects.create(
            user=self.user,
            questionnaire=Questionnaire.objects.create(questionnaire_name="HHIE-S", code="hhie-s"),
            wearing_hearing_aid=True,
        )
        self.open()
        with self.saving_artifacts():
            for path, question in (("/guide/after-fitting", "#stop-question .stop-question"),):
                with self.subTest(path=path):
                    self.page.goto(f"{self.live_server_url}{path}")
                    choices = self.main().locator(f"{question} div.choice-group label")
                    self.assertGreater(choices.count(), 1)
                    for choice in choices.all():
                        colour = choice.evaluate("el => getComputedStyle(el).borderTopColor")
                        self.assertEqual(colour, "rgb(108, 117, 125)")


class LearnFamilyQaT469Test(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """#469 (spec #453, the #468 mockup): the redesigned 了解, 家人專區 and 問答小助手 pages fit a
    320px phone at double text size with their folds open, and the folds open in place."""

    def test_pages_fit_a_phone_at_double_text_size_with_their_folds_open(self):
        pages = (
            ("/learn", ()),
            ("/family", ("details.family-sources",)),
            ("/family/hearing-aids", ("#aid-title", "details.family-sources")),
            ("/family/talk", ("details.family-sources",)),
            ("/family/visits", ("details.family-sources",)),
            ("/qa", ()),
            ("/qa/brands-and-shops", ("details.result-details",)),
        )
        with self.saving_artifacts():
            for path, folds in pages:
                with self.subTest(path=path):
                    self.open(path, (320, 640), signed_in=False)
                    for fold in folds:
                        self.main().locator(f"{fold} > summary").click()
                        expect(self.main().locator(fold)).to_have_attribute("open", "")
                    self.assert_fits_a_phone_at_double_text_size(path)

    # The talk page's nine drawings stay whole inside the page, wide enough to read.
    def test_talk_drawings_stay_whole_at_double_text_size(self):
        with self.saving_artifacts():
            self.open("/family/talk", (320, 640), signed_in=False)
            self.assert_fits_a_phone_at_double_text_size("/family/talk")
            drawings = self.main().locator("ul.tips svg.care-drawing")
            expect(drawings).to_have_count(9)
            for drawing in drawings.all():
                box = drawing.bounding_box()
                self.assertGreaterEqual(box["x"], 0)
                self.assertLessEqual(box["x"] + box["width"], 320)
                self.assertGreater(box["width"], 150)

    # The owner's call (2026-11-12): every choice's edge is the fields' #6c757d (4.7:1 on white).
    def test_choices_have_the_fields_edge(self):
        with self.saving_artifacts():
            for path in (
                "/family/talk",
                "/family/reluctant",
                "/family/hearing-aids",
                "/family/visits/subsidy",
            ):
                with self.subTest(path=path):
                    self.open(path, (390, 844), signed_in=False)
                    choices = self.main().locator("div.choice-group label")
                    self.assertGreater(choices.count(), 0)
                    for choice in choices.all():
                        self.assertEqual(self.style(choice, "borderTopColor"), "rgb(108, 117, 125)")

    # The owner's call (2026-11-12): a jump to 陪伴配戴助聽器, as from the shared report, opens its
    # fold, as the guide's chapters open the part a jump lands on; opened plainly, it stays
    # folded; without JavaScript its tips show.
    def test_a_jump_to_the_aid_row_opens_it(self):
        share = ReportShare.objects.create(user=consented_user(username="t469_jump"))
        tip = "剛開始不習慣是正常的"

        def aid():
            return self.main().locator("details#aid-title")

        with self.saving_artifacts():
            self.open(f"/shared/{share.token}/report", (390, 844), signed_in=False)
            self.main().get_by_role("link", name="陪伴配戴助聽器").click()
            expect(self.page).to_have_url(f"{self.live_server_url}/family/hearing-aids#aid-title")
            expect(aid()).to_have_attribute("open", "")
            expect(aid().get_by_text(tip)).to_be_visible()

            self.open("/family/hearing-aids", (390, 844), signed_in=False)
            expect(aid()).not_to_have_attribute("open", "")
            expect(aid().get_by_text(tip)).to_be_hidden()

            aids = "/family/hearing-aids"
            self.open(aids, (390, 844), signed_in=False, java_script_enabled=False)
            expect(aid().get_by_text(tip)).to_be_visible()

    # The assistant's urgent answer: the whole red box is one link, big enough to tap.
    def test_the_urgent_box_is_one_link(self):
        with self.saving_artifacts():
            self.open("/qa", (390, 844), signed_in=False)
            box = self.main().locator("a.family-urgent-link")
            self.assertGreaterEqual(box.bounding_box()["height"], 44)
            box.click()
            expect(self.page).to_have_url(f"{self.live_server_url}/qa/sudden-hearing-loss")

    # 補助檢核, sent: the questions fold away under the result and open in place to change.
    def test_subsidy_questions_fold_under_the_result(self):
        answers = {
            "certificate": "neither",
            "residence": "yes",
            "progress": "no_form",
            "purchase": "not_bought",
            "previous": "unsure",
        }
        with self.saving_artifacts():
            self.open("/family/visits/subsidy", (320, 640), signed_in=False)
            for name, value in answers.items():
                self.main().locator(f'input[name="{name}"][value="{value}"]').check()
            self.main().get_by_role("button", name="送出").click()
            self.page.wait_for_load_state("load")
            fold = self.main().locator("details", has_text="改答案，再檢核一次")
            send = fold.get_by_role("button", name="送出")
            expect(send).to_be_hidden()
            fold.locator("summary").click()
            expect(send).to_be_visible()
            self.assertEqual(self.style(send, "backgroundColor"), "rgb(255, 255, 255)")
            self.assert_fits_a_phone_at_double_text_size("/family/visits/subsidy, sent")


class ButtonSpacingT453Test(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """#453 acceptance (the owner, 2026-11-12): a wide button keeps at least 12px from the
    words and pictures above and below it. #456 gave buttons no margin of their own, so where the
    thing before or after was not a paragraph (a row of facts, a heading, a fold) they touched;
    each of those places now leaves 1rem."""

    fixtures = ("questions_fixture.json",)
    LEAST = 12
    # Every visible button at least half the main column wide, with the nearest visible words or
    # picture straight above and below it (overlapping it sideways); those closer than LEAST.
    CLOSE = """(least) => {
      const main = document.querySelector('main') || document.body;
      const seen = (el) => {
        const r = el.getBoundingClientRect();
        const s = getComputedStyle(el);
        return r.width > 0 && r.height > 0 && s.visibility !== 'hidden';
      };
      const width = main.getBoundingClientRect().width;
      const buttons = [...main.querySelectorAll('.btn:not(.btn-link)')]
        .filter((b) => seen(b) && b.getBoundingClientRect().width > width / 2);
      const pictures = ['IMG', 'svg', 'TABLE', 'CANVAS'];
      const things = [...main.querySelectorAll('*')].filter((el) => seen(el) && (
        pictures.includes(el.tagName)
        || [...el.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim())));
      const close = [];
      for (const b of buttons) {
        const box = b.getBoundingClientRect();
        let above = Infinity, below = Infinity;
        for (const el of things) {
          if (el.contains(b) || b.contains(el) || el.closest('svg') !== el && el.closest('svg')) {
            continue;
          }
          const r = el.getBoundingClientRect();
          if (r.right <= box.left || r.left >= box.right) continue;
          if (r.bottom <= box.top + 1) above = Math.min(above, box.top - r.bottom);
          if (r.top >= box.bottom - 1) below = Math.min(below, r.top - box.bottom);
        }
        if (above < least || below < least) {
          close.push(`${b.textContent.trim()}: ${Math.round(above)} above, ${Math.round(below)}`
            + ' below');
        }
      }
      return close;
    }"""

    def test_wide_buttons_keep_clear_of_the_words_around_them(self):
        user = consented_user(username="button_spacing_e2e")
        hhie_s = Questionnaire.objects.get(code="hhie-s")
        for scores in ([2] * 10, [4] * 10):
            record = Submission.objects.create(user=user, questionnaire=hhie_s)
            Answer.objects.bulk_create(
                Answer(submission=record, question=question, score=score)
                for question, score in zip(hhie_s.questions.all(), scores, strict=True)
            )
        # Sharing, so the share page shows 傳給家人 and 複製連結.
        ReportShare.objects.create(user=user)
        self.sign_in(user)
        pages = (
            ("/", False),
            ("/login", False),
            ("/my_hearing", True),
            ("/report", True),
            ("/share", True),
        )
        for path, signed_in in pages:
            with self.subTest(path=path):
                self.open(path, signed_in=signed_in)
                with self.saving_artifacts():
                    self.assertEqual(self.page.evaluate(self.CLOSE, self.LEAST), [])


class LearnStackT754Test(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """#754 (spec #741 acceptance 51, 54, 56; P22, P23): the 了解 page's stacked cards, each
    with its own drawing that plays once when its card comes to the front; the list below."""

    # The animations on the page's main, each with its drawing's card; not the transitions of a
    # card changing place or a button pressed.
    ANIMATIONS = """() => document.getAnimations()
        .filter(a => a instanceof CSSAnimation && a.effect.target.closest('main'))
        .map(a => ({ name: a.animationName, state: a.playState,
                     card: a.effect.target.closest('.card-stack-card')?.ariaLabel ?? null,
                     iterations: a.effect.getComputedTiming().iterations,
                     end: a.effect.getComputedTiming().endTime }))"""

    def front(self, place, title):
        card = self.main().get_by_role("group", name=f"第 {place} 張，共 5 張：{title}")
        expect(card).to_be_visible()
        expect(self.main().locator(".card-stack-position")).to_have_text(
            f"第 {place} 張，共 5 張：{title}"
        )
        return card

    def test_each_card_s_drawing_plays_once_when_it_comes_to_the_front(self):
        self.open("/learn", signed_in=False)
        with self.saving_artifacts():
            # Not logged in, the simulator first: the canvas's sound wave, its 14 bars.
            self.front(1, "聽損模擬")
            drawings = self.main().locator(".card-stack-card [data-play-in-view]")
            expect(drawings.first).to_have_attribute("data-in-view", "")
            # The ones behind wait for their card.
            for n in range(1, 5):
                with self.subTest(card=n + 1):
                    self.assertIsNone(drawings.nth(n).get_attribute("data-in-view"))
            animations = self.page.evaluate(self.ANIMATIONS)
            played = [a for a in animations if a["state"] != "paused"]
            self.assertEqual(len(played), 14)
            self.assertEqual({a["card"] for a in played}, {"第 1 張，共 5 張：聽損模擬"})
            # Held on their first frame: the ring, the family's three, the bubble, the shield.
            held = [a for a in animations if a["state"] == "paused"]
            self.assertEqual(len(held), 6)
            self.assertNotIn("第 1 張，共 5 張：聽損模擬", {a["card"] for a in held})
            # Then each card's own, once, when it comes forward: within 4 seconds (ADR 0006).
            plays = {}
            for place, title in (
                (2, "了解助聽器選配與補助"),
                (3, "家人專區"),
                (4, "問答小助手"),
                (5, "關於聽伴"),
            ):
                self.main().get_by_role("button", name="下一張").click()
                self.front(place, title)
                expect(drawings.nth(place - 1)).to_have_attribute("data-in-view", "")
                name = f"第 {place} 張，共 5 張：{title}"
                plays[title] = [a for a in self.page.evaluate(self.ANIMATIONS) if a["card"] == name]
            self.assertEqual(
                {title: sorted({a["name"] for a in played}) for title, played in plays.items()},
                {
                    "了解助聽器選配與補助": ["play-once-draw"],
                    "家人專區": ["play-once-fade"],
                    "問答小助手": ["play-once-stamp"],
                    "關於聽伴": ["play-once-slide-up"],
                },
            )
            for played in plays.values():
                for animation in played:
                    with self.subTest(animation=animation):
                        self.assertNotEqual(animation["state"], "paused")
                        self.assertEqual(animation["iterations"], 1)
                        self.assertLessEqual(animation["end"], 4000)
            # The front card's white button opens its item.
            self.front(5, "關於聽伴").get_by_role("link", name="認識聽伴").click()
            expect(self.page).to_have_url(f"{self.live_server_url}/about")

    def test_reduced_motion_plays_nothing(self):
        # Acceptance 54.
        self.open("/learn", signed_in=False)
        self.page.emulate_media(reduced_motion="reduce")
        self.page.reload()
        with self.saving_artifacts():
            self.front(1, "聽損模擬")
            self.main().get_by_role("button", name="下一張").click()
            self.front(2, "了解助聽器選配與補助")
            self.assertEqual(self.page.evaluate(self.ANIMATIONS), [])

    def test_without_javascript_the_first_card_and_the_list(self):
        # Spec #741 story 51, #754's acceptance 3.
        self.open("/learn", signed_in=False, java_script_enabled=False)
        with self.saving_artifacts():
            cards = self.main().locator(".card-stack-card")
            expect(cards).to_have_count(5)
            expect(cards.first).to_be_visible()
            expect(cards.first).to_contain_text("聽損模擬")
            expect(cards.first.get_by_role("link", name="聽聽看")).to_be_visible()
            for n in range(1, 5):
                expect(cards.nth(n)).to_be_hidden()
            expect(self.main().locator(".card-stack-controls")).to_be_hidden()
            expect(self.main().get_by_role("list").get_by_role("link")).to_have_count(5)


class HearingLossSimulatorTest(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """#487 (spec #484, the #485 mockup E1 + V1): from 了解 to the hearing loss simulator, a degree,
    play and the sentence; #488 the restaurant under it. Playwright's Chromium cannot decode AAC,
    so what is checked is that a sound downloads when needed and not before; how it sounds is the
    owner's to hear."""

    def test_from_learn_pick_a_degree_play_and_show_the_sentence(self):
        with self.saving_artifacts():
            self.open("/learn", signed_in=False)
            audio = []
            self.page.on(
                "request",
                lambda request: (
                    audio.append(urlparse(request.url).path)
                    if request.url.endswith(".m4a")
                    else None
                ),
            )
            self.main().get_by_role("link", name=re.compile("^聽損模擬")).click()
            expect(self.page).to_have_url(re.compile(r"/learn/simulator$"))
            main = self.main()
            main.get_by_role("button", name="中度").click()
            expect(main.get_by_role("button", name="中度")).to_have_attribute(
                "aria-pressed", "true"
            )
            expect(main.locator(".simulator-line")).to_have_text("中度：常聽不完整")
            # Acceptance 21: nothing downloads before the play button.
            self.assertEqual(audio, [])
            # Held, so the sentence is still loading: playing, whatever the browser can decode.
            self.page.route(re.compile(r"\.m4a$"), lambda route: None)
            with self.page.expect_request(re.compile(r"sentence-1\.m4a$")):
                main.get_by_role("button", name="播放").click()
            self.assertEqual(len(audio), 1)
            self.assertTrue(audio[0].endswith("sentence-1.m4a"))
            expect(main.get_by_role("button", name="暫停")).to_be_visible()
            main.get_by_role("button", name="顯示這句話").click()
            expect(main.get_by_text("星期四下午三點去看醫生。")).to_be_visible()
            # #488: the restaurant downloads only once 餐廳 is picked and a sentence plays.
            main.get_by_role("button", name="暫停").click()
            self.assertFalse(any(path.endswith("restaurant.m4a") for path in audio))
            main.get_by_role("button", name="餐廳").click()
            expect(main.get_by_role("button", name="餐廳")).to_have_attribute(
                "aria-pressed", "true"
            )
            with self.page.expect_request(re.compile(r"restaurant\.m4a$")):
                main.get_by_role("button", name="播放").click()
            self.assertEqual(sum(path.endswith("restaurant.m4a") for path in audio), 1)

    def test_fits_a_phone_at_double_text_size(self):
        with self.saving_artifacts():
            self.open("/learn/simulator", (320, 640), signed_in=False)
            self.main().locator(".simulator-play").wait_for()
            self.assert_fits_a_phone_at_double_text_size("hearing loss simulator")
            # The play button stays round on its own row, the arrows under it.
            play = self.main().locator(".simulator-play").bounding_box()
            self.assertAlmostEqual(play["width"], play["height"], delta=1)
            for name in ("上一句", "下一句"):
                with self.subTest(button=name):
                    step = self.main().get_by_role("button", name=name).bounding_box()
                    self.assertGreaterEqual(step["y"], play["y"] + play["height"])
                    self.assertGreaterEqual(step["height"], 44)

    def test_keyboard_alone_picks_a_degree_and_switches_to_normal_hearing(self):
        # Acceptance 20: Tab and Enter or the space bar, each control saying its state.
        with self.saving_artifacts():
            self.open("/learn/simulator", signed_in=False)
            main = self.main()
            main.get_by_role("button", name="高頻下降").focus()
            self.page.keyboard.press("Tab")
            self.page.keyboard.press("Tab")
            self.page.keyboard.press("Enter")
            expect(main.get_by_role("button", name="中度")).to_have_attribute(
                "aria-pressed", "true"
            )
            main.get_by_role("button", name="正常聽").focus()
            self.page.keyboard.press(" ")
            expect(main.get_by_role("button", name="正常聽")).to_have_attribute(
                "aria-pressed", "true"
            )
            expect(main.locator(".simulator-line")).to_have_text("正常聽：每一種聲音都聽得到")
            # #488: and 餐廳.
            main.get_by_role("button", name="餐廳").focus()
            self.page.keyboard.press(" ")
            expect(main.get_by_role("button", name="餐廳")).to_have_attribute(
                "aria-pressed", "true"
            )

    def test_every_control_is_big_enough_and_every_word_at_least_body_size(self):
        # Acceptance 19 at a phone's width: 44 x 44 and 1rem (18px) at least.
        with self.saving_artifacts():
            self.open("/learn/simulator", signed_in=False)
            player = self.main().locator(".simulator-chips, .simulator-player")
            for button in player.get_by_role("button").all():
                with self.subTest(button=button.get_attribute("aria-label") or button.inner_text()):
                    box = button.bounding_box()
                    self.assertGreaterEqual(box["width"], 44)
                    self.assertGreaterEqual(box["height"], 44)
            sizes = self.main().evaluate(
                """main => [...main.querySelectorAll(".simulator-chips *, .simulator-player *")]
                    .filter(el => [...el.childNodes].some(n => n.nodeType === 3 && n.data.trim()))
                    .map(el => parseFloat(getComputedStyle(el).fontSize))"""
            )
            self.assertGreaterEqual(min(sizes), self.rem())

    def test_controls_change_colour_when_pressed(self):
        # ADR 0028: a phone shows a press by colour too, not only a mouse's hover.
        with self.saving_artifacts():
            self.open("/learn/simulator", signed_in=False)
            self.main().locator(".simulator-play").wait_for()
            devtools = self.context.new_cdp_session(self.page)
            devtools.send("DOM.enable")
            devtools.send("CSS.enable")
            root = devtools.send("DOM.getDocument")["root"]["nodeId"]
            for selector in (
                '.simulator-chip[aria-pressed="false"]',
                '.simulator-switch button[aria-pressed="false"]',
                ".simulator-play",
                ".simulator-step",
                ".simulator-reveal",
            ):
                with self.subTest(selector=selector):
                    node = devtools.send(
                        "DOM.querySelector", {"nodeId": root, "selector": selector}
                    )["nodeId"]
                    control = self.page.locator(selector).first
                    rest = self.style(control, "backgroundColor")
                    devtools.send(
                        "CSS.forcePseudoState", {"nodeId": node, "forcedPseudoClasses": ["active"]}
                    )
                    self.assertNotEqual(self.style(control, "backgroundColor"), rest)
                    devtools.send(
                        "CSS.forcePseudoState", {"nodeId": node, "forcedPseudoClasses": []}
                    )


class GuestSaveFromCardTest(SavesFailureArtifacts, OnAPhone, StaticLiveServerTestCase):
    """#496 (spec #492 acceptance 34, the first route): a guest answers HHIE-S, registers from the
    save card and agrees; 我的紀錄 has that record with the same score."""

    fixtures = ("questions_fixture.json",)

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def setUp(self):
        self.context = self.browser.new_context(**self.playwright.devices["Pixel 7"])
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.page = self.context.new_page()
        self.addCleanup(self.context.close)

    def guest_answers_hhie_s(self):
        # 常常 on items 1-3, 從未 on the rest: 12, 輕度到中度影響.
        self.page.goto(f"{self.live_server_url}/questionnaire_list")
        self.main().get_by_role("group", name="您目前的實際年齡？").get_by_label(
            "65 歲以上", exact=True
        ).check()
        self.main().get_by_role("button", name="下一步").click()
        self.answer("沒戴")
        self.next()
        for number in range(1, QUESTION_COUNT + 1):
            self.answer("常常" if number <= 3 else "從未", number=number)
            if number < QUESTION_COUNT:
                self.next()
        self.main().get_by_role("button", name="送出").click()
        expect(self.page).to_have_url(re.compile(r"/guest/result/hhie-s$"))
        expect(self.main().locator("#result-score")).to_contain_text("總分 12 分")

    def guest_results(self):
        return self.page.evaluate(
            "Object.keys(localStorage).filter(key => key.startsWith('hearwell:guest-result:'))"
        )

    def register_from_the_card(self):
        card = self.main().locator(".result-next")
        expect(card.get_by_role("heading", name="註冊保存", exact=True)).to_be_visible()
        # The days left went in the owner's 2026-11-27 walkthrough.
        expect(card).not_to_contain_text("還留")
        card.get_by_role("link", name="註冊保存").click()
        self.page.get_by_label("使用者名稱").fill("e2e_guest")
        self.page.get_by_label("電子郵件").fill("e2e_guest@example.com")
        self.page.get_by_label("密碼", exact=True).fill("Fake-pass-2468")
        self.page.get_by_label("密碼確認", exact=True).fill("Fake-pass-2468")
        self.main().get_by_role("button", name="註冊").click()

    def test_registering_from_the_card_saves_it_with_the_same_score(self):
        with self.saving_artifacts():
            self.guest_answers_hhie_s()
            self.register_from_the_card()
            self.main().get_by_role("button", name="我同意，保存結果", exact=True).click()
            # Saved without being asked. The feedback batch (F3): the page stays with its box,
            # focus on its title, and 看我的下一步 opens the home page's 照顧旅程.
            saved = self.main().get_by_role("heading", name="結果已經保存")
            expect(saved).to_be_visible()
            expect(saved).to_be_focused()
            expect(self.page).to_have_url(re.compile(r"/guest/save"))
            self.assert_fits_a_phone_at_double_text_size("the save page's box", 412)
            self.double_text(on=False)
            self.main().get_by_role("link", name="看我的下一步").click()
            expect(self.main().locator("a.journey-tile")).to_contain_text("12 分")
            record = Submission.objects.get(user__username="e2e_guest")
            self.assertEqual(record.result.total, 12)
            self.assertEqual(record.result.level["text"], "輕度到中度影響")
            self.assertEqual(self.guest_results(), [])

    def test_the_bird_says_done_only_right_after_sending(self):
        """The owner, 2026-11-21, as on a signed-in result page: just sent, 辛苦了，看看結果;
        opened again from the home page's tile or reloaded, 這是您這一次的結果 (the bubble's one
        line since the owner's 2026-11-27 walkthrough). A guest has no green line either way."""
        bird = self.main().locator(".bird-dialogue")
        with self.saving_artifacts():
            self.guest_answers_hhie_s()
            expect(bird.locator(".bird-title")).to_have_text("辛苦了，看看結果")
            expect(self.main().locator(".result-saved")).to_have_count(0)
            self.page.goto(f"{self.live_server_url}/")
            self.main().locator("#guest-home").get_by_role("link").first.click()
            expect(self.page).to_have_url(re.compile(r"/guest/result/hhie-s$"))
            expect(self.main().locator("#result-score")).to_contain_text("總分 12 分")
            expect(bird.locator(".bird-title")).to_have_text("這是您這一次的結果")
            self.page.reload()
            expect(self.main().locator("#result-score")).to_contain_text("總分 12 分")
            expect(bird.locator(".bird-title")).to_have_text("這是您這一次的結果")
            expect(self.main().locator(".result-saved")).to_have_count(0)

    def test_declining_the_consent_keeps_the_guest_result(self):
        """#492 acceptance 28: 不同意 logs out home, the guest result still in the browser."""
        with self.saving_artifacts():
            self.guest_answers_hhie_s()
            self.register_from_the_card()
            self.main().get_by_role("button", name="不同意", exact=True).click()
            expect(self.page).to_have_url(f"{self.live_server_url}/")
            # Self-review P2: and the logged-out home shows it, a tile opening its page.
            tile = self.main().locator("#guest-home").get_by_role("link")
            expect(tile).to_have_count(1)
            expect(tile).to_contain_text("您有一份還沒保存的結果")
            expect(tile).to_contain_text("12 分")
            expect(tile).to_have_attribute("href", "/guest/result/hhie-s")
            self.assertEqual(self.guest_results(), ["hearwell:guest-result:hhie-s"])
            self.assertFalse(Submission.objects.exists())

    def log_in(self, username):
        self.main().get_by_label("使用者名稱").fill(username)
        self.main().get_by_label("密碼", exact=True).fill("Fake-pass-2468")
        self.main().get_by_role("button", name="登入").click()

    def test_an_address_from_the_card_typed_in_asks_first(self):
        """Codex cross review of #492, Spec 1 (second round): ?from=card typed or sent, the save
        card never pressed in this tab, shows the question on the real page, and 不要 works."""
        consented_user(username="typed_card_e2e", password="Fake-pass-2468")
        with self.saving_artifacts():
            self.guest_answers_hhie_s()
            self.page.goto(f"{self.live_server_url}/login?next=%2Fguest%2Fsave%3Ffrom%3Dcard")
            self.log_in("typed_card_e2e")
            expect(self.page).to_have_url(f"{self.live_server_url}/guest/save?from=card")
            expect(
                self.main().get_by_role("heading", name="要把這次結果存到這個帳號嗎？")
            ).to_be_visible()
            expect(self.main().get_by_text("正在保存，請稍候。")).to_be_hidden()
            self.assertFalse(Submission.objects.exists())
            self.main().get_by_role("button", name="不要，清掉這次結果").click()
            expect(self.page).to_have_url(f"{self.live_server_url}/")
            self.assertFalse(Submission.objects.exists())
            self.assertEqual(self.guest_results(), [])

    def test_logging_in_from_the_card_saves_it_to_that_account(self):
        """#492 acceptance 23 (Codex cross review, second round): 登入保存 on the card, an account
        there already, and the record is that account's, saved without being asked."""
        consented_user(username="card_login_e2e", password="Fake-pass-2468")
        with self.saving_artifacts():
            self.guest_answers_hhie_s()
            self.main().locator(".result-next").get_by_role("link", name="登入保存").click()
            self.log_in("card_login_e2e")
            expect(self.main().get_by_role("heading", name="結果已經保存")).to_be_visible()
            record = Submission.objects.get()
            self.assertEqual(record.user.username, "card_login_e2e")
            self.assertEqual(record.result.total, 12)
            self.assertEqual(self.guest_results(), [])

    def test_registering_from_the_top_asks_and_yes_saves_it_to_the_new_account(self):
        """#492 acceptance 26 (Codex cross review, second round): registering not from the save
        card (the header's 登入 since #748, then 註冊新帳號), agreeing, the question, and only 要
        makes the record in the new account."""
        with self.saving_artifacts():
            self.guest_answers_hhie_s()
            self.page.get_by_role("banner").get_by_role("link", name="登入").click()
            self.main().get_by_role("link", name="註冊新帳號").click()
            self.page.get_by_label("使用者名稱").fill("top_register_e2e")
            self.page.get_by_label("電子郵件").fill("top_register_e2e@example.com")
            self.page.get_by_label("密碼", exact=True).fill("Fake-pass-2468")
            self.page.get_by_label("密碼確認", exact=True).fill("Fake-pass-2468")
            self.main().get_by_role("button", name="註冊").click()
            self.main().get_by_role("button", name="我同意，開始篩檢", exact=True).click()
            expect(self.page).to_have_url(f"{self.live_server_url}/guest/save")
            expect(
                self.main().get_by_role("heading", name="要把這次結果存到這個帳號嗎？")
            ).to_be_visible()
            self.assertFalse(Submission.objects.exists())
            self.main().get_by_role("button", name="要，存進這個帳號").click()
            expect(self.main().get_by_role("heading", name="結果已經保存")).to_be_visible()
            # 看這次的紀錄 opens 我的紀錄 (the feedback batch, F3).
            self.main().get_by_role("link", name="看這次的紀錄").click()
            expect(self.page).to_have_url(f"{self.live_server_url}/my_hearing")
            record = Submission.objects.get()
            self.assertEqual(record.user.username, "top_register_e2e")
            self.assertEqual(record.result.total, 12)
            self.assertEqual(self.guest_results(), [])


class GuestClearTest(SavesFailureArtifacts, OnAPhone, StaticLiveServerTestCase):
    """#498 (#492 acceptance 34, the third route): a guest finishes HHIE-S, clears the result and
    going back shows none of it; 不要 first changes nothing (acceptance 16)."""

    fixtures = ("questions_fixture.json",)
    CONFIRM = "清除後就找不回來了，確定嗎？"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def setUp(self):
        self.hhie_s = Questionnaire.objects.get(code="hhie-s")
        self.context = self.browser.new_context(**self.playwright.devices["Pixel 7"])
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.page = self.context.new_page()
        self.addCleanup(self.context.close)

    def kept(self):
        return self.page.evaluate("localStorage.getItem('hearwell:guest-result:hhie-s')")

    def test_cleared_and_not_seen_going_back(self):
        with self.saving_artifacts():
            home = f"{self.live_server_url}/"
            self.page.goto(home)
            self.page.goto(f"{self.live_server_url}/questionnaire/{self.hhie_s.pk}")
            self.answer("沒戴")
            self.next()
            for number in range(1, QUESTION_COUNT + 1):
                self.answer("有時", number)
                if number < QUESTION_COUNT:
                    self.next()
            self.main().get_by_role("button", name="送出").click()
            expect(self.page).to_have_url(f"{self.live_server_url}/guest/result/hhie-s")
            score = self.main().get_by_text("總分 20 分")
            expect(score).to_be_visible()
            self.assertIsNotNone(self.kept())
            # Codex cross review of #492, acceptance 7: with the result on screen, and again once
            # the result page has scored it anew (opened again, not just finished), no record.
            self.assertEqual((Submission.objects.count(), Answer.objects.count()), (0, 0))
            self.page.reload()
            expect(score).to_be_visible()
            self.assertEqual((Submission.objects.count(), Answer.objects.count()), (0, 0))

            clear_row = self.main().locator("details[data-guest-clear] > summary")
            question = self.main().get_by_text(self.CONFIRM)
            expect(clear_row).to_have_text("清除這次結果")
            expect(question).to_be_hidden()
            clear_row.click()
            expect(question).to_be_focused()
            no = self.main().get_by_role("button", name="不要")
            expect(no).to_be_in_viewport()

            # 不要: folded back, focus on the row, the result as it was.
            no.click()
            expect(question).to_be_hidden()
            expect(clear_row).to_be_focused()
            expect(score).to_be_visible()
            self.assertIsNotNone(self.kept())

            clear_row.click()
            self.main().get_by_role("button", name="清除", exact=True).click()
            expect(self.page).to_have_url(home)
            self.assertIsNone(self.kept())

            # Back: the result page is gone from the history, and nothing shows its result.
            self.page.go_back()
            self.page.wait_for_load_state("load")
            self.assertNotIn("/guest/result/", self.page.url)
            expect(self.main()).not_to_contain_text("總分")


class GuestResultGaugeTest(SavesFailureArtifacts, OnAPhone, StaticLiveServerTestCase):
    """Codex cross review of #741, item 2: the guest result page puts its result in once the
    score comes back, after in-view.js set up; the gauge's arc still draws itself to its end."""

    fixtures = ("questions_fixture.json",)

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def setUp(self):
        self.hhie_s = Questionnaire.objects.get(code="hhie-s")
        self.context = self.browser.new_context(
            **self.playwright.devices["Pixel 7"], reduced_motion="no-preference"
        )
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.page = self.context.new_page()
        self.addCleanup(self.context.close)

    def test_a_late_guest_result_s_arc_draws_to_its_end(self):
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/questionnaire/{self.hhie_s.pk}")
            self.answer("沒戴")
            self.next()
            for number in range(1, QUESTION_COUNT + 1):
                self.answer("有時", number)
                if number < QUESTION_COUNT:
                    self.next()
            self.main().get_by_role("button", name="送出").click()
            expect(self.page).to_have_url(f"{self.live_server_url}/guest/result/hhie-s")
            expect(self.main().get_by_text("總分 20 分")).to_be_visible()

            # Opened again with the score held back a second: the page set up long before.
            held = []
            self.page.route("**/api/guest-scores/", lambda route: held.append(route))
            self.page.reload()
            self.page.wait_for_load_state("load")
            for _ in range(100):  # 5 seconds for the request to arrive
                if held:
                    break
                self.page.wait_for_timeout(50)
            self.page.wait_for_timeout(1000)
            held[0].continue_()

            ruler = self.main().locator(".score-ruler")
            expect(ruler).to_be_visible()
            expect(ruler.locator(".score-ruler-you")).to_have_text("您 20 分")
            expect(ruler.locator(".score-ruler-band-current")).to_have_css("opacity", "1")


class GuestAnswerAfterFiveSecondsTest(SavesFailureArtifacts, OnAPhone, StaticLiveServerTestCase):
    """The owner's acceptance (#492): the 5-second fallback (I3) asked a guest to register even when
    React had loaded, the note and its button over working questions. Past 5 seconds, a loaded
    page keeps its questions and no note."""

    fixtures = ("questions_fixture.json",)

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def setUp(self):
        self.hhie_s = Questionnaire.objects.get(code="hhie-s")
        self.context = self.browser.new_context(**self.playwright.devices["Pixel 7"])
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.page = self.context.new_page()
        self.addCleanup(self.context.close)

    def test_a_loaded_page_shows_no_note_after_5_seconds(self):
        with self.saving_artifacts():
            self.page.clock.install()
            self.page.goto(f"{self.live_server_url}/questionnaire/{self.hhie_s.pk}")
            wearing = self.main().get_by_role("radio", name="沒戴")
            expect(wearing).to_be_visible()
            self.page.clock.run_for(6000)
            expect(self.main().locator("#answer-guest-fallback")).to_be_hidden()
            expect(self.main().get_by_role("link", name="註冊新帳號")).to_have_count(0)
            expect(wearing).to_be_visible()


class GuestHomeTest(SavesFailureArtifacts, OnAPhone, StaticLiveServerTestCase):
    """#499 (#492 acceptance 1 and 21): the way to screening on the logged-out home (the blue hero
    card's 開始 since spec #741, #752) opens the wizard's age step; after answering, the home
    shows that result above the card, the whole tile a link to its page (#741 acceptance 43)."""

    fixtures = ("questions_fixture.json",)

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def setUp(self):
        # The browser's day is the site's (TIME_ZONE), as the tile's day is the browser's.
        self.context = self.browser.new_context(
            **self.playwright.devices["Pixel 7"], timezone_id="Asia/Taipei"
        )
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.page = self.context.new_page()
        self.addCleanup(self.context.close)

    def test_start_answers_first_and_the_home_shows_the_kept_result(self):
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/")
            expect(self.main().locator("#guest-home")).to_be_hidden()
            self.main().locator(".hero-card").get_by_role("link", name="開始").click()
            expect(self.page).to_have_url(f"{self.live_server_url}/questionnaire_list")
            self.main().get_by_role("group", name="您目前的實際年齡？").get_by_label(
                "65 歲以上", exact=True
            ).check()
            self.main().get_by_role("button", name="下一步").click()
            # 常常 on items 1-3, 從未 on the rest: 12, 輕度到中度影響.
            self.answer("沒戴")
            self.next()
            for number in range(1, QUESTION_COUNT + 1):
                self.answer("常常" if number <= 3 else "從未", number=number)
                if number < QUESTION_COUNT:
                    self.next()
            self.main().get_by_role("button", name="送出").click()
            expect(self.page).to_have_url(re.compile(r"/guest/result/hhie-s$"))

            self.page.goto(f"{self.live_server_url}/")
            tile = self.main().locator("#guest-home").get_by_role("link")
            expect(tile).to_have_count(1)
            today = timezone.localdate().strftime("%Y/%m/%d")
            for text in (
                "您有一份還沒保存的結果",
                f"{today}・聽力對生活的影響",
                "12 分",
                "輕度到中度影響",
                "還留 7 天，看結果並保存",
            ):
                with self.subTest(text=text):
                    expect(tile).to_contain_text(text)
            # Above the blue hero card (spec #741 acceptance 43, grill P14), and inside a phone's
            # width.
            hero = self.main().locator(".hero-card")
            self.assertLess(
                tile.bounding_box()["y"] + tile.bounding_box()["height"],
                hero.bounding_box()["y"],
            )
            self.assertLessEqual(self.page.evaluate("document.documentElement.scrollWidth"), 412)
            tile.click()
            expect(self.page).to_have_url(re.compile(r"/guest/result/hhie-s$"))
            expect(self.main().locator("#result-score")).to_contain_text("總分 12 分")


class GuestDeclineSaveTest(SavesFailureArtifacts, OnAPhone, StaticLiveServerTestCase):
    """#497 (#492 acceptance 34, the second route; 27): a guest finishes HHIE-S, then logs in to
    another account there already, not from the save card; asked first, 不要，清掉這次結果 leaves
    that account with no new record and the browser with no guest result."""

    fixtures = ("questions_fixture.json",)
    PASSWORD = "Fake-pass-2468"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def setUp(self):
        self.hhie_s = Questionnaire.objects.get(code="hhie-s")
        self.account = consented_user(username="decline_e2e", password=self.PASSWORD)
        self.context = self.browser.new_context(**self.playwright.devices["Pixel 7"])
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.page = self.context.new_page()
        self.addCleanup(self.context.close)

    def guest_results(self):
        return self.page.evaluate(
            "Object.keys(localStorage).filter(key => key.startsWith('hearwell:guest-result:'))"
        )

    def test_logging_in_asks_and_no_clears_it_saving_nothing(self):
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/questionnaire/{self.hhie_s.pk}")
            self.answer("沒戴")
            self.next()
            for number in range(1, QUESTION_COUNT + 1):
                self.answer("有時", number)
                if number < QUESTION_COUNT:
                    self.next()
            self.main().get_by_role("button", name="送出").click()
            expect(self.main().get_by_text("總分 20 分")).to_be_visible()

            # Not the save card's 登入保存: the header's 登入 (the tab bar's before #748).
            self.page.get_by_role("banner").get_by_role("link", name="登入").click()
            self.main().get_by_label("使用者名稱").fill("decline_e2e")
            self.main().get_by_label("密碼", exact=True).fill(self.PASSWORD)
            self.main().get_by_role("button", name="登入").click()

            # Home first, then the question.
            expect(self.page).to_have_url(f"{self.live_server_url}/guest/save")
            expect(
                self.main().get_by_role("heading", name="要把這次結果存到這個帳號嗎？")
            ).to_be_visible()
            expect(self.main()).to_contain_text(
                "這支手機裡有一份還沒保存的結果。如果是幫家人做的，請選「不要」。"
            )
            tile = self.main().locator(".journey-tile")
            expect(tile).to_contain_text("聽力對生活的影響")
            expect(tile).to_contain_text("20 分")
            expect(tile).to_contain_text("輕度到中度影響")
            # Asked, not saved.
            self.assertFalse(Submission.objects.filter(user=self.account).exists())
            self.assertEqual(self.guest_results(), ["hearwell:guest-result:hhie-s"])

            self.main().get_by_role("button", name="不要，清掉這次結果").click()
            expect(self.page).to_have_url(f"{self.live_server_url}/")
            self.assertEqual(self.guest_results(), [])
            self.assertFalse(Submission.objects.filter(user=self.account).exists())
            # Not asked again.
            nav = self.page.get_by_role("navigation", name="主要導覽")
            nav.get_by_role("link", name="紀錄").click()
            expect(self.page).to_have_url(re.compile(r"/my_hearing$"))
            self.assertFalse(Submission.objects.exists())


class GuestSavesFromTheCard(SavesFailureArtifacts, OnAPhone):
    """A guest finishes HHIE-S and presses the save card's 「使用 Google 帳戶繼續」 (#513, spec #505
    acceptance 35, 36) or 「使用 LINE 帳號繼續」 (#543, spec #506 acceptance 23, 24). The provider
    itself is played here: instead of going there, the browser comes straight back to our callback
    as if the user had said yes, and our server's calls to the provider
    (screening.oidc.post_to_provider) get the answers it would give. The rest, state, nonce and
    PKCE included, runs for real. Each provider's class says which one and how it answers."""

    fixtures = ("questions_fixture.json",)
    provider = ""  # "google" or "line"
    authorize = ""  # the provider's authorize URL our server sends the browser to
    button = ""  # the save card's button
    user_agent = None  # the Pixel 7's own, unless given

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def setUp(self):
        self.hhie_s = Questionnaire.objects.get(code="hhie-s")
        phone = self.playwright.devices["Pixel 7"]
        if self.user_agent:
            phone = phone | {"user_agent": self.user_agent}
        self.context = self.browser.new_context(**phone)
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.page = self.context.new_page()
        self.addCleanup(self.context.close)
        self.nonce = None
        self.sub = f"{self.provider}-e2e"
        self.username = f"e2e_{self.provider}"
        # Our button's own URL: page.route never sees where a redirect goes (Playwright's docs).
        self.page.route(
            f"{self.live_server_url}/login/{self.provider}/save-card", self.provider_says_yes
        )
        exchange = patch("screening.oidc.post_to_provider", side_effect=self.provider_answers)
        exchange.start()
        self.addCleanup(exchange.stop)

    def provider_says_yes(self, route):
        # Our server's answer, its session cookie kept, but back to us instead of on to the
        # provider.
        response = route.fetch(max_redirects=0)
        to_provider = urlparse(response.headers["location"])
        self.assertEqual(
            f"{to_provider.scheme}://{to_provider.netloc}{to_provider.path}", self.authorize
        )
        query = dict(parse_qsl(to_provider.query))
        self.nonce = query["nonce"]
        callback = (
            f"{self.live_server_url}/login/{self.provider}/callback?code=e2e&state={query['state']}"
        )
        route.fulfill(response=response, headers=response.headers | {"location": callback})

    def provider_answers(self, url, fields):
        raise NotImplementedError

    def guest_results(self):
        return self.page.evaluate(
            "Object.keys(localStorage).filter(key => key.startsWith('hearwell:guest-result:'))"
        )

    def guest_finishes_then_saves(self):
        # 有時 on every item: 20, 輕度到中度影響.
        self.page.goto(f"{self.live_server_url}/questionnaire/{self.hhie_s.pk}")
        self.answer("沒戴")
        self.next()
        for number in range(1, QUESTION_COUNT + 1):
            self.answer("有時", number)
            if number < QUESTION_COUNT:
                self.next()
        self.main().get_by_role("button", name="送出").click()
        expect(self.main().get_by_text("總分 20 分")).to_be_visible()
        card = self.main().locator(".result-next")
        card.get_by_role("link", name=self.button).click()

    def test_a_new_account_names_agrees_and_saves_without_being_asked(self):
        with self.saving_artifacts():
            self.guest_finishes_then_saves()
            expect(self.page).to_have_url(f"{self.live_server_url}/login/{self.provider}/name")
            self.main().get_by_label("使用者名稱").fill(self.username)
            self.main().get_by_role("button", name="下一步").click()
            self.main().get_by_role("button", name="我同意，保存結果", exact=True).click()
            expect(self.main().get_by_role("heading", name="結果已經保存")).to_be_visible()
            self.main().get_by_role("link", name="看我的下一步").click()
            expect(self.main().locator("a.journey-tile")).to_contain_text("20 分")
            record = Submission.objects.get(user__username=self.username)
            self.assertEqual(record.result.total, 20)
            self.assertEqual(self.guest_results(), [])

    def test_an_account_there_already_is_asked_and_no_clears_it(self):
        account = consented_user(username=f"{self.username}_had")
        account.sign_in_methods.create(
            provider=self.provider, subject=self.sub, used_to_register=True
        )
        with self.saving_artifacts():
            self.guest_finishes_then_saves()
            expect(self.page).to_have_url(f"{self.live_server_url}/guest/save")
            expect(
                self.main().get_by_role("heading", name="要把這次結果存到這個帳號嗎？")
            ).to_be_visible()
            expect(
                self.page.get_by_role("button", name=f"帳號選單：{self.username}_had")
            ).to_be_visible()
            self.assertFalse(Submission.objects.exists())
            self.assertEqual(self.guest_results(), ["hearwell:guest-result:hhie-s"])
            self.main().get_by_role("button", name="不要，清掉這次結果").click()
            expect(self.page).to_have_url(f"{self.live_server_url}/")
            self.assertEqual(self.guest_results(), [])
            self.assertFalse(Submission.objects.exists())


@google_on
class GuestSaveWithGoogleTest(GuestSavesFromTheCard, StaticLiveServerTestCase):
    """#513: from the save card with Google, whose one call is to its token endpoint."""

    provider = "google"
    authorize = GOOGLE_AUTHORIZE
    button = "使用 Google 帳戶繼續"

    def provider_answers(self, url, fields):
        now = int(timezone.now().timestamp())
        claims = {
            "iss": "https://accounts.google.com",
            "aud": GOOGLE_CLIENT_ID,
            "sub": self.sub,
            "email": "e2e_google@example.com",
            "email_verified": True,
            "iat": now,
            "exp": now + 3600,
            "nonce": self.nonce,
        }
        return {"access_token": "never-kept", "id_token": id_token(**claims)}


@line_on
class GuestSaveWithLineTest(GuestSavesFromTheCard, StaticLiveServerTestCase):
    """#543 (spec #506 acceptance 23, 24): from the save card with LINE, inside LINE's own browser
    (no Google there). LINE is called three times: its token, verify and revoke endpoints."""

    provider = "line"
    authorize = LINE_AUTHORIZE
    button = "使用 LINE 帳號繼續"
    user_agent = test_line_in_app_browser.LINE_ANDROID

    def provider_answers(self, url, fields):
        now = int(timezone.now().timestamp())
        claims = {
            "iss": "https://access.line.me",
            "aud": LINE_CHANNEL_ID,
            "sub": self.sub,
            "iat": now,
            "exp": now + 3600,
            "nonce": self.nonce,
        }
        answers = {
            "token": {"access_token": "never-kept", "id_token": "e2e-line-id-token"},
            "verify": claims,
            "revoke": {},
        }
        return answers[LINE_ENDPOINTS[url]]


class FeedbackBatchTest(SavesFailureArtifacts, OnAPhone, StaticLiveServerTestCase):
    """The feedback batch (the owner's picks in mockup-feedback.html, 2026-11-16): the bar a page
    shows after something was done (F1 A), 已登出 (F2) and 下載我的資料's line (F4 B). The save
    page's box (F3) is in GuestSaveTest's flows."""

    GREEN = "rgb(20, 87, 60)"  # --color-normal, the success green
    GREEN_BG = "rgb(227, 244, 236)"  # --color-normal-bg

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def setUp(self):
        self.user = consented_user(username="feedback_e2e")
        self.client.force_login(self.user)
        self.cookie = {
            "name": settings.SESSION_COOKIE_NAME,
            "value": self.client.cookies[settings.SESSION_COOKIE_NAME].value,
            "url": self.live_server_url,
        }

    def open(self, width):
        # Motion allowed, so a slide or fade on the bar (ADR 0006: none) would show.
        self.context = self.browser.new_context(
            viewport={"width": width, "height": 800},
            reduced_motion="no-preference",
            accept_downloads=True,
        )
        self.context.add_cookies([self.cookie])
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.page = self.context.new_page()
        self.addCleanup(self.context.close)

    def style(self, locator, prop):
        return locator.evaluate("(el, prop) => getComputedStyle(el)[prop]", prop)

    def test_logging_out_shows_a_green_bar_read_out_above_the_page(self):
        for width, double in ((390, False), (320, True)):
            with self.subTest(width=width, double_text=double), self.saving_artifacts():
                self.open(width)
                # #748: logout is at the foot of account settings.
                self.page.goto(f"{self.live_server_url}/account")
                self.page.get_by_role("button", name="登出").click()
                bar = self.main().get_by_role("status").filter(has_text="已登出。")
                expect(bar).to_be_visible()
                self.assertEqual(self.style(bar, "backgroundColor"), self.GREEN_BG)
                self.assertEqual(self.style(bar, "color"), self.GREEN)
                mark = bar.locator(".system-message-mark")
                self.assertEqual(self.style(mark, "backgroundColor"), self.GREEN)
                # The owner's call: the bar has the focus, so a screen reader says it; it does not
                # move or fade in.
                expect(bar).to_be_focused()
                self.assertEqual(self.style(bar, "animationName"), "none")
                self.assertEqual(self.style(bar, "transitionDuration"), "0s")
                # Above the page's own first words, and still there a while later (no fading).
                first = self.main().locator("h1").first
                self.assertLess(bar.bounding_box()["y"], first.bounding_box()["y"])
                self.page.wait_for_timeout(1500)
                expect(bar).to_be_visible()
                if double:
                    self.assert_fits_a_phone_at_double_text_size("home after logging out", width)
                # Signed in again for the next round: logging out ended this session.
                self.client.force_login(self.user)
                self.cookie["value"] = self.client.cookies[settings.SESSION_COOKIE_NAME].value

    # The failed and the note bars, drawn on a page as system_message.html draws them: no flow on
    # the site sends one this test can reach without a provider's sign-in.
    def test_a_failed_bar_is_red_and_a_note_blue_each_with_its_mark(self):
        self.open(390)
        self.page.goto(f"{self.live_server_url}/")
        expected = {
            "error": ("rgb(254, 236, 231)", "rgb(143, 42, 18)", "rgb(143, 42, 18)"),
            "info": ("rgb(238, 245, 252)", "rgb(29, 29, 31)", "rgb(0, 102, 204)"),
        }
        for kind, (fill, words, mark) in expected.items():
            with self.subTest(kind=kind):
                bar = self.page.evaluate_handle(
                    """(kind) => {
                        const bar = document.createElement("div");
                        bar.className = `system-message system-message-${kind}`;
                        bar.innerHTML = '<span class="system-message-mark"></span><p>字</p>';
                        document.querySelector("main").prepend(bar);
                        return bar;
                    }""",
                    kind,
                ).as_element()
                self.assertEqual(self.style(bar, "backgroundColor"), fill)
                self.assertEqual(self.style(bar, "color"), words)
                mark_box = bar.query_selector(".system-message-mark")
                colour = mark_box.evaluate("el => getComputedStyle(el).backgroundColor")
                self.assertEqual(colour, mark)

    def test_download_says_it_has_started_and_where_the_file_goes(self):
        for width, double in ((390, False), (320, True)):
            with self.subTest(width=width, double_text=double), self.saving_artifacts():
                self.open(width)
                self.page.goto(f"{self.live_server_url}/account")
                row = self.main().get_by_role("link", name=re.compile("下載我的資料"))
                with self.page.expect_download():
                    row.click()
                words = row.locator("[data-download-words]")
                expect(words).to_have_text("✓ 已開始下載，請到手機的「下載項目」找。")
                self.assertEqual(self.style(words, "color"), self.GREEN)
                expect(self.page.locator("[data-download-status]")).to_have_text(
                    "已開始下載，請到手機的「下載項目」找。"
                )
                if double:
                    self.assert_fits_a_phone_at_double_text_size("account after a download", width)


class AudiogramReadingTest(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """#617 (spec #611 K1, the #613 mockup's B): the large reading over the chart while marking.
    The finger is on the chart, so whatever the reading says the chart never moves."""

    TABLE = "用數值輸入（鍵盤或螢幕閱讀器）"
    # The chart's top on the page, not on the screen: picking in the table may scroll.
    PAGE_TOP = "el => el.getBoundingClientRect().top + window.scrollY"

    def setUp(self):
        self.sign_in(consented_user(username="audiogram_reading_e2e"))

    def open_step(self, step, width=390):
        self.open("/audiograms/new", size=(width, 844))
        if step > 1:
            type_audiogram_date(self.main(), "115", "9", "1")
        for _ in range(step - 1):
            self.main().get_by_role("button", name=AUDIOGRAM_FORWARD).click()

    def chart(self):
        return self.main().get_by_role("img", name=re.compile("聽力圖"))

    def reading(self):
        # The one over the chart, not the one in #618's demo.
        return self.main().locator(".audiogram-app > .audiogram-reading")

    def said(self):
        return self.main().locator(".audiogram-app [role=status]")

    def chart_top(self):
        return self.chart().evaluate(self.PAGE_TOP)

    def at(self, frequency, db):
        """Where frequency and db are on the screen (AudiogramChart's 320 x 380 units)."""
        box = self.chart().bounding_box()
        scale = box["width"] / 320
        return (
            box["x"] + (36 + log2(frequency / 250) / 5 * 268) * scale,
            box["y"] + (30 + (db + 10) / 130 * 312) * scale,
        )

    def pick(self, name, value, masked=False):
        self.main().get_by_label(name, exact=True).select_option(value)
        if masked:
            self.main().get_by_label(f"{name} 遮蔽", exact=True).check()

    # Acceptance 31, 32, 34 and 38: the hint, the point under the finger while dragging (not yet
    # said), the point once released (said once), and the chart not moving a pixel at 390px.
    def test_reading_follows_the_finger_and_the_chart_stays_put(self):
        self.open_step(2)
        with self.saving_artifacts():
            expect(self.reading()).to_have_text("點一下圖來標記")
            self.chart().scroll_into_view_if_needed()
            top = self.chart_top()
            reading_box = self.reading().bounding_box()
            self.assertLessEqual(
                reading_box["y"] + reading_box["height"], self.chart().bounding_box()["y"]
            )
            self.page.mouse.move(*self.at(1000, 45))
            self.page.mouse.down()
            expect(self.reading().locator("span")).to_have_text(["右耳氣導", "1000 Hz　45 dB"])
            self.assertEqual(self.chart_top(), top)
            self.page.mouse.move(*self.at(1000, 60))
            expect(self.reading().locator("span")).to_have_text(["右耳氣導", "1000 Hz　60 dB"])
            expect(self.said()).to_have_text("")
            self.assertEqual(self.chart_top(), top)
            self.page.mouse.move(*self.at(1000, 45))
            self.page.mouse.up()
            expect(self.said()).to_have_text("右耳氣導　1000 Hz　45 dB")
            expect(self.reading().locator("span")).to_have_text(["右耳氣導", "1000 Hz　45 dB"])
            self.assertEqual(self.chart_top(), top)
            # Acceptance 41: the clear button still names the point.
            expect(
                self.main().get_by_role("button", name="清除 右耳氣導 1000 Hz", exact=True)
            ).to_be_enabled()
            self.main().get_by_text(self.TABLE).click()
            for name, value, masked, rows in (
                ("右耳骨導 4000 Hz", "nr", True, ["右耳骨導", "4000 Hz　無反應　遮蔽"]),
                ("右耳氣導 8000 Hz", "120", True, ["右耳氣導", "8000 Hz　120 dB　遮蔽"]),
                ("右耳氣導 250 Hz", "-10", False, ["右耳氣導", "250 Hz　-10 dB"]),
            ):
                with self.subTest(reading=rows[1]):
                    self.pick(name, value, masked)
                    expect(self.reading().locator("span")).to_have_text(rows)
                    self.assertEqual(self.chart_top(), top)
            self.main().get_by_role("button", name=re.compile("^清除 ")).click()
            expect(self.reading()).to_have_text("點一下圖來標記")
            self.assertEqual(self.chart_top(), top)

    # Acceptance 39: the longest readings neither scroll sideways nor get cut at 320 and 390px,
    # at the usual and at 200% text; and from the hint to them the chart still stays put.
    def test_longest_reading_fits_a_phone_at_double_text_size(self):
        longest = (
            ("左耳骨導 4000 Hz", "nr", ["左耳骨導", "4000 Hz　無反應　遮蔽"]),
            ("左耳氣導 8000 Hz", "120", ["左耳氣導", "8000 Hz　120 dB　遮蔽"]),
        )
        for width in (320, 390):
            for double in (False, True):
                with self.subTest(width=width, double_text=double):
                    self.open_step(3, width)
                    if double:
                        self.double_text()
                    self.click_mid_screen(self.main().get_by_text(self.TABLE))
                    expect(self.reading()).to_have_text("點一下圖來標記")
                    top = self.chart_top()
                    for name, value, rows in longest:
                        self.pick(name, value, masked=True)
                        expect(self.reading().locator("span")).to_have_text(rows)
                        self.assertLessEqual(
                            self.page.evaluate("document.documentElement.scrollWidth"), width
                        )
                        box = self.reading().bounding_box()
                        self.assertGreaterEqual(box["x"], 0)
                        self.assertLessEqual(box["x"] + box["width"], width)
                        widths = self.reading().evaluate("el => [el.scrollWidth, el.clientWidth]")
                        self.assertLessEqual(widths[0], widths[1])
                        for row in self.reading().locator("span").all():
                            part = row.bounding_box()
                            self.assertGreaterEqual(part["x"], box["x"])
                            self.assertLessEqual(part["x"] + part["width"], box["x"] + box["width"])
                        # A number never parts from its unit.
                        lines = [text for text, _ in self.lines(self.reading())]
                        self.assertFalse(any(re.search(r"^(Hz|dB)", line) for line in lines))
                        self.assertEqual(self.chart_top(), top)

    # CI run 43984356597: a press held as long as a slow CI's still opens the table at 200% text,
    # far enough down for 回到頂端 to come up as the page scrolls to it.
    def test_table_opens_with_a_slow_press_at_double_text_size(self):
        self.open_step(3)
        with self.saving_artifacts():
            self.double_text()
            self.click_mid_screen(self.main().get_by_text(self.TABLE), delay=100)
            expect(self.main().get_by_label("左耳骨導 4000 Hz", exact=True)).to_be_visible()

    # Acceptance 40: the confirm step's read-only chart has no reading.
    def test_confirm_step_has_no_reading(self):
        self.open_step(4)
        with self.saving_artifacts():
            expect(self.chart()).to_be_visible()
            expect(self.reading()).to_have_count(0)


class AudiogramDemoTest(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """#618 (spec #611 K2, the #613 mockup's part five): 看示範 under 怎麼標記 in a real browser.
    How it is timed frame by frame is AudiogramDemo.test.jsx's; this is that it plays once on the
    page and stops, on a chart of its own, and fits a phone."""

    # The same steps, chart and reading over it as #617's.
    open_step = AudiogramReadingTest.open_step
    chart = AudiogramReadingTest.chart
    reading = AudiogramReadingTest.reading
    at = AudiogramReadingTest.at

    def setUp(self):
        self.sign_in(consented_user(username="audiogram_demo_e2e"))

    def demo(self):
        return self.main().locator(".audiogram-demo")

    def demo_button(self, name="看示範"):
        return self.main().get_by_role("button", name=name, exact=True)

    def finger(self):
        return self.demo().locator(".audiogram-demo-finger").get_attribute("transform")

    # Acceptance 43, 44 and 46: it plays on a tap and stops on its last frame, offers 再看一次 and
    # plays again; the user's point, count and reading over the chart stay as they were.
    def test_plays_once_on_its_own_chart(self):
        self.open_step(2)
        with self.saving_artifacts():
            self.chart().scroll_into_view_if_needed()
            self.page.mouse.click(*self.at(2000, 60))
            expect(self.reading().locator("span")).to_have_text(["右耳氣導", "2000 Hz　60 dB"])
            count = self.main().locator(".audiogram-count")
            expect(count).to_have_text("右耳已標：氣導 1 個、骨導 0 個")
            # Acceptance 45: nothing moves before the tap.
            start = self.finger()
            self.page.wait_for_timeout(2500)
            self.assertEqual(self.finger(), start)
            expect(self.demo().locator(".audiogram-demo-mark")).to_have_count(0)

            self.demo_button().click()
            expect(self.demo().locator(".audiogram-reading span")).to_have_text(
                ["右耳氣導", "1000 Hz　45 dB"]
            )
            expect(self.demo_button("再看一次")).to_be_visible()
            end = self.finger()
            self.assertNotEqual(end, start)
            # Not looping: still where it stopped a while later.
            self.page.wait_for_timeout(2500)
            self.assertEqual(self.finger(), end)
            expect(self.demo().locator(".audiogram-demo-mark")).to_have_count(1)

            expect(self.chart().locator("[data-point]")).to_have_count(1)
            expect(self.chart().locator('[data-point="right-air-2000"]')).to_have_count(1)
            expect(count).to_have_text("右耳已標：氣導 1 個、骨導 0 個")
            expect(self.reading().locator("span")).to_have_text(["右耳氣導", "2000 Hz　60 dB"])

            self.demo_button("再看一次").click()
            expect(self.demo().locator(".audiogram-reading")).to_have_text("點一下圖來標記")
            expect(self.demo().locator(".audiogram-reading span")).to_have_text(
                ["右耳氣導", "1000 Hz　45 dB"]
            )
            expect(self.demo().locator(".audiogram-demo-finger")).to_have_attribute(
                "transform", end
            )

    # Acceptance 42 and 48: folded under 怎麼標記 on the second ear, there once opened; the demo
    # is hidden from screen readers, the button is heard as 看示範.
    def test_folded_on_the_second_ear(self):
        self.open_step(3)
        with self.saving_artifacts():
            expect(self.demo_button()).to_be_hidden()
            self.main().get_by_text("怎麼標記", exact=True).click()
            expect(self.demo_button()).to_be_visible()
            expect(self.demo()).to_have_attribute("aria-hidden", "true")
            self.demo_button().click()
            expect(self.demo().locator(".audiogram-reading span")).to_have_text(
                ["左耳氣導", "1000 Hz　45 dB"]
            )

    # Acceptance 47.
    def test_reduced_motion_has_no_button(self):
        self.open_step(2)
        with self.saving_artifacts():
            self.page.emulate_media(reduced_motion="reduce")
            self.page.reload()
            type_audiogram_date(self.main(), "115", "9", "1")
            self.main().get_by_role("button", name=AUDIOGRAM_FORWARD).click()
            expect(self.main().get_by_text("選下面的符號")).to_be_visible()
            expect(self.demo_button()).to_have_count(0)
            expect(self.demo()).to_have_count(0)

    # Acceptance 49: at 390px, at the usual and at 200% text, nothing scrolls sideways and the
    # button is at least 44 x 44px.
    def test_fits_a_phone_at_double_text_size(self):
        for double in (False, True):
            with self.subTest(double_text=double):
                self.open_step(2)
                if double:
                    self.double_text()
                self.assertLessEqual(
                    self.page.evaluate("document.documentElement.scrollWidth"), 390
                )
                for part in (self.demo(), self.demo_button()):
                    box = part.bounding_box()
                    self.assertGreaterEqual(box["x"], 0)
                    self.assertLessEqual(box["x"] + box["width"], 390)
                box = self.demo_button().bounding_box()
                self.assertGreaterEqual(box["height"], 44)
                self.assertGreaterEqual(box["width"], 44)
                self.assertGreaterEqual(self.font_size(self.demo_button()), self.rem())


class AudiogramMissedMarksTest(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """#619 (spec #611 R1, the #613 mockup's 6A): on 確認存檔, which air frequencies one ear has
    and the other has not, in a tip box under the counts and over 存檔. Every combination of the
    rule is audiogram.test.js's; this is the page in a real browser: saving goes ahead, marks
    added on the way back change it, and it fits a phone."""

    open_step = AudiogramReadingTest.open_step
    TABLE = AudiogramReadingTest.TABLE
    SIX = (250, 500, 1000, 2000, 4000, 8000)
    LAST = "報告上本來就沒有的話，直接存檔就好。"

    def setUp(self):
        self.sign_in(consented_user(username="audiogram_missed_e2e"))

    def tip(self):
        return self.main().locator(".audiogram-missed")

    def mark(self, symbol, frequencies):
        """In the value table, which the confirm step and each ear step have."""
        for frequency in frequencies:
            self.main().get_by_label(f"{symbol} {frequency} Hz", exact=True).select_option("40")

    def confirm_with(self, right, left, width=390):
        self.open_step(4, width)
        self.main().get_by_text(self.TABLE).click()
        self.mark("右耳氣導", right)
        self.mark("左耳氣導", left)

    # Acceptance 50, 57, 58 and 59.
    def test_says_what_one_ear_is_missing_and_saves_as_usual(self):
        self.open("/audiograms/new")
        with self.saving_artifacts():
            type_audiogram_date(self.main(), "115", "1", "10")
            for _ in range(2):
                self.main().get_by_role("button", name=AUDIOGRAM_FORWARD).click()
            # Acceptance 59: the same kind of box as 遮蔽's tip on the ear step.
            mask_tip = self.main().locator(".tip-box").filter(has_text="遮蔽是檢查時")
            other_tip = self.style(mask_tip, "backgroundColor")
            self.main().get_by_role("button", name=AUDIOGRAM_FORWARD).click()
            self.main().get_by_text(self.TABLE).click()
            self.mark("右耳氣導", self.SIX)
            self.mark("左耳氣導", (250, 500, 1000))
            expect(self.tip().locator("p")).to_have_text(
                ["左耳沒有標 2000、4000、8000 Hz。", self.LAST]
            )
            self.assertEqual(self.style(self.tip(), "backgroundColor"), other_tip)
            expect(self.main().get_by_role("alert")).to_have_count(0)
            # Under the two ears' counts, over 存檔.
            left_count = self.main().get_by_text("左耳：氣導 3 個、骨導 0 個")
            save = self.main().get_by_role("button", name="存檔", exact=True)
            tip = self.tip().bounding_box()
            count_box = left_count.bounding_box()
            self.assertGreaterEqual(tip["y"], count_box["y"] + count_box["height"])
            self.assertLessEqual(tip["y"] + tip["height"], save.bounding_box()["y"])

            # Acceptance 58: back to the left ear for 2000, then on to confirm again.
            self.main().get_by_role("button", name="改左耳").click()
            self.main().get_by_text(self.TABLE).click()
            self.mark("左耳氣導", (2000,))
            self.main().get_by_role("button", name="左耳標完了，確認存檔", exact=True).click()
            expect(self.tip().locator("p")).to_have_text(["左耳沒有標 4000、8000 Hz。", self.LAST])

            # Acceptance 57: one press saves, nothing else asked.
            save.click()
            expect(self.page).to_have_url(re.compile(r"/audiograms/\d+$"))
            audiogram = self.user.audiograms.get()
            self.assertEqual(audiogram.points.count(), 10)

    # Acceptance 52, 53 and 54 on the page: a sentence each ear, nothing when they match or one
    # ear has nothing marked.
    def test_both_ears_matching_and_one_ear_empty(self):
        self.confirm_with(right=(250, 500, 1000, 2000, 4000, 6000), left=(250, 500, 1000, 8000))
        with self.saving_artifacts():
            expect(self.tip().locator("p")).to_have_text(
                ["右耳沒有標 8000 Hz。", "左耳沒有標 2000、4000、6000 Hz。", self.LAST]
            )
            self.mark("右耳氣導", (8000,))
            self.mark("左耳氣導", (2000, 4000, 6000))
            expect(self.tip()).to_have_count(0)
        self.confirm_with(right=self.SIX, left=())
        with self.saving_artifacts():
            expect(self.main().get_by_text("左耳：還沒有標任何點")).to_be_visible()
            expect(self.tip()).to_have_count(0)

    # Acceptance 60: at 320 and 390px, at the usual and at 200% text, nothing scrolls sideways.
    def test_fits_a_phone_at_double_text_size(self):
        for width in (320, 390):
            for double in (False, True):
                with self.subTest(width=width, double_text=double):
                    self.confirm_with(
                        right=(250, 500, 1000, 2000, 4000, 6000), left=(250, 8000), width=width
                    )
                    if double:
                        self.double_text()
                    expect(self.tip().locator("p")).to_have_count(3)
                    self.assertLessEqual(
                        self.page.evaluate("document.documentElement.scrollWidth"), width
                    )
                    box = self.tip().bounding_box()
                    self.assertGreaterEqual(box["x"], 0)
                    self.assertLessEqual(box["x"] + box["width"], width)
                    widths = self.tip().evaluate("el => [el.scrollWidth, el.clientWidth]")
                    self.assertLessEqual(widths[0], widths[1])


class EmailTypoHintTest(SavesFailureArtifacts, OnAPhone, StaticLiveServerTestCase):
    """Spec #611 J2 (ticket #614): an email that looks mistyped is asked about under the field on
    註冊 and 忘記密碼 (用 LINE 取名稱 is the same script and place: test_email_hint). Which
    emails are asked about is in email-hint.test.js."""

    TYPO = "wang@gmial.com"
    QUESTION = "您是不是要打 wang@gmail.com？"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def open(self, path, width=390, javascript=True):
        self.context = self.browser.new_context(
            viewport={"width": width, "height": 800}, java_script_enabled=javascript
        )
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.page = self.context.new_page()
        self.addCleanup(self.context.close)
        self.page.goto(f"{self.live_server_url}{path}")
        self.page.wait_for_load_state("load")

    def email(self):
        return self.main().get_by_label("電子郵件")

    def hint(self):
        return self.page.locator("#id_email_hint")

    def leave(self, value):
        self.email().fill(value)
        self.email().press("Tab")

    # Acceptance 1, 2, 9, 10.
    def test_asks_after_the_field_is_left_and_puts_it_right(self):
        for path in ("/register", "/forgot_password"):
            with self.subTest(path=path):
                self.open(path)
                # Sent empty: no room taken.
                expect(self.hint()).to_be_empty()
                self.assertEqual(self.hint().bounding_box()["height"], 0)
                requests = []
                self.page.on("request", lambda request, seen=requests: seen.append(request))
                self.email().fill(self.TYPO)
                # Not while typing.
                expect(self.hint()).to_be_empty()
                self.email().press("Tab")
                status = self.main().get_by_role("status").filter(has_text=self.QUESTION)
                expect(status).to_be_visible()
                expect(status.locator("b")).to_have_text("wang@gmail.com")
                fix = status.get_by_role("button", name="按這裡改")
                fix.click()
                expect(self.email()).to_have_value("wang@gmail.com")
                expect(self.email()).to_be_focused()
                expect(fix).to_have_count(0)
                # For screen readers only: the place takes no room again.
                expect(self.hint()).to_have_text("已改成 wang@gmail.com")
                self.assertEqual(self.hint().bounding_box()["height"], 0)
                # Compared in the browser: nothing sent but the bold face for the email's words.
                sent = [r.url for r in requests if r.resource_type != "font"]
                self.assertEqual(sent, [])

    # Acceptance 5: only asked; the server gets the email as typed.
    def test_ignored_the_typo_is_sent_as_typed(self):
        self.open("/register")
        with self.saving_artifacts():
            self.main().get_by_label("使用者名稱").fill("typo_e2e")
            self.leave(self.TYPO)
            expect(self.main().get_by_role("status").filter(has_text=self.QUESTION)).to_be_visible()
            self.page.get_by_label("密碼", exact=True).fill("Fake-pass-2468")
            self.page.get_by_label("密碼確認", exact=True).fill("Fake-pass-2468")
            self.main().get_by_role("button", name="註冊", exact=True).click()
            expect(self.page).to_have_url(re.compile(r"/consent"))
            self.assertEqual(User.objects.get(username="typo_e2e").email, self.TYPO)

    # Acceptance 11: a long email at 320 and 390px, at the usual and at 200% text.
    def test_fits_a_phone_at_double_text_size(self):
        long_typo = "chen.meihua.family1950@yaho.com.tw"
        for width in (320, 390):
            for double in (False, True):
                with self.subTest(width=width, double_text=double):
                    self.open("/register", width=width)
                    if double:
                        self.double_text()
                    self.leave(long_typo)
                    status = (
                        self.main()
                        .get_by_role("status")
                        .filter(has_text="chen.meihua.family1950@yahoo.com.tw")
                    )
                    expect(status).to_be_visible()
                    self.assertLessEqual(
                        self.page.evaluate("document.documentElement.scrollWidth"), width
                    )
                    box = status.bounding_box()
                    self.assertGreaterEqual(box["x"], 0)
                    self.assertLessEqual(box["x"] + box["width"], width)
                    fix = status.get_by_role("button", name="按這裡改").bounding_box()
                    self.assertGreaterEqual(fix["width"], 44)
                    self.assertGreaterEqual(fix["height"], 44)
                    self.assertLessEqual(fix["x"] + fix["width"], width)

    # Acceptance 12: without JavaScript, no question, no empty box or button; the form still
    # sends, and comes back with no question either.
    def test_without_javascript_nothing_shows_and_the_form_sends(self):
        self.open("/forgot_password", javascript=False)
        with self.saving_artifacts():
            self.leave(self.TYPO)
            expect(self.hint()).to_be_empty()
            self.assertEqual(self.hint().bounding_box()["height"], 0)
            expect(self.main().get_by_role("button", name="按這裡改")).to_have_count(0)
            self.main().get_by_role("button", name="寄重設密碼信").click()
            expect(self.main().get_by_text("這個信箱沒有註冊，請檢查有沒有打錯")).to_be_visible()
            expect(self.email()).to_have_value(self.TYPO)
            expect(self.hint()).to_be_empty()
            self.assertEqual(self.hint().bounding_box()["height"], 0)


@google_on
@line_on
class BirthAgeTest(SavesFailureArtifacts, OnAPhone, StaticLiveServerTestCase):
    """Spec #611 J4 (ticket #615; mockup-613-filling.html 二 A): with 出生年's green tick,
    今年滿 76 歲 on its own line right under the 民國 ... 年 row, on 註冊, 用 LINE 取名稱 and 用
    Google 取名稱. Which years get it is in register-checks.test.js; the pages as sent are in
    test_birth_age."""

    GREEN = "rgb(20, 87, 60)"  # --color-normal, the tick's green
    PASSWORD = "Fake-pass-2468"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def open(self, path, width=390):
        """path: /register, or line or google for that provider's name page, reached as a new
        LINE or Google account is (the provider played by FakeLine, FakeGoogle)."""
        self.context = self.browser.new_context(viewport={"width": width, "height": 800})
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.page = self.context.new_page()
        self.addCleanup(self.context.close)
        if path in ("line", "google"):
            client = Client()
            if path == "line":
                provider = FakeLine(client)
                provider.start()
                provider.come_back(sub="line-age-e2e")
            else:
                provider = FakeGoogle(client)
                provider.start()
                provider.come_back(sub="google-age-e2e", email="age_e2e@example.com")
            self.context.add_cookies(
                [
                    {
                        "name": settings.SESSION_COOKIE_NAME,
                        "value": client.cookies[settings.SESSION_COOKIE_NAME].value,
                        "url": self.live_server_url,
                    }
                ]
            )
            path = f"/login/{path}/name"
        self.page.goto(f"{self.live_server_url}{path}")
        self.page.wait_for_load_state("load")

    def year(self):
        return self.main().get_by_label("出生年（選填）", exact=True)

    def age(self):
        return self.page.locator("#id_roc_birth_year_age")

    @staticmethod
    def words(roc):
        """This year (民國) less the birth year, as User.age counts it."""
        return f"今年滿 {date.today().year - 1911 - roc} 歲"

    def row(self):
        """The 民國 ... 年 row's three pieces and the age line, measured in one go, from the
        page's top: typing scrolls the field into view."""
        return self.page.evaluate(
            """() => {
                const year = document.getElementById("id_roc_birth_year");
                const age = document.getElementById("id_roc_birth_year_age");
                const pieces = [...year.closest(".input-group").children, age];
                return pieces.map((el) => {
                    const r = el.getBoundingClientRect();
                    const [top, bottom] = [r.top + scrollY, r.bottom + scrollY];
                    return { left: r.left, right: r.right, top, bottom };
                });
            }"""
        )

    # Acceptance 13, 14, 15, 17, 19.
    def test_the_age_comes_with_the_tick_on_the_three_pages(self):
        for path in ("/register", "line", "google"):
            with self.subTest(page=path):
                self.open(path)
                # Sent empty: no room taken, nothing said.
                expect(self.age()).to_be_hidden()
                self.year().fill("39")
                expect(self.year()).to_have_class(re.compile(r"\bis-right\b"))
                expect(self.age()).to_have_text(self.words(39))
                expect(self.age()).to_have_css("color", self.GREEN)
                expect(self.age()).to_have_css("font-weight", "700")
                # Said once by the status area; the line itself is not read again.
                said = self.main().get_by_role("status").filter(has_text=self.words(39))
                expect(said).to_have_count(1)
                expect(said).to_have_text(f"格式正確，{self.words(39)}")
                expect(self.age()).to_have_attribute("aria-hidden", "true")
                # Right under the row.
                *pieces, line = self.row()
                self.assertGreaterEqual(line["top"], max(piece["bottom"] for piece in pieces))
                self.year().fill("40")
                expect(self.age()).to_have_text(self.words(40))
                for wrong in ("195", "0", ""):
                    self.year().fill(wrong)
                    expect(self.age()).to_be_hidden()
                    expect(self.year()).not_to_have_class(re.compile(r"\bis-right\b"))

    # Acceptance 21: at 390px and 200% text, no sideways scroll and the 民國 ... 年 row stays one
    # row, the age on the line under it.
    def test_fits_a_phone_at_double_text_size(self):
        for path in ("/register", "line", "google"):
            with self.subTest(page=path):
                self.open(path)
                self.double_text()
                before = self.row()[:3]
                self.year().fill("39")
                expect(self.age()).to_have_text(self.words(39))
                self.assertLessEqual(
                    self.page.evaluate("document.documentElement.scrollWidth"), 390
                )
                *pieces, line = self.row()
                # The row as it was before the age came: not moved, not squeezed.
                self.assertEqual(pieces, before)
                self.assertEqual({piece["top"] for piece in pieces}, {pieces[0]["top"]})
                for left, right in pairwise(pieces):
                    self.assertLessEqual(left["right"], right["left"] + 2)
                self.assertGreaterEqual(line["top"], pieces[0]["bottom"])
                self.assertGreaterEqual(line["left"], 0)
                self.assertLessEqual(line["right"], 390)
                expect(self.year()).to_have_value("39")

    # Acceptance 18, 20: a right year sent back with another mistake shows its age on arrival,
    # and the account made then has that age.
    def test_the_age_shown_is_the_accounts(self):
        self.open("/register")
        with self.saving_artifacts():
            self.main().get_by_label("使用者名稱").fill("age_e2e")
            self.main().get_by_label("電子郵件").fill("age_e2e@example.com")
            self.page.get_by_label("密碼", exact=True).fill(self.PASSWORD)
            self.page.get_by_label("密碼確認", exact=True).fill("Fake-pass-246")
            self.year().fill("39")
            self.main().get_by_role("button", name="註冊", exact=True).click()
            self.page.wait_for_load_state("load")
            expect(self.page.locator("#id_password2_error")).to_be_visible()
            expect(self.age()).to_have_text(self.words(39))
            shown = int(re.fullmatch(r"今年滿 (\d+) 歲", self.age().inner_text()).group(1))
            self.page.get_by_label("密碼", exact=True).fill(self.PASSWORD)
            self.page.get_by_label("密碼確認", exact=True).fill(self.PASSWORD)
            self.main().get_by_role("button", name="註冊", exact=True).click()
            expect(self.page).to_have_url(re.compile(r"/consent"))
            self.assertEqual(User.objects.get(username="age_e2e").age, shown)


class EnterNextFieldTest(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """Spec #611 N3 (ticket #616): in a form with several text fields, Enter (the phone
    keyboard's 下一個) moves to the next one without sending; the last one sends. Each form's
    fields and the Enter that picks a character are in enter-next.test.js; which pages load the
    script in test_enter_next."""

    PASSWORD = "Fake-pass-2468"

    def posts(self):
        """Every form sent from now on."""
        sent = []
        self.page.on("request", lambda r: sent.append(r.url) if r.method == "POST" else None)
        return sent

    # Acceptance 22-24, 26.
    def test_register_goes_field_by_field_and_the_last_sends(self):
        self.open("/register", signed_in=False)
        with self.saving_artifacts():
            fields = [
                self.main().get_by_label("使用者名稱"),
                self.main().get_by_label("電子郵件"),
                self.page.get_by_label("密碼", exact=True),
                self.page.get_by_label("密碼確認", exact=True),
                self.main().get_by_label("出生年"),
            ]
            for field in fields[:-1]:
                expect(field).to_have_attribute("enterkeyhint", "next")
            self.assertIsNone(fields[-1].get_attribute("enterkeyhint"))
            sent = self.posts()
            values = ["enter_e2e", "enter_e2e@example.com", self.PASSWORD, self.PASSWORD]
            for field, value, following in zip(fields[:-1], values, fields[1:], strict=True):
                field.fill(value)
                field.press("Enter")
                # 密碼 goes to 密碼確認, past the 顯示 button between them.
                expect(following).to_be_focused()
            self.assertEqual(sent, [])
            fields[-1].press("Enter")
            expect(self.page).to_have_url(re.compile(r"/consent"))
            self.assertEqual(sent, [f"{self.live_server_url}/register"])

    # Acceptance 30: without JavaScript nothing says 下一個 and Enter sends, as before.
    def test_without_javascript_enter_sends_as_before(self):
        self.open("/register", signed_in=False, java_script_enabled=False)
        with self.saving_artifacts():
            expect(self.page.locator("[enterkeyhint]")).to_have_count(0)
            sent = self.posts()
            username = self.main().get_by_label("使用者名稱")
            username.fill("enter_e2e")
            self.main().get_by_label("電子郵件").fill("enter_e2e@example.com")
            self.page.get_by_label("密碼", exact=True).fill(self.PASSWORD)
            self.page.get_by_label("密碼確認", exact=True).fill(self.PASSWORD)
            # Enter in the first field sends the whole form.
            username.press("Enter")
            expect(self.page).to_have_url(re.compile(r"/consent"))
            self.assertEqual(sent, [f"{self.live_server_url}/register"])

    # Acceptance 28: 年 → 月 → 日; 日 is the last and Enter there still does nothing.
    def test_audiogram_date_goes_year_month_day(self):
        self.sign_in(consented_user(username="enter_next_e2e"))
        self.open("/audiograms/new")
        with self.saving_artifacts():
            year, month, day = (
                self.main().get_by_label(name, exact=True) for name in ("民國年", "月", "日")
            )
            expect(year).to_have_attribute("enterkeyhint", "next")
            expect(month).to_have_attribute("enterkeyhint", "next")
            self.assertIsNone(day.get_attribute("enterkeyhint"))
            year.fill("115")
            year.press("Enter")
            expect(month).to_be_focused()
            month.fill("10")
            month.press("Enter")
            expect(day).to_be_focused()
            day.fill("1")
            day.press("Enter")
            expect(day).to_be_focused()
            expect(self.main().get_by_text("第 1 步／共 4 步：哪一種、哪一天")).to_be_visible()


class AnswerReassuranceTest(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """Spec #611 Q2 (the #613 mockup's A) put a reassurance under the count; its first sentence
    went in #755 (spec #741 P21), its second in the owner's 2026-11-27 walkthrough. The first
    question and 下一題 stay on a 390 phone's first screen (acceptance 67)."""

    fixtures = ("questions_fixture.json",)
    SECOND = "答到一半離開，答案會留在這支手機，7 天內回來可以接著答。"
    # SADL and IOI-HA start on question 1, whose answers already took 下一題 under a 390 x 844
    # first screen before the line was added (about 950px down); their question stays in it.
    NEXT_BELOW_ALREADY = ("sadl", "ioi-ha")

    def setUp(self):
        call_command("seed_questionnaires", verbosity=0)

    def answer_page(self, code):
        return f"/questionnaire/{Questionnaire.objects.get(code=code).pk}"

    def reassure(self):
        return self.main().locator("#answer-head .answer-reassure")

    def wait_for_questions(self):
        expect(self.page.locator("html.answer-loading")).to_have_count(0)
        expect(self.main().locator(".answer-app legend")).to_be_visible()

    def assert_first_screen_holds_the_question(self, where, with_next=True):
        app = self.main().locator(".answer-app")
        parts = [app.locator("legend")]
        if with_next:
            parts.append(app.get_by_role("button", name="下一題"))
        for part in parts:
            box = part.bounding_box()
            self.assertLessEqual(box["y"] + box["height"], self.PHONE[1], where)

    def test_signed_in_no_questionnaire_says_it(self):
        self.sign_in(consented_user(username="reassurance_e2e", birth_year=1950))
        with self.saving_artifacts():
            for code in ("hhie-s", "hhia-s", "thi", "ssq12-tw", "sadl", "ioi-ha"):
                with self.subTest(code=code):
                    self.open(self.answer_page(code))
                    self.wait_for_questions()
                    expect(self.reassure()).to_have_count(0)
                    expect(self.main().get_by_text(self.SECOND)).to_have_count(0)
                    self.assert_first_screen_holds_the_question(
                        code, with_next=code not in self.NEXT_BELOW_ALREADY
                    )

    def test_a_guest_says_none_but_the_guest_line(self):
        with self.saving_artifacts():
            self.open(self.answer_page("hhie-s"), signed_in=False)
            self.wait_for_questions()
            expect(self.reassure()).to_have_count(0)
            expect(self.main().locator(".answer-guest-line")).to_be_visible()
            self.assert_first_screen_holds_the_question("guest")

    def test_fits_a_phone_at_double_text_size(self):
        self.sign_in(consented_user(username="reassurance_200_e2e", birth_year=1950))
        with self.saving_artifacts():
            for signed_in in (True, False):
                for width in (320, 390):
                    where = f"{'signed in' if signed_in else 'guest'} at {width}px"
                    with self.subTest(where=where):
                        self.open(self.answer_page("hhie-s"), (width, 844), signed_in=signed_in)
                        self.wait_for_questions()
                        self.assert_fits_a_phone_at_double_text_size(where, width)


class AnswerPageLayoutT755Test(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """#755 (spec #741 acceptance 47, P10, P21; canvas ProAnswer): 離開 at the top left all the
    time, large white choices with a tick on the chosen one, 上一題 and 下一題 side by side, and
    這份問卷在問什麼？ under them."""

    fixtures = ("questions_fixture.json",)
    WHITE = "rgb(255, 255, 255)"

    def setUp(self):
        self.sign_in(consented_user(username="answer_layout_e2e", birth_year=1950))
        self.url = f"/questionnaire/{Questionnaire.objects.get(code='hhie-s').pk}"

    def app(self):
        return self.main().locator(".answer-app")

    def leave(self):
        return self.page.get_by_role("banner").get_by_role("link", name="離開")

    def to_question_1(self):
        expect(self.page.locator("html.answer-loading")).to_have_count(0)
        self.app().get_by_label("沒戴").check()
        self.app().get_by_role("button", name="下一題").click()
        expect(self.app().get_by_role("group")).to_contain_text("第 1 題，共 10 題")

    def test_leave_stays_at_the_top_left_and_goes_to_the_questionnaires(self):
        with self.saving_artifacts():
            self.open(self.url)
            self.to_question_1()
            box = self.leave().bounding_box()
            self.assertLess(box["x"], 40)
            self.assertLess(box["y"], 40)
            self.assertGreaterEqual(box["height"], 44)
            # Scrolled down, it is still there; the floating back button never shows.
            self.page.evaluate("scrollTo({ top: document.body.scrollHeight, behavior: 'instant' })")
            expect(self.leave()).to_be_visible()
            self.assertLess(self.leave().bounding_box()["y"], 40)
            expect(self.page.locator(".site-back")).to_have_count(0)
            self.leave().click()
            expect(self.page).to_have_url(f"{self.live_server_url}/questionnaire_list")

    def test_choices_are_large_white_buttons_and_the_chosen_has_a_tick(self):
        with self.saving_artifacts():
            self.open(self.url)
            self.to_question_1()
            labels = self.app().locator("div.choice-group label")
            self.assertEqual(labels.count(), 3)
            for label in labels.all():
                self.assertGreaterEqual(label.bounding_box()["height"], 60)
                self.assertEqual(self.style(label, "backgroundColor"), self.WHITE)
                self.assertEqual(self.style(label, "fontWeight"), "700")
                # No round radio button shows; the radio is still there to tab to.
                self.assertEqual(self.style(label.get_by_role("radio"), "opacity"), "0")
            labels.nth(1).click()
            expect(labels.nth(1).get_by_role("radio")).to_be_checked()
            tick = labels.nth(1).evaluate("el => getComputedStyle(el, '::after').backgroundImage")
            self.assertIn("svg", tick)
            self.assertEqual(self.style(labels.nth(0), "backgroundColor"), self.WHITE)
            # 上一題 and 下一題 side by side.
            back = self.app().get_by_role("button", name="上一題").bounding_box()
            forward = self.app().get_by_role("button", name="下一題").bounding_box()
            self.assertEqual(back["y"], forward["y"])
            self.assertLess(back["x"] + back["width"], forward["x"])
            # 這份問卷在問什麼？ under them.
            about = self.app().get_by_role("button", name="這份問卷在問什麼？").bounding_box()
            self.assertGreater(about["y"], forward["y"] + forward["height"])

    def test_without_javascript_the_intro_is_folded_under_the_form(self):
        with self.saving_artifacts():
            self.open(self.url, java_script_enabled=False)
            expect(self.leave()).to_be_visible()
            fold = self.main().locator("#answer-intro-fold")
            send = self.main().get_by_role("button", name="送出")
            self.assertGreater(fold.bounding_box()["y"], send.bounding_box()["y"])
            expect(self.main().get_by_text("本問卷的目的", exact=False)).to_be_hidden()
            fold.get_by_text("這份問卷在問什麼？").click()
            expect(self.main().get_by_text("本問卷的目的", exact=False)).to_be_visible()


class FeedbackTest(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """Spec #633 (#636, #640, the #634 mockup's A): 意見回饋's robots box out of reach, its pages
    and 關於聽伴 on a phone (sending from a footer, the way back: test_feedback; the footer's
    rows: FooterOneRowTest)."""

    def sent_title(self):
        return self.main().get_by_role("heading", name="已送出，謝謝您")

    def test_the_robots_box_is_never_met_by_eye_tab_or_screen_reader(self):
        # Cross review of spec #633 (acceptance 31).
        with self.saving_artifacts():
            self.open("/feedback", signed_in=False)
            expect(self.page.locator("#id_website")).to_be_hidden()
            self.main().get_by_label("想跟我們說的話").focus()
            self.page.keyboard.press("Tab")
            expect(self.main().get_by_label("Email（選填）")).to_be_focused()
            self.page.keyboard.press("Tab")
            expect(self.main().get_by_role("button", name="送出")).to_be_focused()
            tree = self.page.locator("main").aria_snapshot()
            self.assertNotIn("網站", tree)

    def test_the_about_page_fits_a_phone_at_double_text_size(self):
        with self.saving_artifacts():
            for width in (320, 390):
                with self.subTest(width=width):
                    self.open("/about", (width, 844), signed_in=False)
                    self.assert_fits_a_phone_at_double_text_size("about", width)

    def test_its_pages_fit_a_phone_at_double_text_size(self):
        with self.saving_artifacts():
            for width in (320, 390):
                with self.subTest(width=width):
                    self.open("/feedback?page=result&next=%2F", (width, 844), signed_in=False)
                    self.assert_fits_a_phone_at_double_text_size("feedback", width)
                    self.double_text(on=False)
                    self.main().get_by_label("想跟我們說的話").fill("字太小了")
                    self.main().get_by_role("button", name="送出").click()
                    expect(self.sent_title()).to_be_visible()
                    self.assert_fits_a_phone_at_double_text_size("feedback sent", width)


class ChangeLabelT646Test(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """#646 (spec #644 H2, the #645 mockup's A): the label on top of 跟上次比 in 我的紀錄's
    最近一次, neutral dark words on white, read out whole and never cut. The result box's went in
    the owner's 2026-11-28 walkthrough, leaving its sentence."""

    fixtures = ("questions_fixture.json",)
    TAIPEI = ResultPagesT461Test.TAIPEI
    record = ResultPagesT461Test.record
    lowest_contrast = staticmethod(StyleInBrowserTest.lowest_contrast)
    CUT_OFF = WhiteCardRuleTest.CUT_OFF
    WHITE = "rgb(255, 255, 255)"
    HEADING = "rgb(29, 29, 31)"  # --color-heading
    MUTED = "rgb(74, 84, 96)"  # --color-muted
    RECORDS = "/my_hearing?questionnaire=hhie-s"
    # 200% text before the page's scripts run, as PlayInViewTest's double does: the trend
    # chart's ResponsiveContainer redraws only some time after the text size changes, so set it
    # first, as for someone whose text is already large, and the chart is drawn at it once.
    DOUBLE_FROM_THE_START = f"""document.addEventListener("readystatechange", () => {{
        document.documentElement.style.setProperty(
            "font-size", "{OnAPhone.DOUBLE_TEXT_SIZE}", "important");
    }}, {{ once: true }});"""

    def setUp(self):
        call_command("seed_questionnaires", verbosity=0)
        self.sign_in(consented_user(username="change_label_t646"))
        self.record("hhie-s", [4, 4, 4, 4, 2] + [0] * 5, (2026, 3, 26), wearing_hearing_aid=False)
        # 14, today: 比上次少 4 分.
        self.latest = self.record("hhie-s", [4, 4, 4, 2] + [0] * 6, wearing_hearing_aid=False)

    def label_box(self):
        return self.main().locator(".result-since-last")

    def assert_neutral(self, label):
        # Acceptance 7: the heading colour on white, in every level's box; spec #741 (the owner
        # at acceptance): tags like this have no frame.
        self.assertEqual(self.style(label, "color"), self.HEADING)
        self.assertEqual(self.style(label, "backgroundColor"), self.WHITE)
        for side in ("Top", "Right", "Bottom", "Left"):
            self.assertEqual(self.style(label, f"border{side}Width"), "0px", side)
        self.assertEqual(self.style(label, "fontWeight"), "700")
        self.assertGreaterEqual(self.lowest_contrast(self.HEADING, self.WHITE), 4.5)
        expect(label.locator("svg, img")).to_have_count(0)

    def test_the_result_box_reads_the_sentence_alone(self):
        # Acceptance 1, 2 and 9: a screen reader hears the sentence; the label went in the
        # owner's 2026-11-28 walkthrough.
        with self.saving_artifacts():
            self.open(f"/submission/{self.latest.pk}")
            expect(self.label_box()).to_match_aria_snapshot("- paragraph: 上次 2026/03/26 是 18 分")
            expect(self.label_box().locator(".change-label")).to_have_count(0)

    def test_the_latest_record_reads_the_label_then_the_last_time(self):
        # Acceptance 5, 7 and 9 on 我的紀錄.
        with self.saving_artifacts():
            self.open(self.RECORDS)
            expect(self.page.locator(".recharts-wrapper")).to_be_visible()
            expect(self.main().locator("#since-last")).to_match_aria_snapshot(
                "- paragraph: 比上次少 4 分\n"
                "- paragraph: 上一次（2026/03/26）：18 分（分數越低越好）"
            )
            self.assert_neutral(self.main().locator("#since-last .change-label"))

    def test_fits_a_phone_at_double_text_size(self):
        # Acceptance 10: no sideways scrolling, the label inside its box (我的紀錄's, the result
        # box's gone since the owner's 2026-11-28 walkthrough), nothing cut.
        with self.saving_artifacts():
            for path in (f"/submission/{self.latest.pk}", self.RECORDS):
                for width in (320, 390):
                    with self.subTest(path=path, width=width):
                        self.open(path, (width, 844), script=self.DOUBLE_FROM_THE_START)
                        if path == self.RECORDS:
                            expect(self.page.locator(".recharts-wrapper")).to_be_visible()
                        self.assert_fits_a_phone_at_double_text_size(path, width)
                        self.assertEqual(self.page.evaluate(self.CUT_OFF), [], path)
                        label = self.label_box().locator(".change-label")
                        if path != self.RECORDS:
                            expect(label).to_have_count(0)
                            continue
                        box = self.label_box().bounding_box()
                        tag = label.bounding_box()
                        self.assertLessEqual(tag["x"] + tag["width"], box["x"] + box["width"] + 0.5)
                        width_now, room = label.evaluate("e => [e.scrollWidth, e.clientWidth]")
                        self.assertLessEqual(width_now, room, path)


class ResultFirstScreenT647Test(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """From #647 (spec #644 H3, acceptance 18): every result page fits a phone at 200% text. The
    solid button no longer has to stay above the tab bar (the owner's pick A, 2026-11-16, relaxed
    2026-11-21: 這個分數怎麼算 opens above it). Its sentence 這是您第 N 次做這份問卷。 went with
    the line above it (spec #741's 實作中本人補充, 2026-11-21: 這塊不要)."""

    fixtures = ("questions_fixture.json",)
    record = ResultPagesT461Test.record
    TAIPEI = ResultPagesT461Test.TAIPEI
    ITEMS: ClassVar = {
        "hhie-s": 10,
        "hhia-s": 10,
        "thi": 25,
        "ssq12-tw": 12,
        "ioi-ha": 7,
        "sadl": 15,
    }

    def setUp(self):
        call_command("seed_questionnaires", verbosity=0)
        self.sign_in(consented_user(username="attempt_number_t647"))
        self.latest = {}
        for code, items in self.ITEMS.items():
            score = ResultPagesT461Test.SCORES[code]
            aided = code in ("ioi-ha", "sadl")
            norm_group = NormGroup.UNGROUPED if code == "ioi-ha" else ""
            for day in ((2026, 3, 1), None):
                self.latest[code] = self.record(
                    code, [score] * items, day, wearing_hearing_aid=aided, norm_group=norm_group
                )

    def test_fits_a_phone_at_double_text_size(self):
        with self.saving_artifacts():
            for code, record in self.latest.items():
                for width in (320, 390):
                    with self.subTest(code=code, width=width):
                        self.open(f"/submission/{record.pk}", (width, 844))
                        self.assert_fits_a_phone_at_double_text_size(code, width)

    def test_the_score_block_then_how_it_is_counted_then_the_suggestion(self):
        # The owner relaxed pick A (2026-11-16) on 2026-11-21: the one solid button may be on a
        # 390 x 844 phone's second screen; 這個分數怎麼算 is open between the score block and
        # it. Just sent, with the green line on top. Its records: 18, then 14.
        self.sign_in(consented_user(username="t647_first"))
        latest = {}
        for code, earlier, now in (
            ("hhie-s", [4, 4, 4, 4, 2] + [0] * 5, [4, 4, 4, 2] + [0] * 6),
            ("hhia-s", [4, 4, 4, 4, 2] + [0] * 5, [4, 4, 4, 2] + [0] * 6),
            ("thi", [2] * 24 + [0], [2] * 21 + [0] * 4),
        ):
            self.record(code, earlier, (2026, 3, 26), wearing_hearing_aid=False)
            latest[code] = self.record(code, now, wearing_hearing_aid=False)
        with self.saving_artifacts():
            for code, record in latest.items():
                with self.subTest(code=code):
                    self.just_sent(record)
                    self.open(f"/submission/{record.pk}")
                    block = self.main().locator(".result-banner").bounding_box()
                    expect(self.main().locator(".band-scale .score-ruler")).to_be_visible()
                    how = self.main().locator(".score-explain")
                    counted = how.bounding_box()
                    # #749: the blue hero card, its button white.
                    card = self.main().locator(".hero-card").bounding_box()
                    self.assertLessEqual(block["y"] + block["height"], counted["y"], code)
                    self.assertLessEqual(counted["y"] + counted["height"], card["y"], code)


class EmptyStatesT648Test(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """#648 (spec #644 H4, acceptance 26-27, the #645 mockup's 3A): the four pages with nothing
    yet read their title first, past the icon, and fit a phone at 200% text with buttons a finger
    can press."""

    # Each page, its empty state's words in reading order and its solid button.
    PAGES = (
        (
            "/my_hearing",
            # No sentence and 去做問卷 since the owner's 2026-11-27 walkthrough.
            '- heading "還沒有紀錄" [level=2]\n- link "去做問卷"',
            "去做問卷",
        ),
        (
            "/audiograms",
            '- heading "還沒有聽力圖" [level=2]\n'
            "- paragraph: 拿著醫院的聽力檢查報告，按上面的「記錄聽力圖」把它描進來。",
            "記錄聽力圖",
        ),
        (
            "/report",
            '- heading "還沒有報告" [level=2]\n'
            "- paragraph: 做完第一份問卷或記錄聽力圖，報告就會有內容，可以印出來給醫師看。\n"
            '- link "去做問卷"',
            "去做問卷",
        ),
        (
            "/share",
            '- heading "還沒有可以分享的紀錄" [level=2]\n'
            "- paragraph: 做完第一份問卷或記錄聽力圖，就能傳給家人看。\n"
            '- link "去做問卷"',
            "去做問卷",
        ),
    )

    def setUp(self):
        self.sign_in(consented_user(username="empty_states_t648"))

    def test_the_title_is_read_first_and_the_icon_not_at_all(self):
        # Acceptance 26: the icon is in the page but not in what a screen reader reads.
        with self.saving_artifacts():
            for path, read, _ in self.PAGES:
                with self.subTest(path=path):
                    self.open(path)
                    empty = self.main().locator(".empty-state")
                    expect(empty.locator(".action-card-icon svg")).to_be_visible()
                    expect(empty).to_match_aria_snapshot(read)
                    solid = self.main().locator(".btn-primary")
                    expect(solid).to_have_count(1)

    def test_fits_a_phone_at_double_text_size(self):
        # Acceptance 27: no sideways scrolling, the solid button at least 44px high.
        with self.saving_artifacts():
            for path, _, button in self.PAGES:
                for width in (320, 390):
                    with self.subTest(path=path, width=width):
                        self.open(path, (width, 844))
                        self.assert_fits_a_phone_at_double_text_size(path, width)
                        solid = self.main().get_by_role("link", name=button, exact=True)
                        self.assertGreaterEqual(solid.bounding_box()["height"], 44, path)
                        self.double_text(on=False)
                        self.assertGreaterEqual(solid.bounding_box()["height"], 44, path)


class LastResultT649Test(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """#649 (spec #644 Q1, acceptance 38): the catalogue's cards, the recommended one too, say
    the last result after 上次 and still fit a phone at 200% text, 上次 and its words on one
    line together inside the card."""

    fixtures = ("questions_fixture.json",)
    record = ResultPagesT461Test.record
    TAIPEI = ResultPagesT461Test.TAIPEI
    # Each card's 上次 words; HHIE-S 200 days ago, so it is also the recommendation (retest due).
    LAST: ClassVar = {
        "hhie-s": "輕度到中度影響",
        "thi": "極重度障礙",
        "ssq12-tw": "未計算：包含不適用題目",
        "sadl": "整體滿意度：4.0",
        "ioi-ha": None,
    }
    # Where the words end, overflow too, and where their card or the recommended block ends.
    WORDS_END = """e => [
        e.getBoundingClientRect().left + e.scrollWidth,
        e.closest("a, article, section").getBoundingClientRect().right,
    ]"""

    def setUp(self):
        call_command("seed_questionnaires", verbosity=0)
        self.sign_in(consented_user(username="last_result_t649", birth_year=1956))
        old = datetime.now(self.TAIPEI) - timedelta(days=200)
        self.days = {"hhie-s": f"{old:%Y/%m/%d}"}
        hhie_s = self.record("hhie-s", [4, 4, 2, 2] + [0] * 6, wearing_hearing_aid=False)
        Submission.objects.filter(pk=hhie_s.pk).update(created_at=old)
        self.record("thi", [4] * 25)
        self.record("ssq12-tw", [8] * 11 + [None], wearing_hearing_aid=False)
        self.record("sadl", [4] * 15, wearing_hearing_aid=True)
        self.record("ioi-ha", [3] * 7, norm_group=NormGroup.UNGROUPED)
        today = f"{datetime.now(self.TAIPEI):%Y/%m/%d}"
        for code in ("thi", "ssq12-tw", "sadl", "ioi-ha"):
            self.days[code] = today

    def test_fits_a_phone_at_double_text_size(self):
        with self.saving_artifacts():
            for width in (320, 390):
                with self.subTest(width=width):
                    self.open("/questionnaire_list", (width, 844))
                    # #753: the first stacked card.
                    recommended = self.main().locator(".card-stack-card").first
                    expect(recommended).to_contain_text("推薦您做這一份")
                    # The blue card says no 上次 since the owner's 2026-11-27 walkthrough.
                    expect(recommended.locator(".inline-block")).to_have_count(0)
                    for code, said in self.LAST.items():
                        name = Questionnaire.objects.get(code=code).questionnaire_name
                        card = self.main().locator("a.questionnaire-card", has_text=f"（{name}）")
                        last = f"上次 {self.days[code]}" + (f"・{said}" if said else "")
                        expect(card.locator(".inline-block")).to_have_text(last)
                    self.assert_fits_a_phone_at_double_text_size("catalogue", width)
                    # Each 上次 and its words end inside their card; the recommended card's words
                    # alone in NarrowOverflowsT668Test (#668). A stacked card is measured in
                    # front, not drawn smaller behind it (#753).
                    tags = self.main().locator(".inline-block", has_text="上次")
                    for place in range(3):
                        if place:
                            self.main().get_by_role("button", name="下一張").click()
                            # Measured once the cards stop sliding: scrollWidth is the card's
                            # own width, its left edge a card still scaled down behind (#758).
                            self.main().locator(".card-stack").evaluate(
                                "e => Promise.all(e.getAnimations({ subtree: true })"
                                ".map(a => a.finished))"
                            )
                        for tag in tags.all():
                            if tag.evaluate("e => !!e.closest('[inert]')"):
                                continue
                            words_end, box_end = tag.evaluate(self.WORDS_END)
                            self.assertLessEqual(words_end, box_end, tag.text_content())


class FittingDayT650Test(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """#650 (spec #644 R2, acceptance 39, 40, 45 and 47; the #645 mockup's A): the trend chart's
    line on the day hearing aids were first worn, 開始戴 in a white box clear of every date,
    point and score, and the sentence under the chart, on a phone at 200% text."""

    fixtures = ("questions_fixture.json",)
    TAIPEI = ResultPagesT461Test.TAIPEI
    record = ResultPagesT461Test.record
    DOUBLE_FROM_THE_START = ChangeLabelT646Test.DOUBLE_FROM_THE_START
    WHITE = ChangeLabelT646Test.WHITE
    MUTED = ChangeLabelT646Test.MUTED
    HEADING = ChangeLabelT646Test.HEADING
    # Each questionnaire's top score on one day, so a point sits right under the box.
    ITEMS: ClassVar = {"hhie-s": 10, "thi": 25}

    def setUp(self):
        call_command("seed_questionnaires", verbosity=0)
        self.sign_in(consented_user(username="fitting_day_t650"))
        for code, items in self.ITEMS.items():
            self.record(code, [2] * items, (2026, 3, 1), wearing_hearing_aid=False)
            self.record(code, [4] * items, (2026, 9, 1), wearing_hearing_aid=True)
            self.record(code, [0] * items, (2026, 10, 14), wearing_hearing_aid=True)
        AidAndSubsidy.objects.create(user=self.user, fitted_on=date(2026, 5, 1))

    @staticmethod
    def overlap(a, b):
        return not (
            a["x"] + a["width"] <= b["x"]
            or b["x"] + b["width"] <= a["x"]
            or a["y"] + a["height"] <= b["y"]
            or b["y"] + b["height"] <= a["y"]
        )

    def test_the_line_and_its_box_stay_clear_on_a_phone(self):
        with self.saving_artifacts():
            for code in self.ITEMS:
                for width in (320, 390):
                    for double in (False, True):
                        where = f"{code} at {width}px{' and 200%' if double else ''}"
                        with self.subTest(where=where):
                            script = self.DOUBLE_FROM_THE_START if double else ""
                            self.open(
                                f"/my_hearing?questionnaire={code}", (width, 844), script=script
                            )
                            self.assert_clear(where, width)

    def assert_clear(self, where, width):
        expect(self.page.locator(".recharts-wrapper")).to_be_visible()
        marker = self.main().locator(".trend-fitting")
        expect(marker).to_have_text("開始戴")
        line, box, words = (
            marker.locator(f".trend-fitting-{part}") for part in ("line", "box", "text")
        )
        # Acceptance 45: neutral dark grey, the words in the heading colour on white.
        self.assertEqual(self.style(line, "stroke"), self.MUTED, where)
        self.assertEqual(self.style(box, "stroke"), self.MUTED, where)
        self.assertEqual(self.style(box, "fill"), self.WHITE, where)
        self.assertEqual(self.style(words, "fill"), self.HEADING, where)
        # Dashed, the box's corners rounded: site.css (.trend-fitting-*), with the colours.
        self.assertEqual(self.style(line, "strokeDasharray"), "6px, 4px", where)
        self.assertEqual(self.style(box, "rx"), "4px", where)
        # Acceptance 47: the words inside their box, the box inside the chart, clear of the
        # dates, the points and the scores.
        frame, inner = box.bounding_box(), words.bounding_box()
        self.assertGreaterEqual(inner["x"], frame["x"], where)
        self.assertLessEqual(inner["x"] + inner["width"], frame["x"] + frame["width"], where)
        self.assertGreaterEqual(inner["y"], frame["y"], where)
        self.assertLessEqual(inner["y"] + inner["height"], frame["y"] + frame["height"], where)
        chart = self.page.locator(".recharts-wrapper").bounding_box()
        self.assertGreaterEqual(frame["x"], chart["x"], where)
        self.assertLessEqual(frame["x"] + frame["width"], chart["x"] + chart["width"], where)
        others = self.page.locator(
            ".recharts-xAxis-tick-labels text, .recharts-line-dots .trend-dot, .trend-score"
        ).all()
        self.assertGreater(len(others), 0, where)
        for other in others:
            self.assertFalse(self.overlap(frame, other.bounding_box()), where)
        # Acceptance 41: the sentence under the chart, never scrolled sideways.
        sentence = self.main().locator(".trend-fitted")
        expect(sentence).to_have_text("2026/05/01 開始戴助聽器。")
        scroll_width, client_width = sentence.evaluate("e => [e.scrollWidth, e.clientWidth]")
        self.assertLessEqual(scroll_width, client_width, where)
        # The whole page inside the phone: #668 fixed the questionnaire tabs that ran past it.
        scroll_width = self.page.evaluate("document.documentElement.scrollWidth")
        self.assertLessEqual(scroll_width, width, where)


class NarrowOverflowsT668Test(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """#668: three overflows on a 320px phone at 200% text, found in #644 and older than it: the
    questionnaire tabs on 我的紀錄, the trend chart's first score, and 上次's date in the
    recommended block."""

    fixtures = ("questions_fixture.json",)
    TAIPEI = ResultPagesT461Test.TAIPEI
    record = ResultPagesT461Test.record
    DOUBLE_FROM_THE_START = ChangeLabelT646Test.DOUBLE_FROM_THE_START

    def setUp(self):
        call_command("seed_questionnaires", verbosity=0)
        self.sign_in(consented_user(username="narrow_overflows_t668", birth_year=1956))

    def test_the_records_tabs_fit_the_phone(self):
        # Acceptance 1: two questionnaires, so two tabs; no sideways scrolling, every tab's words
        # inside it.
        self.record("hhie-s", [2] * 10, (2026, 3, 1), wearing_hearing_aid=False)
        self.record("thi", [2] * 25, (2026, 3, 1), wearing_hearing_aid=False)
        with self.saving_artifacts():
            for width in (320, 390):
                with self.subTest(width=width):
                    self.open("/my_hearing", (width, 844), script=self.DOUBLE_FROM_THE_START)
                    expect(self.page.locator(".recharts-wrapper")).to_be_visible()
                    scroll_width = self.page.evaluate("document.documentElement.scrollWidth")
                    self.assertLessEqual(scroll_width, width)
                    tabs = self.main().locator(".history-tabs a")
                    expect(tabs).to_have_count(2)
                    for tab in tabs.all():
                        edge = tab.bounding_box()
                        self.assertLessEqual(edge["x"] + edge["width"], width, tab.text_content())
                        content, room = tab.evaluate("e => [e.scrollWidth, e.clientWidth]")
                        self.assertLessEqual(content, room, tab.text_content())
        # At the usual size on a 390px phone both pill chips fit inside the viewport cleanly.
        with self.subTest(size="usual"):
            self.open("/my_hearing")
            self.assertLessEqual(self.page.evaluate("document.documentElement.scrollWidth"), 390)
            for tab in self.main().locator(".history-tabs a").all():
                tbox = tab.bounding_box()
                self.assertLessEqual(tbox["x"] + tbox["width"], 390)

    def test_every_score_on_the_trend_chart_stays_inside_it(self):
        # Acceptance 2: THI's first score (50) was cut by the chart's left edge; HHIE-S too.
        for code, items in {"hhie-s": 10, "thi": 25}.items():
            self.record(code, [2] * items, (2026, 3, 1), wearing_hearing_aid=False)
            self.record(code, [4] * items, (2026, 9, 1), wearing_hearing_aid=True)
            self.record(code, [0] * items, (2026, 10, 14), wearing_hearing_aid=True)
        with self.saving_artifacts():
            for code in ("hhie-s", "thi"):
                for width in (320, 390):
                    with self.subTest(code=code, width=width):
                        self.open(
                            f"/my_hearing?questionnaire={code}",
                            (width, 844),
                            script=self.DOUBLE_FROM_THE_START,
                        )
                        expect(self.page.locator(".recharts-wrapper")).to_be_visible()
                        chart = self.page.locator(".recharts-wrapper").bounding_box()
                        scores = self.page.locator(".trend-score").all()
                        self.assertEqual(len(scores), 3)
                        for score in scores:
                            edge = score.bounding_box()
                            said = f"{code} {score.text_content()} at {width}px: {edge} in {chart}"
                            self.assertGreaterEqual(edge["x"], chart["x"], said)
                            self.assertLessEqual(
                                edge["x"] + edge["width"], chart["x"] + chart["width"], said
                            )
                # Acceptance 4: at the usual size the first point is 16px in from the chart's
                # edge, as before.
                for width in (320, 390):
                    with self.subTest(code=code, width=width, size="usual"):
                        self.open(f"/my_hearing?questionnaire={code}", (width, 844))
                        expect(self.page.locator(".recharts-wrapper")).to_be_visible()
                        first = self.page.locator(".trend-dot").first
                        self.assertEqual(float(first.get_attribute("data-cx")), 16)

    def test_the_recommended_card_keeps_its_sides(self):
        # Acceptance 3: HHIE-S 200 days ago, so it is recommended (retest due). Since the owner's
        # 2026-11-27 walkthrough the blue card has no facts line, so no 上次 and date in it.
        old = datetime.now(self.TAIPEI) - timedelta(days=200)
        hhie_s = self.record("hhie-s", [4, 4, 2, 2] + [0] * 6, wearing_hearing_aid=False)
        Submission.objects.filter(pk=hhie_s.pk).update(created_at=old)
        with self.saving_artifacts():
            for width in (320, 390):
                with self.subTest(width=width):
                    self.open("/questionnaire_list", (width, 844))
                    self.assert_fits_a_phone_at_double_text_size("catalogue", width)
                    # #749, #753: on the front stacked card, blue.
                    front = self.main().locator('.card-stack-card[data-offset="0"]')
                    expect(front.locator(".recommended-facts")).to_have_count(0)
                    expect(front).not_to_contain_text(f"上次 {old:%Y/%m/%d}")
                    # Acceptance 4: the block keeps its 1.125rem sides where the date fits: at
                    # 390px even at 200% (40.5px), and at the usual size (20.25px).
                    block = front
                    for side in ("paddingLeft", "paddingRight"):
                        self.assertGreaterEqual(
                            float(self.style(block, side).removesuffix("px")),
                            12,
                            f"{width}px at 200%",
                        )
                    self.double_text(on=False)
                    self.assertEqual(
                        self.style(block, "paddingLeft"), self.style(block, "paddingRight")
                    )
                    self.assertGreaterEqual(
                        float(self.style(block, "paddingLeft").removesuffix("px")), 12, f"{width}px"
                    )


class AppleHearingTestImportTest(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """Spec #702 (ticket #707): 從 iPhone 匯入 in a real browser, on a made-up PDF drawn like
    「健康」's (screening/tests/apple_pdf.py): from the audiogram list to the preview, saved,
    and its page; the steps and the preview fit a phone at 200% text."""

    def setUp(self):
        self.sign_in(consented_user(username="apple_import_e2e"))

    def test_imports_a_pdf_and_opens_its_audiogram(self):
        self.open("/audiograms", size=(320, 640))
        with self.saving_artifacts():
            self.main().get_by_role("link", name="從 iPhone 匯入", exact=True).click()
            expect(self.main().get_by_role("heading", level=1)).to_have_text("從 iPhone 匯入")
            self.assert_fits_a_phone_at_double_text_size("import steps")
            self.double_text(on=False)
            self.main().get_by_label("聽力測試的 PDF").set_input_files(
                {"name": "聽力測試.pdf", "mimeType": "application/pdf", "buffer": apple_pdf()}
            )
            self.main().get_by_role("button", name="讀取這份 PDF", exact=True).click()
            expect(self.main().get_by_text("要存進「apple_import_e2e」的紀錄")).to_be_visible()
            expect(self.main().get_by_text("測試日期：2026/11/10")).to_be_visible()
            # The chart is drawn, with all sixteen marks.
            expect(self.main().locator("[data-point]")).to_have_count(16)
            self.assert_fits_a_phone_at_double_text_size("import preview")
            self.double_text(on=False)
            self.main().get_by_role("button", name="存下來", exact=True).click()
            expect(self.page).to_have_url(re.compile(r"/audiograms/\d+$"))
            heading = self.main().get_by_role("heading", level=1)
            expect(heading).to_have_text("2026/11/10 測試的聽力圖 自我測試")
            expect(self.main().get_by_role("link", name="修改這張")).to_have_count(0)
            audiogram = self.user.audiograms.get()
            self.assertEqual((audiogram.source, audiogram.entry), ("self_test", "apple_pdf"))


class ClinicCardArrivalTest(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """Spec #677 acceptance 7-9 (ADR 0066): a clinic card's address, opened in a browser, lands on
    its card's page with a clean address, and that card's column of the 訪客月計數 goes up by one,
    once: reloading the page counts nothing more."""

    # Each card, its landing, its column, and what that page shows (acceptance 1).
    CARDS = (
        ("/c/e", "/questionnaire_list", "clinic_elder", "您目前的實際年齡？"),
        ("/c/f", "/family", "clinic_family", "家人專區"),
    )

    def counted(self, column):
        month = GuestMonth.objects.filter(month=timezone.localdate().replace(day=1)).first()
        return getattr(month, column) if month else 0

    def wait_until_counted(self, column, expected):
        # The page sends the count after it opens; give it up to 5 seconds to arrive.
        for _ in range(50):
            if self.counted(column) == expected:
                return
            self.page.wait_for_timeout(100)
        self.assertEqual(self.counted(column), expected, column)

    def test_each_card_lands_clean_and_counts_once(self):
        with self.saving_artifacts():
            for card, landing, column, shown in self.CARDS:
                with self.subTest(card=card):
                    self.open(card, signed_in=False)
                    expect(self.page).to_have_url(f"{self.live_server_url}{landing}")
                    expect(self.main()).to_contain_text(shown)
                    self.wait_until_counted(column, 1)
                    self.page.reload()
                    self.page.wait_for_load_state("load")
                    # Long enough for a second count to have arrived, had the page sent one.
                    self.page.wait_for_timeout(1000)
                    self.assertEqual(self.counted(column), 1, f"{card} after a reload")
            self.assertEqual(
                list(GuestMonth.objects.values_list("completed", "saved_password")), [(0, 0)]
            )


@override_settings(SITE_URL="https://tingpal.tw")
class ClinicCardPrintTest(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """Spec #677 acceptance 20-22 (the #678 mockup's C and P): printed, the page is one A4 sheet
    of 10 cards of 90 x 55 mm, the QR codes at least 2.5 cm, nothing else on the paper; on a
    phone at 200% text it fits without scrolling sideways."""

    MM = 96 / 25.4  # CSS pixels in a millimetre

    def test_printed_it_is_one_a4_sheet_of_ten_real_size_cards(self):
        with self.saving_artifacts():
            self.open("/clinic-cards", self.DESKTOP, signed_in=False)
            self.page.emulate_media(media="print")
            # The heading, the two choices and the printing tips stay on screen.
            expect(self.page.get_by_role("heading", name="列印診間小卡")).to_be_hidden()
            expect(self.page.get_by_role("navigation", name="卡種")).to_be_hidden()
            expect(self.page.get_by_text("列印要點")).to_be_hidden()
            sheet = self.page.locator(".clinic-cards-sheet").bounding_box()
            self.assertAlmostEqual(sheet["width"] / self.MM, 210, delta=0.3)
            self.assertAlmostEqual(sheet["height"] / self.MM, 297, delta=0.3)
            cards = self.page.locator(".clinic-card")
            expect(cards).to_have_count(10)
            for number, card in enumerate(cards.all(), start=1):
                box = card.bounding_box()
                with self.subTest(card=number):
                    self.assertAlmostEqual(box["width"] / self.MM, 90, delta=0.3)
                    self.assertAlmostEqual(box["height"] / self.MM, 55, delta=0.3)
                    # Inside the sheet, which is the paper.
                    self.assertGreaterEqual(box["x"], sheet["x"])
                    self.assertGreaterEqual(box["y"], sheet["y"])
                    self.assertLessEqual(box["x"] + box["width"], sheet["x"] + sheet["width"])
                    self.assertLessEqual(box["y"] + box["height"], sheet["y"] + sheet["height"])
            # Two columns by five rows, each card ringed by a pale grey line to cut along.
            boxes = [card.bounding_box() for card in cards.all()]
            self.assertEqual(len({round(box["x"]) for box in boxes}), 2)
            self.assertEqual(len({round(box["y"]) for box in boxes}), 5)
            first = cards.first
            for side in ("Top", "Right", "Bottom", "Left"):
                with self.subTest(line=side):
                    self.assertEqual(self.style(first, f"border{side}Style"), "solid")
                    self.assertGreater(float(self.style(first, f"border{side}Width")[:-2]), 0)
                    self.assertEqual(self.style(first, f"border{side}Color"), "rgb(187, 187, 187)")
            codes = self.page.locator(".clinic-card-qr svg")
            expect(codes).to_have_count(10)
            for qr in codes.all():
                box = qr.bounding_box()
                self.assertGreaterEqual(box["width"] / self.MM, 25)
                self.assertGreaterEqual(box["height"] / self.MM, 25)
            # Acceptance 23: white, no colour behind the words, each at least 4.5:1 on it.
            self.assertEqual(self.style(first, "backgroundColor"), "rgba(0, 0, 0, 0)")
            self.assertEqual(self.style(first, "backgroundImage"), "none")
            sheet = self.page.locator(".clinic-cards-sheet")
            sheet_colour = self.style(sheet, "backgroundColor")
            self.assertEqual(sheet_colour, "rgb(255, 255, 255)")
            # The sheet itself: white, with no image over it (cross review, third round).
            self.assertEqual(self.style(sheet, "backgroundImage"), "none")
            parts = ("brand", "brand-tint", "title", "free", "sees", "camera", "address")
            # Every box from the words out to the sheet: no colour and no image behind them, so
            # the sheet's white is what the words stand on (cross review, second round).
            behind = """el => {
                const found = [];
                for (let box = el; !box.classList.contains("clinic-cards-sheet");
                     box = box.parentElement) {
                    const style = getComputedStyle(box);
                    found.push([style.backgroundColor, style.backgroundImage]);
                }
                return found;
            }"""
            clear = ("rgba(0, 0, 0, 0)", "rgb(255, 255, 255)")
            for part in parts:
                with self.subTest(part=part):
                    for colour, image in first.locator(f".clinic-card-{part}").evaluate(behind):
                        self.assertIn(colour, clear)
                        self.assertEqual(image, "none")
                    colour = self.style(first.locator(f".clinic-card-{part}"), "color")
                    ratio = StyleInBrowserTest.lowest_contrast(colour, sheet_colour)
                    self.assertGreaterEqual(ratio, 4.5)
            # The QR code's dark squares, black on the white page.
            squares = self.style(first.locator(".clinic-card-qr .qrline"), "stroke")
            self.assertGreaterEqual(StyleInBrowserTest.lowest_contrast(squares, sheet_colour), 4.5)
            # The browser's own print: exactly one A4 page.
            pdf = self.page.pdf(prefer_css_page_size=True)
            self.assertEqual(len(re.findall(rb"/Type\s*/Page\b", pdf)), 1)
            # A4 is 595 x 842 points.
            width, height = map(
                float, re.search(rb"/MediaBox \[0 0 ([\d.]+) ([\d.]+)\]", pdf).groups()
            )
            self.assertAlmostEqual(width, 595.3, delta=1)
            self.assertAlmostEqual(height, 841.9, delta=1.5)

    def test_printed_the_owners_words_keep_their_lines_inside_the_card(self):
        # Acceptance 25 (#682): each line the owner wrote stays one line, nothing cut or outside.
        # Written without spaces: self.lines (LINES) reads a line's words without them.
        lines = {
            "elder": {
                "title": ["花3分鐘，看看", "聽力對生活的影響"],
                "sees": ["回答10題，", "馬上看到結果和建議"],
                "free": ["不用註冊・免費"],
                "camera": ["用手機相機掃"],
            },
            "family": {
                "title": ["陪家人一起", "面對聽力問題"],
                "sees": ["怎麼跟他說話、陪他看診、", "助聽器怎麼照顧"],
                "free": ["不用註冊・免費"],
                "camera": ["用手機相機掃"],
            },
        }
        with self.saving_artifacts():
            for card, parts in lines.items():
                self.open(f"/clinic-cards?card={card}", self.DESKTOP, signed_in=False)
                self.page.emulate_media(media="print")
                first = self.page.locator(".clinic-card").first
                edge = first.bounding_box()
                for part, expected in parts.items():
                    with self.subTest(card=card, part=part):
                        words = first.locator(f".clinic-card-{part}")
                        self.assertEqual([text for text, _ in self.lines(words)], expected)
                for part in ("brand", "title", "free", "sees", "qr", "camera", "address"):
                    with self.subTest(card=card, inside=part):
                        box = first.locator(f".clinic-card-{part}").bounding_box()
                        self.assertGreaterEqual(box["x"], edge["x"])
                        self.assertGreaterEqual(box["y"], edge["y"])
                        self.assertLessEqual(box["x"] + box["width"], edge["x"] + edge["width"])
                        self.assertLessEqual(box["y"] + box["height"], edge["y"] + edge["height"])

    def test_a_window_a_little_wider_than_a_phone_does_not_scroll_sideways(self):
        # Cross review of spec #677 (acceptance 21-22): the A4 sheet and its 16px sides need
        # about 826px; between that and 800px the sheet showed whole and scrolled sideways.
        with self.saving_artifacts():
            for width in (801, 810, 825, 840):
                with self.subTest(width=width):
                    self.open("/clinic-cards", (width, 900), signed_in=False)
                    scroll_width = self.page.evaluate("document.documentElement.scrollWidth")
                    self.assertLessEqual(scroll_width, width)

    # #759 (the owner's mockup, A): the card being shown is the soft blue with a blue ring
    # inside, as a chosen option, but no tick; the other half stays as it was.
    def test_the_chosen_card_kind_is_soft_blue_with_a_ring_and_no_tick(self):
        with self.saving_artifacts():
            self.open("/clinic-cards", self.DESKTOP, signed_in=False)
            chosen = self.page.locator('.clinic-cards-choice[aria-current="page"]')
            other = self.page.locator(".clinic-cards-choice:not([aria-current])")
            self.assertEqual(
                {
                    prop: self.style(chosen, prop)
                    for prop in ("backgroundColor", "color", "boxShadow")
                },
                {
                    "backgroundColor": "rgb(230, 240, 251)",
                    "color": "rgb(29, 29, 31)",
                    "boxShadow": "rgb(0, 102, 204) 0px 0px 0px 2px inset",
                },
            )
            for pseudo in ("::before", "::after"):
                self.assertEqual(pseudo_style(chosen, pseudo, "content"), "none")
            self.assertEqual(
                {prop: self.style(other, prop) for prop in ("backgroundColor", "color")},
                {"backgroundColor": "rgba(0, 0, 0, 0)", "color": "rgb(0, 102, 204)"},
            )

    def test_it_fits_a_phone_at_double_text_size(self):
        with self.saving_artifacts():
            for width in (320, 390):
                with self.subTest(width=width):
                    self.open("/clinic-cards", (width, 844), signed_in=False)
                    self.assert_fits_a_phone_at_double_text_size("clinic cards", width)
                    # One card shows what is printed; the rest wait for a computer.
                    expect(self.page.locator(".clinic-card:visible")).to_have_count(1)


class FamilyDoorsAndSendTest(SavesFailureArtifacts, OnAPhone, StaticLiveServerTestCase):
    """Spec #655 (#673, #674) in a browser: the two doors go to their pages and a press counts;
    the address 傳給他 sends counts once and loses its mark; 長輩不肯去怎麼說 with 傳給他 fits a
    phone at 200% and, without JavaScript, shows the message and the address with no button."""

    fixtures = ("questions_fixture.json",)

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def open_context(self, javascript=True):
        self.context = self.browser.new_context(
            **{**self.playwright.devices["Pixel 7"], "viewport": {"width": 390, "height": 844}},
            java_script_enabled=javascript,
        )
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.page = self.context.new_page()
        self.addCleanup(self.context.close)

    def count(self, column):
        row = GuestMonth.objects.first()
        return getattr(row, column) if row else 0

    def wait_for_count(self, column, value):
        # The press is sent as the page moves on; give the request a moment to arrive.
        for _ in range(50):
            if self.count(column) == value:
                return
            self.page.wait_for_timeout(100)
        self.assertEqual(self.count(column), value, column)

    def test_each_door_goes_to_its_page_and_its_press_counts(self):
        # Acceptance 12 and 23. Spec #741 acceptance 42 (#752, grill P15): the hero card's 開始
        # and two doors, 想了解助聽器 counted with the others.
        self.open_context()
        with self.saving_artifacts():
            for door, address, column in (
                ("開始", "/questionnaire_list", "door_self"),
                ("擔心家人的聽力", "/family", "door_family"),
                ("想了解助聽器", "/guide", "door_aids"),
            ):
                with self.subTest(door=door):
                    self.page.goto(f"{self.live_server_url}/")
                    self.main().get_by_role("link", name=door, exact=True).click()
                    expect(self.page).to_have_url(f"{self.live_server_url}{address}")
                    self.wait_for_count(column, 1)

    def test_the_sent_address_counts_once_and_loses_its_mark(self):
        # Acceptance 22, 24 and 25.
        self.open_context()
        with self.saving_artifacts():
            self.page.goto(f"{self.live_server_url}/questionnaire_list?via=send")
            expect(self.main().get_by_role("group", name="您目前的實際年齡？")).to_be_visible()
            expect(self.page).to_have_url(f"{self.live_server_url}/questionnaire_list")
            self.wait_for_count("send_opened", 1)
            self.page.reload()
            self.page.wait_for_load_state("load")
            self.page.wait_for_timeout(500)
            self.assertEqual(self.count("send_opened"), 1)
            # The address as passed on from the address bar, opened in another browser.
            passed_on = self.page.url
            self.open_context()
            self.page.goto(passed_on)
            self.page.wait_for_load_state("load")
            self.page.wait_for_timeout(500)
            self.assertEqual(self.count("send_opened"), 1)

    # Acceptance 7 (#675) and the reluctant page with 傳給他 (#674).
    PAGES = ("/family/reluctant", "/family/signs", "/family/loud-tv", "/family/huh")

    def test_the_pages_with_send_to_him_fit_a_phone_at_double_text_size(self):
        self.open_context()
        with self.saving_artifacts():
            for path in self.PAGES:
                with self.subTest(path=path):
                    self.page.goto(f"{self.live_server_url}{path}")
                    self.assert_fits_a_phone_at_double_text_size(path, width=390)
                    self.double_text(on=False)

    def test_without_javascript_the_message_and_address_are_there_to_copy(self):
        # Acceptance 20.
        self.open_context(javascript=False)
        with self.saving_artifacts():
            for path in self.PAGES:
                with self.subTest(path=path):
                    self.page.goto(f"{self.live_server_url}{path}")
                    box = self.main().locator(".send-to-him .tip-box")
                    expect(box).to_be_visible()
                    expect(box).to_contain_text("分享你一個聽力自我篩檢")
                    expect(box).to_contain_text(
                        f"{self.live_server_url}/questionnaire_list?via=send"
                    )
                    for name in ("傳給他做篩檢", "複製訊息"):
                        expect(self.main().get_by_role("button", name=name)).to_be_hidden()


class ContentSecurityPolicyTest(SavesFailureArtifacts, StaticLiveServerTestCase):
    """Security check 2026-11-19: with the Content-Security-Policy on, the pages that run inline
    scripts (every page's head, the answer page, the guide's folds) and the React pages still
    run all of theirs; a script the policy blocked would show as a violation here."""

    fixtures = ("questions_fixture.json",)
    WATCH = (
        "window.cspViolations = [];"
        "document.addEventListener('securitypolicyviolation', (event) =>"
        " window.cspViolations.push(`${event.violatedDirective} ${event.blockedURI}`));"
    )

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def setUp(self):
        self.context = self.browser.new_context()
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.context.add_init_script(self.WATCH)
        self.page = self.context.new_page()
        self.addCleanup(self.context.close)

    def assert_no_violations(self, paths):
        for path in paths:
            with self.subTest(path=path):
                self.page.goto(f"{self.live_server_url}{path}")
                self.page.wait_for_load_state("networkidle")
                self.assertEqual(self.page.evaluate("window.cspViolations"), [])

    def test_a_visitors_pages(self):
        hhie_s = Questionnaire.objects.get(code="hhie-s")
        # The answer page's inline script took the loading state away: it ran.
        self.page.goto(f"{self.live_server_url}/questionnaire/{hhie_s.id}")
        expect(self.page.locator("html")).not_to_have_class(re.compile(r"\banswer-loading\b"))
        self.assert_no_violations(
            (
                "/",
                "/login",
                "/register",
                "/questionnaire_list",
                f"/questionnaire/{hhie_s.id}",
                "/learn/simulator",
                "/family/hearing-aids",
                "/qa",
                "/admin/login/",
            )
        )

    def test_a_signed_in_users_pages(self):
        with self.saving_artifacts():
            self.context.add_cookies([signed_in_without_records(self, "csp_user")])
            self.assert_no_violations(("/", "/my_hearing", "/audiograms/new", "/account"))


class BirdAndHeroCardTest(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """#749 (ADR 0076): the bird's bubble and the blue hero card wrap their words at 200% text on
    a 320px phone, with nothing cut off and no sideways scroll."""

    fixtures = ("questions_fixture.json",)

    def setUp(self):
        call_command("seed_questionnaires", verbosity=0)
        user = consented_user(username="bird_hero_user_with_a_long_name", birth_year=1950)
        self.record = submission_with_answers(user, "hhie-s", [4] * 10)
        self.sign_in(user)

    def test_the_bubble_and_the_card_wrap_on_a_phone_at_double_text_size(self):
        pages = (
            ("/", True, True),
            (f"/submission/{self.record.pk}", True, True),
            ("/questionnaire_list?concern=life_impact", True, True),
            ("/account", True, False),
            ("/login", False, False),
        )
        for path, signed_in, hero in pages:
            with self.subTest(path=path):
                self.open(path, size=(320, 640), signed_in=signed_in)
                with self.saving_artifacts():
                    self.assert_fits_a_phone_at_double_text_size(path)
                    parts = [".bird-bubble", ".bird-title", ".bird-lead"]
                    if hero:
                        parts += [".hero-card", ".hero-card .btn"]
                    for part in parts:
                        for element in self.main().locator(part).all():
                            box = element.bounding_box()
                            if not box or box["width"] <= 2:
                                continue
                            self.assertLessEqual(box["x"] + box["width"], 320, part)
                            cut = element.evaluate("el => el.scrollWidth - el.clientWidth")
                            self.assertLessEqual(cut, 0, part)

    # Spec #741 acceptance 57 (#758): on the three pages it names, the small cards keep their
    # words inside too: the home page's white entry card and two tiles, the front stacked card
    # and the list's cards, the result's rows; each at least once. The answer card's boxes are
    # in HearingAidGuideTest.
    def test_the_small_cards_wrap_on_a_phone_at_double_text_size(self):
        pages = (
            ("/", (".entry-card", ".journey-tile")),
            ("/questionnaire_list", ('.card-stack-card[data-offset="0"]', ".questionnaire-card")),
            (f"/submission/{self.record.pk}", (".action-card",)),
        )
        for path, parts in pages:
            with self.subTest(path=path):
                self.open(path, size=(320, 640))
                with self.saving_artifacts():
                    self.assert_fits_a_phone_at_double_text_size(path)
                    for part in parts:
                        shown = [e for e in self.main().locator(part).all() if e.is_visible()]
                        self.assertTrue(shown, part)
                        for element in shown:
                            words = element.text_content().split()[0]
                            box = element.bounding_box()
                            self.assertGreaterEqual(box["x"], 0, words)
                            self.assertLessEqual(box["x"] + box["width"], 320, words)
                            cut = element.evaluate("el => el.scrollWidth - el.clientWidth")
                            self.assertLessEqual(cut, 0, words)


class ChoiceFillTest(SavesFailureArtifacts, OnAPhone, StaticLiveServerTestCase):
    """Spec #812 F4b (#816, acceptance 17-21): on both answer pages the answer just chosen fills
    from the left (0.3 s) and draws its round tick (0.25 s); one already chosen when the page
    shows just is, and with reduced motion nothing plays."""

    fixtures = ("questions_fixture.json",)
    WHITE = "rgb(255, 255, 255)"
    CLEAR = "rgba(0, 0, 0, 0)"
    BRAND_SELECTED = "rgb(230, 240, 251)"
    PRIMARY = "rgb(0, 102, 204)"
    # [name, on the answer or its tick, length, wait] in milliseconds.
    FILL = ("choice-fill", "", 300, 0)
    TICK = ("choice-tick", "::after", 250, 100)
    # Every answer animation that starts, from the page's first frame, so none is missed however
    # slow the run: which answer, and the FILL / TICK facts above.
    RECORD = """
        window.choiceAnimations = [];
        document.addEventListener("animationstart", (event) => {
            if (!event.animationName.startsWith("choice-")) return;
            const animation = event.target.getAnimations({ subtree: true })
                .find((a) => a.animationName === event.animationName);
            const timing = animation.effect.getTiming();
            window.choiceAnimations.push([event.target.textContent.trim(), event.animationName,
                event.pseudoElement, timing.duration, timing.delay]);
        }, true);
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def setUp(self):
        self.client.force_login(consented_user(username="choice_fill_e2e"))
        self.cookie = {
            "name": settings.SESSION_COOKIE_NAME,
            "value": self.client.cookies[settings.SESSION_COOKIE_NAME].value,
            "url": self.live_server_url,
        }

    def open(self, code, reduced_motion="no-preference"):
        self.context = self.browser.new_context(
            **self.playwright.devices["Pixel 7"], reduced_motion=reduced_motion
        )
        self.context.add_cookies([self.cookie])
        self.context.add_init_script(self.RECORD)
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.page = self.context.new_page()
        self.addCleanup(self.context.close)
        questionnaire = Questionnaire.objects.get(code=code)
        self.page.goto(f"{self.live_server_url}/questionnaire/{questionnaire.pk}")

    def open_form_back_with_errors(self, reduced_motion="no-preference"):
        """The general answer page, the Django form: sent with only the hearing aid question and
        question 1 answered, it comes back with those two chosen and the rest asked for."""
        self.open("hhie-s", reduced_motion)
        expect(self.main().locator(".answer-app").get_by_role("group")).to_be_visible()
        with self.page.expect_navigation():
            self.page.evaluate(
                """() => {
                    const form = document.getElementById("answer-form");
                    form.querySelector("#question-hearing-aid input[value=False]").checked = true;
                    form.querySelector("#question-1 input[value='2']").checked = true;
                    form.submit();
                }"""
            )
        expect(self.page.locator("#error-summary")).to_be_visible()
        return self.main().locator("#answer-form")

    def played(self):
        """The answer animations started since the last call."""
        return self.page.evaluate(
            "() => window.choiceAnimations.splice(0, window.choiceAnimations.length)"
        )

    def choice(self, group, text):
        return group.locator("div.choice-group label").filter(
            has=self.page.get_by_label(text, exact=True)
        )

    def look(self, label):
        """The answer's background and edge, and its tick's colour, picture and size."""
        return label.evaluate(
            """el => {
                const box = getComputedStyle(el);
                const tick = getComputedStyle(el, "::after");
                return [box.backgroundColor, box.backgroundImage, box.boxShadow,
                    tick.backgroundColor, tick.backgroundImage, tick.backgroundSize];
            }"""
        )

    def chosen_look(self):
        """Chosen as it is with nothing moving (#759): soft blue, a double blue edge, and the
        solid blue round tick at 1rem."""
        check = self.page.evaluate(
            "getComputedStyle(document.documentElement).getPropertyValue('--icon-check')"
        )
        return [
            self.BRAND_SELECTED,
            "none",
            f"{self.PRIMARY} 0px 0px 0px 2px inset",
            self.PRIMARY,
            check.strip(),
            "18px auto",
        ]

    def assert_fills(self, group, text):
        """The answer text just chosen plays the fill and the tick, nothing else plays, and it
        comes to rest exactly as chosen looks."""
        label = self.choice(group, text)
        expect(label.get_by_role("radio")).to_be_checked()
        wait_until(self.page, "window.choiceAnimations.length >= 2")
        self.assertEqual(sorted(self.played()), sorted([[text, *self.FILL], [text, *self.TICK]]))
        label.evaluate(
            "el => Promise.all(el.getAnimations({ subtree: true }).map((a) => a.finished))"
        )
        expect(label).not_to_have_class(re.compile(r"\bis-just-chosen\b"))
        self.assertEqual(self.look(label), self.chosen_look())
        self.assertEqual(self.played(), [])

    def assert_plain(self, label):
        """Not chosen, and not moving: white, with only the tick's empty room."""
        self.assertEqual(label.evaluate("el => el.getAnimations({ subtree: true }).length"), 0)
        look = self.look(label)
        self.assertEqual(
            [look[0], look[1], look[3], look[4]], [self.WHITE, "none", self.CLEAR, "none"]
        )

    # Acceptance 17, 18, 19 on the React page, which every questionnaire is answered on.
    def test_react_page_fills_the_answer_just_chosen_only(self):
        self.open("hhie-s")
        with self.saving_artifacts():
            app = self.main().locator(".answer-app")
            group = app.get_by_role("group")
            expect(group).to_contain_text("有沒有戴助聽器")
            self.page.wait_for_timeout(500)
            self.assertEqual(self.played(), [])
            group.get_by_label("沒戴").check()
            self.assert_fills(group, "沒戴")
            # 18: another answer plays; the one before is plain white at once.
            group.get_by_label("有戴").check()
            self.assert_plain(self.choice(group, "沒戴"))
            self.assert_fills(group, "有戴")
            self.next()
            self.question(1).get_by_label("有時").check()
            self.assert_fills(self.question(1), "有時")
            # 19: back on a question already answered, and forward again, the answers just are.
            self.main().get_by_role("button", name="上一題").click()
            expect(app.get_by_role("group").get_by_label("有戴")).to_be_checked()
            self.next()
            expect(self.question(1).get_by_label("有時")).to_be_checked()
            self.page.wait_for_timeout(500)
            self.assertEqual(self.played(), [])
            self.assertEqual(self.look(self.choice(self.question(1), "有時")), self.chosen_look())
            # 19: a draft carried on is chosen as it was left.
            self.page.reload()
            self.main().get_by_role("button", name="接著答").click()
            expect(self.question(1).get_by_label("有時")).to_be_checked()
            self.page.wait_for_timeout(500)
            self.assertEqual(self.played(), [])

    # Acceptance 17 and 21 on IOI-HA: the arrow keys choose as a tap does, and the radio is still
    # the chosen one for screen readers.
    def test_ioi_ha_fills_when_chosen_by_tap_or_keyboard(self):
        self.open("ioi-ha")
        with self.saving_artifacts():
            group = self.main().locator(".answer-app").get_by_role("group")
            expect(group).to_contain_text("第 1 題，共 7 題")
            radios = group.get_by_role("radio")
            labels = group.locator("div.choice-group label")
            first, second = labels.nth(0).inner_text().strip(), labels.nth(1).inner_text().strip()
            radios.first.check()
            self.assert_fills(group, first)
            radios.first.focus()
            self.page.keyboard.press("ArrowDown")
            expect(radios.nth(1)).to_be_checked()
            expect(radios.nth(1)).to_be_focused()
            self.assert_fills(group, second)
            self.assert_plain(labels.nth(0))

    # Acceptance 17, 18, 19 and 21 on the general answer page, the Django form back with errors.
    def test_form_back_with_errors_fills_only_what_is_chosen_there(self):
        form = self.open_form_back_with_errors()
        with self.saving_artifacts():
            first = form.locator("#question-1")
            expect(first.get_by_label("有時")).to_be_checked()
            self.page.wait_for_timeout(500)
            self.assertEqual(self.played(), [])
            self.assertEqual(self.look(self.choice(first, "有時")), self.chosen_look())
            first.get_by_label("常常").check()
            self.assert_plain(self.choice(first, "有時"))
            self.assert_fills(first, "常常")
            second = form.locator("#question-2")
            second.get_by_label("常常").check()
            self.assert_fills(second, "常常")
            self.page.keyboard.press("ArrowDown")
            expect(second.get_by_label("有時")).to_be_checked()
            self.assert_fills(second, "有時")

    # Acceptance 20: with reduced motion the answer is simply chosen, on both pages.
    def test_reduced_motion_simply_chooses(self):
        for page in ("React page", "Django form"):
            with self.subTest(page):
                if page == "React page":
                    self.open("hhie-s", reduced_motion="reduce")
                    group = self.main().locator(".answer-app").get_by_role("group")
                    expect(group).to_contain_text("有沒有戴助聽器")
                    text = "沒戴"
                else:
                    group = self.open_form_back_with_errors("reduce").locator("#question-2")
                    text = "常常"
                group.get_by_label(text).check()
                self.assertEqual(self.look(self.choice(group, text)), self.chosen_look())
                self.page.wait_for_timeout(500)
                self.assertEqual(self.played(), [])


class PressShrinkTest(SavesFailureArtifacts, OnAPhone, StaticLiveServerTestCase):
    """#815 (spec #812 acceptance 11-16, F1 and F5, ADR 0091): a clickable card and a button
    shrink to 97% in 0.1s while pressed, the card's round icon grows to 110%; the colours change
    as before. Tabs, switches, answer choices, text links and disabled buttons do not shrink, nor
    anything with reduced motion. Presses are forced the way DevTools does: headless Chromium on
    Linux never sets :active from simulated touch (CI probe, 2026-10-22); a real finger is checked
    by hand on a phone."""

    fixtures = ("questions_fixture.json",)
    PRESSED_CARD = "rgb(238, 245, 252)"  # --color-brand-soft, as before
    PRIMARY_ACTIVE = "rgb(0, 68, 136)"
    FOCUS_RING = "rgba(0, 113, 227, 0.45) 0px 0px 0px 4.5px"
    ICONS = ":is(.action-card-icon, .questionnaire-icon)"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def setUp(self):
        self.user = consented_user(username="press_shrink_e2e", password="press-shrink-pass")
        self.hhie_s = Questionnaire.objects.get(code="hhie-s")
        self.client.force_login(self.user)
        self.cookie = {
            "name": settings.SESSION_COOKIE_NAME,
            "value": self.client.cookies[settings.SESSION_COOKIE_NAME].value,
            "url": self.live_server_url,
        }

    def open(self, width=390, motion=True, signed_in=True):
        # Narrower than 1024, a phone without a mouse; at 1024, a computer with one.
        phone = width < 1024
        self.context = self.browser.new_context(
            viewport={"width": width, "height": 900},
            reduced_motion="no-preference" if motion else "reduce",
            has_touch=phone,
            is_mobile=phone,
        )
        if signed_in:
            self.context.add_cookies([self.cookie])
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.page = self.context.new_page()
        self.addCleanup(self.context.close)

    def go(self, path):
        self.page.goto(f"{self.live_server_url}{path}")
        self.page.wait_for_load_state("load")

    def style(self, locator, prop):
        return locator.evaluate("(el, prop) => getComputedStyle(el)[prop]", prop)

    @staticmethod
    def settled(locator):
        """Wait for the element's own transitions to finish, then hand it back."""
        locator.evaluate("el => Promise.all(el.getAnimations().map(a => a.finished))")
        return locator

    @contextmanager
    def forced(self, target, *states):
        """Forces states (e.g. "active") on target for the block, as DevTools does."""
        target.scroll_into_view_if_needed()
        devtools = self.context.new_cdp_session(self.page)
        devtools.send("DOM.enable")
        devtools.send("CSS.enable")
        target.evaluate("el => el.setAttribute('data-e2e-forced', '')")
        root = devtools.send("DOM.getDocument")["root"]["nodeId"]
        node = devtools.send("DOM.querySelector", {"nodeId": root, "selector": "[data-e2e-forced]"})
        target.evaluate("el => el.removeAttribute('data-e2e-forced')")

        def force(states):
            devtools.send(
                "CSS.forcePseudoState", {"nodeId": node["nodeId"], "forcedPseudoClasses": states}
            )

        force(list(states))
        try:
            yield
        finally:
            force([])
            devtools.detach()

    @staticmethod
    def watch_scale(locator):
        """Starts listening for the end of locator's own scale transition. A 0.1s transition is
        often over before a read after the press could find it running, so its end is caught."""
        locator.evaluate(
            """el => {
                el.scaleEnded = new Promise((resolve) => {
                    el.addEventListener('transitionend', (event) => {
                        if (event.target === el && event.propertyName === 'scale') {
                            resolve(event.elapsedTime);
                        }
                    });
                    setTimeout(() => resolve(null), 2000);
                });
            }"""
        )

    @staticmethod
    def scale_seconds(locator):
        """How long the scale transition watch_scale caught took, None if none ran."""
        return locator.evaluate("el => el.scaleEnded")

    def assert_shrinks(self, target, pressed_colour=None):
        """Pressed: 97% within 0.1s, and the colour still changes; let go: back to full size."""
        before = self.style(target, "backgroundColor")
        self.assertEqual(self.style(target, "scale"), "none")
        self.watch_scale(target)
        with self.forced(target, "active"):
            self.assertAlmostEqual(self.scale_seconds(target), 0.1)
            self.assertEqual(self.style(self.settled(target), "scale"), "0.97")
            colour = self.style(target, "backgroundColor")
            self.assertNotEqual(colour, before)
            if pressed_colour:
                self.assertEqual(colour, pressed_colour)
            # Shrunk around its middle, nothing else moved: no sink on top of it.
            self.assertEqual(self.style(target, "transform"), "none")
        self.assertEqual(self.style(self.settled(target), "scale"), "none")

    def assert_stays_its_size(self, target, *states):
        target.scroll_into_view_if_needed()
        before = target.bounding_box()
        with self.forced(target, *states):
            self.settled(target)
            self.assertEqual(self.style(target, "scale"), "none")
            self.assertEqual(self.style(target, "transform"), "none")
            self.assertEqual(target.bounding_box(), before)

    # Acceptance 11: the card shrinks and its round icon grows, on a phone and under a mouse; the
    # signed-out home's doors shrink instead of sinking.
    def test_pressed_cards_shrink_and_their_icon_grows(self):
        submission_with_answers(self.user, "hhie-s", [2] * 10)
        cases = (
            ("questionnaire card", "/questionnaire_list?choose=self", True),
            ("action card", "/account", True),
            ("home door", "/", False),
        )
        for width in (390, 1024):
            for name, path, signed_in in cases:
                with self.subTest(name, width=width):
                    self.open(width=width, signed_in=signed_in)
                    self.go(path)
                    card = self.main().locator(f"a.link-card:has({self.ICONS})").first
                    icon = card.locator(self.ICONS)
                    self.assertEqual(self.style(icon, "scale"), "none")
                    self.assert_shrinks(card, None if width == 1024 else self.PRESSED_CARD)
                    self.watch_scale(icon)
                    with self.forced(card, "active"):
                        self.assertAlmostEqual(self.scale_seconds(icon), 0.1)
                        self.assertEqual(self.style(self.settled(icon), "scale"), "1.1")
                    self.assertEqual(self.style(self.settled(icon), "scale"), "none")

    # Acceptance 12: the site's button styles, solid, framed and red.
    def test_pressed_buttons_shrink(self):
        cases = (
            ("登入", "/login", "button", False, self.PRIMARY_ACTIVE),
            ("註冊新帳號", "/login", "link", False, None),
            ("刪除帳號", "/account/delete", "button", True, None),
        )
        for name, path, role, signed_in, pressed in cases:
            with self.subTest(name):
                self.open(signed_in=signed_in)
                self.go(path)
                button = self.main().get_by_role(role, name=name, exact=True)
                self.assert_shrinks(button, pressed)

    # Acceptance 13: a disabled button stays as it is.
    def test_a_disabled_button_does_not_shrink(self):
        self.open(signed_in=False)
        with self.saving_artifacts():
            self.go("/login")
            button = self.main().get_by_role("button", name="登入", exact=True)
            button.evaluate("el => { el.disabled = true; }")
            self.assert_stays_its_size(button, "active")

    # Acceptance 14: tabs, switches, answer choices and text links keep their own feedback.
    def test_tabs_switches_choices_and_text_links_do_not_shrink(self):
        submission_with_answers(self.user, "hhie-s", [2] * 10)
        audiogram = Audiogram.objects.create(user=self.user, tested_on=date(2026, 9, 1))
        AudiogramPoint.objects.create(
            audiogram=audiogram, ear="right", conduction="air", frequency=1000, db=40
        )
        cases = (
            (
                "tab",
                "/questionnaire_list",
                lambda: self.page.get_by_role("navigation", name="主要導覽").get_by_role(
                    "link", name="紀錄"
                ),
            ),
            (
                "records switch",
                "/audiograms",
                lambda: (
                    self.main()
                    .get_by_role("navigation", name="紀錄種類")
                    .locator("a:not([aria-current])")
                    .first
                ),
            ),
            (
                "answer choice",
                f"/questionnaire/{self.hhie_s.pk}",
                lambda: self.page.locator("#answer-app div.choice-group label").first,
            ),
            (
                "text link",
                "/privacy",
                lambda: self.main().get_by_role("link", name="hearwellweb@gmail.com").last,
            ),
        )
        self.open()
        for name, path, find in cases:
            with self.subTest(name):
                self.go(path)
                target = find()
                expect(target).to_be_visible()
                self.assert_stays_its_size(target, "active")

    # Acceptance 15: keyboard focus alone neither shrinks nor moves a card or button, and the
    # focus ring stays while a key presses the button.
    def test_keyboard_focus_does_not_shrink(self):
        self.open(width=1024, signed_in=False)
        with self.saving_artifacts():
            self.go("/login")
            button = self.main().get_by_role("button", name="登入", exact=True)
            button.focus()
            self.assertTrue(button.evaluate("el => el.matches(':focus-visible')"))
            self.assertEqual(self.style(self.settled(button), "scale"), "none")
            self.assertEqual(self.style(button, "boxShadow"), self.FOCUS_RING)
            self.page.keyboard.down("Space")
            self.assertTrue(button.evaluate("el => el.matches(':active')"))
            self.assertEqual(self.style(button, "boxShadow"), self.FOCUS_RING)
            self.assertEqual(self.style(button, "transform"), "none")

            self.open(width=1024)
            self.go("/questionnaire_list?choose=self")
            card = self.main().locator("a.link-card").first
            card.focus()
            self.assertTrue(card.evaluate("el => el.matches(':focus-visible')"))
            self.assertEqual(self.style(self.settled(card), "scale"), "none")
            self.assertEqual(self.style(card, "transform"), "none")

    # Acceptance 16: with reduced motion only the colour changes.
    def test_reduced_motion_presses_only_change_colour(self):
        self.open(motion=False)
        with self.saving_artifacts():
            self.go("/questionnaire_list?choose=self")
            card = self.main().locator("a.link-card").first
            icon = card.locator(self.ICONS)
            self.assertNotEqual(self.style(card, "backgroundColor"), self.PRESSED_CARD)
            with self.forced(card, "active"):
                self.assertEqual(self.style(card, "scale"), "none")
                self.assertEqual(self.style(icon, "scale"), "none")
                self.assertEqual(self.style(card, "backgroundColor"), self.PRESSED_CARD)

            self.open(motion=False, signed_in=False)
            self.go("/login")
            button = self.main().get_by_role("button", name="登入", exact=True)
            with self.forced(button, "active"):
                self.assertEqual(self.style(button, "scale"), "none")
                self.assertEqual(self.style(button, "backgroundColor"), self.PRIMARY_ACTIVE)


class GlowFadeTest(SavesFailureArtifacts, LayoutOnAPhone, StaticLiveServerTestCase):
    """#813 (spec #812 G1, ADR 0091): scrolling down shrinks and fades the glow at the top of the
    page, and scrolling back to the top restores it; it does not move, staying under the current
    tab (ADR 0087). With reduced motion it stays as it was."""

    GLOW = ".page-glow > div"
    # The glow's middle on the screen, how wide it is drawn and how strongly.
    LOOK = """el => {
        const box = el.getBoundingClientRect();
        return { x: box.left + box.width / 2, y: box.top + box.height / 2, width: box.width,
                 opacity: parseFloat(getComputedStyle(el).opacity) };
    }"""

    def setUp(self):
        self.sign_in(consented_user(username="glow_fade_e2e"))

    def open_a_long_tab_page(self, size, reduced_motion="no-preference"):
        self.open("/questionnaire_list", size)
        self.page.emulate_media(reduced_motion=reduced_motion)
        # Long enough to scroll well past 320px on any screen.
        self.main().evaluate("main => { main.style.paddingBottom = '3000px'; }")
        glow = self.page.locator(self.GLOW)
        # ADR 0087's slide to the tab ends first.
        glow.evaluate(
            "el => Promise.all(el.getAnimations()"
            ".filter((a) => a instanceof CSSTransition).map((a) => a.finished))"
        )
        return glow

    def scroll_to(self, top):
        self.page.evaluate("top => window.scrollTo({ top, behavior: 'instant' })", top)
        wait_until(self.page, "top => Math.round(window.scrollY) === top", top)
        # The scroll-linked styles follow on the next frame.
        self.page.evaluate("() => new Promise((done) => requestAnimationFrame(() => done()))")

    # Acceptance 1 and the ticket's 左右位置 line: 320px down the glow is 0.6 times as big and
    # 0.25 as strong (the mockup's G1), its middle where it was on the screen, under the current
    # tab; back at the top it is as it was.
    def test_scrolling_down_shrinks_and_fades_the_glow(self):
        for size in (self.PHONE, self.DESKTOP):
            with self.subTest(width=size[0]):
                glow = self.open_a_long_tab_page(size)
                top = glow.evaluate(self.LOOK)
                self.assertEqual(top["opacity"], 1)
                tab = self.page.locator('.site-nav a[aria-current="page"]').bounding_box()
                self.assertAlmostEqual(top["x"], tab["x"] + tab["width"] / 2, delta=2)

                self.scroll_to(320)
                down = glow.evaluate(self.LOOK)
                self.assertAlmostEqual(down["opacity"], 0.25, delta=0.02)
                self.assertAlmostEqual(down["width"] / top["width"], 0.6, delta=0.02)
                self.assertAlmostEqual(down["x"], top["x"], delta=1)
                self.assertAlmostEqual(down["y"], top["y"], delta=1)

                self.scroll_to(0)
                back = glow.evaluate(self.LOOK)
                for key in top:
                    self.assertAlmostEqual(back[key], top[key], delta=0.5, msg=key)

    # Acceptance 2: with reduced motion the glow neither shrinks nor fades.
    def test_reduced_motion_keeps_the_glow_as_it_was(self):
        for size in (self.PHONE, self.DESKTOP):
            with self.subTest(width=size[0]):
                glow = self.open_a_long_tab_page(size, reduced_motion="reduce")
                top = glow.evaluate(self.LOOK)
                self.scroll_to(320)
                down = glow.evaluate(self.LOOK)
                self.assertEqual(down["opacity"], 1)
                self.assertEqual(down["width"], top["width"])


class ReadingProgressTest(SavesFailureArtifacts, OnAPhone, StaticLiveServerTestCase):
    """Spec #812 G5 (ticket #814, ADR 0091; acceptance 3-8, 10): a page over about two screens
    long has a thin glowing line under the header that grows with the scroll; a shorter page has
    none."""

    # A long page, and one well under two screens until its text doubles.
    LONG, SHORT = "/learn", "/login"
    # How far the line has grown: its scale along the page, 0 to 1.
    GROWN = (
        "el => { const scale = getComputedStyle(el).scale;"
        " return scale === 'none' ? 1 : Number(scale.split(' ')[0]); }"
    )

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch()

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def open(self, path, width=390, height=844, reduced_motion="no-preference", signed_in=False):
        self.context = self.browser.new_context(
            viewport={"width": width, "height": height}, reduced_motion=reduced_motion
        )
        if signed_in:
            self.context.add_cookies([signed_in_without_records(self, "progress_user")])
        self.context.tracing.start(screenshots=True, snapshots=True)
        self.page = self.context.new_page()
        self.addCleanup(self.context.close)
        self.page.goto(f"{self.live_server_url}{path}")
        self.page.wait_for_load_state("load")

    def line(self):
        """The line; at the top of the page it has no width yet, so is "shown" by its display."""
        return self.page.locator(".reading-progress")

    def screens_long(self):
        return self.page.evaluate("document.documentElement.scrollHeight / innerHeight")

    def scroll_to_share(self, share):
        """Scrolls share (0 to 1) of the way down, and waits for the line to grow as far."""
        self.page.evaluate(
            "share => scrollTo({ top: share * (document.documentElement.scrollHeight"
            " - innerHeight), behavior: 'instant' })",
            share,
        )
        wait_until(
            self.page,
            f"share => Math.abs(({self.GROWN})(document.querySelector('.reading-progress'))"
            " - share) < 0.02",
            share,
            timeout=5_000,
        )

    # 3: grows with the scroll, empty at the top, full at the foot; hidden from screen readers.
    def test_a_long_page_has_a_line_as_long_as_the_scroll(self):
        self.open(self.LONG)
        with self.saving_artifacts():
            self.assertGreater(self.screens_long(), 2)
            expect(self.line()).to_have_css("display", "block")
            expect(self.line()).to_have_attribute("aria-hidden", "true")
            for share in (0, 0.25, 0.5, 1):
                with self.subTest(share=share):
                    self.scroll_to_share(share)
            self.assertAlmostEqual(self.line().bounding_box()["width"], 390, delta=1)
            self.assertNotEqual(
                self.line().evaluate("el => getComputedStyle(el).boxShadow"), "none"
            )

    # 4, 5: none on a short page; doubling its text makes it long enough, and back again.
    def test_a_short_page_has_none_until_its_text_doubles(self):
        self.open(self.SHORT)
        with self.saving_artifacts():
            self.assertLess(self.screens_long(), 2)
            expect(self.line()).to_have_css("display", "none")
            self.double_text()
            self.assertGreater(self.screens_long(), 2)
            expect(self.line()).to_have_css("display", "block")
            self.double_text(on=False)
            expect(self.line()).to_have_css("display", "none")

    # 5: a shorter window makes the same page long enough.
    def test_a_shorter_window_brings_it_in(self):
        self.open(self.SHORT, height=1600)
        with self.saving_artifacts():
            expect(self.line()).to_have_css("display", "none")
            self.page.set_viewport_size({"width": 390, "height": 400})
            expect(self.line()).to_have_css("display", "block")

    # 6: on a phone scrolled until only the back button and the avatar float, at the very top of
    # the screen (Chromium has no status bar: env(safe-area-inset-top) is 0); taps go through it.
    def test_on_a_phone_it_sits_at_the_top_and_lets_taps_through(self):
        self.open(self.LONG, signed_in=True)
        with self.saving_artifacts():
            self.scroll_to_share(0.5)
            header = self.page.get_by_role("banner")
            expect(header).to_have_attribute("data-scrolled", "")
            line = self.line().bounding_box()
            self.assertEqual(line["y"], 0)
            hit = "([x, y]) => document.elementFromPoint(x, y)"
            for name in ("site-back", "site-avatar"):
                with self.subTest(name=name):
                    control = header.locator(f".{name}:visible")
                    expect(control).to_be_visible()
                    box = control.bounding_box()
                    x = box["x"] + box["width"] / 2
                    # Under the line, a tap reaches the page, not the line.
                    on_line = self.page.evaluate(f"{hit}.className", [x, line["y"] + 1])
                    self.assertNotIn("reading-progress", on_line)
                    # The control's middle is the control itself, uncovered.
                    in_middle = self.page.evaluate(
                        f"([x, y, name]) => !!({hit})([x, y]).closest(`.${{name}}`)",
                        [x, box["y"] + box["height"] / 2, name],
                    )
                    self.assertTrue(in_middle)

    # 7: on a wide screen, just under the tab bar, over no tab.
    def test_on_a_wide_screen_it_sits_under_the_tab_bar(self):
        self.open(self.LONG, width=1280, height=600)
        with self.saving_artifacts():
            self.assertGreater(self.screens_long(), 2)
            self.scroll_to_share(0.5)
            line = self.line().bounding_box()
            header = self.page.get_by_role("banner").bounding_box()
            self.assertAlmostEqual(line["y"], header["y"] + header["height"], delta=1)
            nav = self.page.get_by_role("navigation", name="主要導覽")
            for tab in nav.get_by_role("link").all():
                tab_box = tab.bounding_box()
                self.assertLessEqual(tab_box["y"] + tab_box["height"], line["y"])

    # 8: with reduced motion it is still there and still follows the scroll: it is information.
    def test_reduced_motion_keeps_the_line(self):
        self.open(self.LONG, reduced_motion="reduce")
        with self.saving_artifacts():
            expect(self.line()).to_have_css("display", "block")
            self.scroll_to_share(0.5)

    # 10: not printed.
    def test_not_printed(self):
        self.open(self.LONG)
        with self.saving_artifacts():
            self.scroll_to_share(0.5)
            expect(self.line()).to_be_visible()
            self.page.emulate_media(media="print")
            expect(self.line()).to_be_hidden()
