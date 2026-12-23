"""Screenshots of every page, for proving the Tailwind migration changes nothing (#122, #119).

Not named test_*.py and not part of e2e.main_flow, so no normal test run or CI job reaches it.
Build the frontend first, then capture into a folder of your choice (e2e-artifacts/ is ignored):

    npm run build --prefix frontend
    SHOTS_DIR=e2e-artifacts/shots/main \\
        py313/bin/python manage.py test --settings=config.test_settings e2e.screenshots

SHOTS_GROUPS limits the run to some groups, comma separated (default: all of them):
public, answering, history, report, chrome (only the header, navigation and footer of
every page, plus the home-screen app header), and parts (only the trend chart, IOI-HA chart,
audiogram and level badges, which a redesign must leave untouched, #143). Compare two captures
with e2e/compare_shots.py.
Each capture also writes styles.json: the font family and root font size every page asks for,
since the screenshots themselves cannot show a lost web font.

The site's clock and the browser's clock are both fixed, the browser asks for reduced motion
(entrance animations stay still), and Google Fonts is blocked (the system font stands in), so two
captures of the same commit match. Font loading itself is
therefore not compared. Capture the baseline on main and the new set on your branch.
"""

import json
import os
import re
from contextlib import nullcontext
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.core.management import call_command
from django.test import Client
from django.urls import reverse
from playwright.sync_api import expect, sync_playwright

from e2e import main_flow
from screening.models import (
    Answer,
    Audiogram,
    AudiogramPoint,
    Category,
    NormGroup,
    Question,
    Questionnaire,
    ReportComparison,
    ReportShare,
    Submission,
    User,
)
from screening.tests.helpers import consented_user, fake_definition, register

# Playwright runs an event loop in this thread, which makes Django refuse database calls.
os.environ["DJANGO_ALLOW_ASYNC_UNSAFE"] = "true"

NOW = datetime(2026, 10, 1, 10, 0, tzinfo=ZoneInfo("Asia/Taipei"))
WIDTHS = (390, 1024)
BODY_FONT_FILES = re.compile(r".*/noto-sans-tc-[^/]*\.woff2?$")
GROUPS = ("public", "answering", "history", "report", "chrome", "parts")
# Page -> the parts cropped from it; each crop holds only the drawing, not the frame around it.
PARTS = {
    "my-hearing-hhie-s": (
        ("trend-chart", "#trend-chart .recharts-surface"),
        ("level-badge", ".level-badge"),
    ),
    "my-hearing-ioi-ha": (("ioi-ha-chart", ".ioi-columns"),),
    "audiograms": (("degree-badge", ".level-badge"),),
    # #465 drew each ear's degree as a coloured block in place of a badge.
    "audiogram-detail": (
        ("audiogram", ".audiogram-plot svg"),
        ("ear-block", ".audiogram-ear-block"),
    ),
    "audiogram-compare": (("audiogram", ".audiogram-plot svg"),),
}
# Recharts and the audiogram draw with JavaScript after load; wait out their animations.
SETTLE_MS = 1600
CHARTS = "#trend-chart, #audiogram-chart, #audiogram-app"


class Shot:
    def __init__(self, group, name, url, who="user", javascript=True, media="screen"):
        self.group, self.name, self.url = group, name, url
        self.who, self.javascript, self.media = who, javascript, media

    def filename(self, width, part=None):
        flags = f"--{self.who}"
        if not self.javascript:
            flags += "--nojs"
        if self.media == "print":
            flags += "--print"
        prefix = part or self.group
        return f"{prefix}--{self.name}{flags}--{width}.png"


class Screenshots(StaticLiveServerTestCase):
    fixtures = ("questions_fixture.json",)
    # Some pages print the site's address; a random port would differ between two captures.
    port = 8765

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.playwright = sync_playwright().start()
        # Same text rasterising on every run, so glyph edges do not differ between captures.
        cls.browser = cls.playwright.chromium.launch(
            args=["--font-render-hinting=none", "--disable-gpu", "--force-color-profile=srgb"]
        )

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.playwright.stop()
        super().tearDownClass()

    def setUp(self):
        if "SHOTS_DIR" not in os.environ:
            self.skipTest("set SHOTS_DIR to capture screenshots")
        self.out = Path(os.environ["SHOTS_DIR"])
        self.out.mkdir(parents=True, exist_ok=True)
        wanted = os.environ.get("SHOTS_GROUPS", ",".join(GROUPS)).split(",")
        self.groups = {g.strip() for g in wanted if g.strip()}
        unknown = self.groups - set(GROUPS)
        if unknown:
            raise ValueError(f"unknown SHOTS_GROUPS: {sorted(unknown)}")
        self.enterContext(mock.patch("django.utils.timezone.now", return_value=NOW))
        call_command("seed_questionnaires", verbosity=0)
        self.records = self.make_records()
        self.cookies = {
            "user": self.session(self.user),
            "new": self.session(User.objects.create_user(username="shots_new")),
            "anon": None,
            "admin": self.session(User.objects.create_superuser(username="shots_admin")),
        }

    def session(self, user):
        client = Client()
        client.force_login(user)
        return {
            "name": settings.SESSION_COOKIE_NAME,
            "value": client.cookies[settings.SESSION_COOKIE_NAME].value,
            "url": self.live_server_url,
        }

    def answered(self, code, scores, days_ago, **fields):
        questionnaire = Questionnaire.objects.get(code=code)
        record = Submission.objects.create(
            user=self.user,
            questionnaire=questionnaire,
            wearing_hearing_aid=fields.pop("wearing", False),
            **fields,
        )
        Answer.objects.bulk_create(
            Answer(submission=record, question=question, score=score)
            for question, score in zip(questionnaire.questions.all(), scores, strict=True)
        )
        Submission.objects.filter(pk=record.pk).update(created_at=NOW - timedelta(days=days_ago))
        return record

    def make_records(self):
        self.user = consented_user(username="shots_user", birth_year=1950)
        records = {
            "hhie-s-normal": self.answered("hhie-s", [0] * 10, 30),
            "hhie-s-mild": self.answered("hhie-s", [2] * 6 + [0] * 4, 20),
            "hhie-s-severe": self.answered("hhie-s", [4] * 10, 10),
            "hhie-s-aided": self.answered("hhie-s", [2] * 3 + [0] * 7, 5, wearing=True),
            "hhia-s-normal": self.answered("hhia-s", [0] * 10, 29),
            "hhia-s-mild": self.answered("hhia-s", [2] * 6 + [0] * 4, 19),
            "hhia-s-severe": self.answered("hhia-s", [4] * 10, 9),
            "ssq12-tw": self.answered("ssq12-tw", [7, 6, 8, 5, 7, 6, 8, 7, 6, 5, 7, 8], 8),
        }
        records["ioi-ha"] = self.answered(
            "ioi-ha",
            [5, 2, 3, 4, 3, 5, 1],
            4,
            wearing=True,
            norm_group=NormGroup.MILD_MODERATE,
            norm_basis=records["hhie-s-severe"],
        )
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
        records["unknown"] = self.answered("unconfigured", [2] * 10, 3)
        ReportComparison.objects.create(
            user=self.user,
            questionnaire=records["hhie-s-severe"].questionnaire,
            unaided=records["hhie-s-severe"],
            aided=records["hhie-s-aided"],
        )
        ReportShare.objects.create(user=self.user, token="screenshots-fixed-token")
        for key, tested_on, db in (
            ("audiogram-newer", date(2026, 9, 1), 45),
            ("audiogram-older", date(2026, 6, 1), 35),
        ):
            records[key] = Audiogram.objects.create(user=self.user, tested_on=tested_on)
            AudiogramPoint.objects.bulk_create(
                AudiogramPoint(
                    audiogram=records[key], ear=ear, conduction="air", frequency=f, db=db
                )
                for ear in ("right", "left")
                for f in (250, 500, 1000, 2000, 4000, 8000)
            )
        return records

    def shots(self):
        r = self.records
        hhie_s = r["hhie-s-severe"].questionnaire
        audiogram = r["audiogram-newer"]
        share = reverse("shared_cover", args=["screenshots-fixed-token"])
        shots = []
        for name, url in (
            ("index", reverse("index")),
            ("privacy", reverse("privacy")),
            ("family", reverse("family_guide")),
            ("add-to-home", reverse("add_to_home")),
            # Spec #741 (#758): 了解, its stacked cards' drawings still under reduced motion.
            ("learn", reverse("learn")),
        ):
            shots += [Shot("public", name, url, who="anon"), Shot("public", name, url)]
        shots += [
            Shot("public", "login", reverse("login"), who="anon"),
            Shot("public", "register", reverse("register"), who="anon"),
            Shot("public", "consent", reverse("consent"), who="new"),
            Shot("public", "account", reverse("account_settings")),
            Shot("public", "account-birth-year", reverse("birth_year")),
            Shot("public", "account-delete", reverse("delete_account")),
            # Spec #633 (#636): 意見回饋 as from the privacy page's footer, and its sent page.
            Shot(
                "public",
                "feedback",
                f"{reverse('feedback')}?page=privacy&next=%2Fprivacy",
                who="anon",
            ),
            Shot("public", "feedback-sent", f"{reverse('feedback_sent')}?next=%2Fprivacy"),
            # #346: a returning user's 篩檢 is the catalogue; the wizard is behind 「幫我選問卷」.
            Shot("answering", "questionnaire-list", reverse("questionnaire_list")),
            Shot(
                "answering",
                "questionnaire-list-wizard",
                f"{reverse('questionnaire_list')}?wizard=1",
            ),
            # #152 moved the full list behind the wizard's 自己選問卷.
            Shot(
                "answering",
                "questionnaire-list-self",
                f"{reverse('questionnaire_list')}?choose=self",
            ),
            Shot("answering", "comparison-hhie-s", reverse("hhi_comparison", args=[hhie_s.pk])),
        ]
        for code in ("hhie-s", "hhia-s", "ssq12-tw", "ioi-ha"):
            url = reverse("screening", args=[Questionnaire.objects.get(code=code).pk])
            shots += [
                Shot("answering", f"answer-{code}", url),
                Shot("answering", f"answer-{code}", url, javascript=False),
            ]
        for key in (
            "hhie-s-normal",
            "hhie-s-mild",
            "hhie-s-severe",
            "hhia-s-normal",
            "hhia-s-mild",
            "hhia-s-severe",
            "unknown",
            "ssq12-tw",
            "ioi-ha",
        ):
            shots.append(Shot("answering", f"result-{key}", reverse("result", args=[r[key].pk])))
        for code in ("hhie-s", "hhia-s", "ssq12-tw", "ioi-ha"):
            url = f"{reverse('my_hearing')}?questionnaire={code}"
            shots.append(Shot("history", f"my-hearing-{code}", url))
        shots += [
            Shot("history", "audiograms", reverse("audiogram_list")),
            Shot("history", "audiogram-new", reverse("audiogram_new")),
            Shot("history", "audiogram-detail", reverse("audiogram_detail", args=[audiogram.pk])),
            Shot("history", "audiogram-edit", reverse("audiogram_edit", args=[audiogram.pk])),
            Shot("history", "audiogram-compare", reverse("audiogram_compare")),
            Shot("history", "audiogram-delete", reverse("audiogram_delete", args=[audiogram.pk])),
            Shot("report", "report", reverse("health_report")),
            Shot("report", "report", reverse("health_report"), media="print"),
            Shot("report", "shared-cover", share, who="anon"),
            Shot("report", "shared-report", f"{share}/report", who="anon"),
            Shot("report", "shared-report", f"{share}/report", who="anon", media="print"),
            Shot("report", "share-page", reverse("share_report")),
        ]
        shots += [
            Shot("public", "shared-invalid", reverse("shared_cover", args=["missing"]), who="anon"),
            Shot("public", "admin-login", reverse("admin:login"), who="anon"),
            Shot("public", "admin-index", reverse("admin:index"), who="admin"),
            Shot(
                "public",
                "admin-questionnaires",
                reverse("admin:screening_questionnaire_changelist"),
                who="admin",
            ),
        ]
        return shots

    def open(self, shot, width, standalone=False):
        # Reduced motion keeps animations still: Chromium layered a page differently while the
        # header wave (gone since #748) played than after it ended, so pages captured near its
        # end, like the charts after SETTLE_MS, differed between captures by a few pixels.
        context = self.browser.new_context(
            viewport={"width": width, "height": 900},
            java_script_enabled=shot.javascript,
            reduced_motion="reduce",
        )
        # Noto Sans TC loads in slices whose timing moves Latin glyphs between captures; the
        # system font keeps every capture alike (the font itself is not compared).
        context.route(BODY_FONT_FILES, lambda route: route.abort())
        if self.cookies[shot.who]:
            context.add_cookies([self.cookies[shot.who]])
        if standalone:
            context.add_init_script(main_flow.SiteHeaderTest.STANDALONE)
        page = context.new_page()
        page.clock.set_fixed_time(NOW)
        page.emulate_media(media=shot.media)
        # The header's 登入 and 離開 blur what is behind them (backdrop-filter), and Chromium drew
        # their edges a few pixels apart from one browser launch to the next. The site's own
        # reduced-transparency look (white, no blur) draws the same every time. Playwright has no
        # option for it, so set it through Chromium, keeping the media type and reduced motion.
        context.new_cdp_session(page).send(
            "Emulation.setEmulatedMedia",
            {
                "media": shot.media,
                "features": [
                    {"name": "prefers-reduced-transparency", "value": "reduce"},
                    {"name": "prefers-reduced-motion", "value": "reduce"},
                ],
            },
        )
        page.goto(f"{self.live_server_url}{shot.url}")
        # Wait for what React draws, not networkidle (Playwright discourages it; it once never
        # came in CI): the trend chart's API answer, the answer page's questions, the audiograms.
        if shot.javascript:
            expect(page.get_by_text("趨勢圖載入中…")).to_have_count(0)
            expect(page.locator("html.answer-loading")).to_have_count(0)
            # Attached, not visible: on the report the audiogram waits in a closed fold (#471).
            for mount, drawn in (("#audiogram-chart", "svg"), ("#audiogram-app", ".step-progress")):
                if page.locator(mount).count():
                    expect(page.locator(f"{mount} {drawn}").first).to_be_attached()
        page.evaluate("document.fonts.ready")
        if page.locator(CHARTS).count():
            page.wait_for_timeout(SETTLE_MS)
        return context, page

    @staticmethod
    def chrome(page):
        return {
            "header": page.get_by_role("banner"),
            "nav": page.get_by_role("navigation", name="主要導覽"),
            "footer": page.get_by_role("contentinfo"),
        }

    def capture(self, page, path, locator=None):
        options = {"path": self.out / path, "animations": "disabled", "caret": "hide"}
        if locator is None:
            # A full-page screenshot stretches the viewport to the page's height, which redraws
            # the charts; caught mid-redraw, the trend chart's band names were sometimes missing.
            # Stretch it first (twice at most: a page may grow with a taller viewport) and let the
            # charts settle.
            for _ in range(2):
                height = page.evaluate("document.documentElement.scrollHeight")
                if height == page.viewport_size["height"]:
                    break
                page.set_viewport_size({"width": page.viewport_size["width"], "height": height})
            if page.locator(CHARTS).count():
                page.wait_for_timeout(SETTLE_MS)
            page.screenshot(full_page=True, **options)
        else:
            locator.screenshot(**options)

    def test_capture(self):
        taken = 0
        styles = {}
        chrome = "chrome" in self.groups
        parts = "parts" in self.groups
        for shot in self.shots():
            page_wanted = shot.group in self.groups
            if not (page_wanted or chrome or (parts and shot.name in PARTS)):
                continue
            # Registered only here, so the fake questionnaire shows up on no other page.
            unknown = shot.name == "result-unknown"
            if shot.name == "report-share-create":
                ReportShare.objects.filter(user=self.user).update(revoked_at=NOW)
            with register(fake_definition("unconfigured")) if unknown else nullcontext():
                for width in WIDTHS:
                    context, page = self.open(shot, width)
                    styles[shot.filename(width)] = page.evaluate(
                        "({ font: getComputedStyle(document.body).fontFamily,"
                        " rootSize: getComputedStyle(document.documentElement).fontSize })"
                    )
                    if page_wanted:
                        self.capture(page, shot.filename(width))
                        taken += 1
                    if chrome and shot.media == "screen":
                        for part, found in self.chrome(page).items():
                            # Django admin's login page has an empty, unseen footer.
                            if found.count() and found.is_visible():
                                self.capture(page, shot.filename(width, f"chrome--{part}"), found)
                                taken += 1
                    if parts and shot.media == "screen":
                        for part, selector in PARTS.get(shot.name, ()):
                            # Only what shows: 我的紀錄 folds older records (and their badges)
                            # under 看以前的 N 筆, so they cannot be cropped.
                            found = page.locator(selector).visible
                            # Seen first, so a renamed part cannot drop out of both captures.
                            expect(found.first).to_be_visible()
                            for index in range(found.count()):
                                name = shot.filename(width, f"parts--{part}-{index + 1}")
                                # Mid-screen, clear of the fixed header and phone tab bar.
                                found.nth(index).evaluate(
                                    "el => el.scrollIntoView({block: 'center'})"
                                )
                                self.capture(page, name, found.nth(index))
                                taken += 1
                    context.close()
            if shot.name == "report-share-create":
                ReportShare.objects.filter(user=self.user).update(revoked_at=None)
        (self.out / "styles.json").write_text(
            json.dumps(styles, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8"
        )
        if chrome:
            app = Shot("chrome", "questionnaire-list-app", reverse("questionnaire_list"))
            for width in WIDTHS:
                context, page = self.open(app, width, standalone=True)
                self.capture(
                    page, app.filename(width, "chrome--header"), page.get_by_role("banner")
                )
                taken += 1
                context.close()
        print(f"{taken} screenshots in {self.out}")
