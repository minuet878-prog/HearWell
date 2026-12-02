"""#797 (spec #794, the #795 mockup as the owner picked it): the owner deletes one questionnaire
record from its result page, after a confirm page; it goes for good with its answers."""

import json
import re
from dataclasses import replace
from datetime import date, datetime, timedelta
from functools import partial
from io import StringIO
from unittest.mock import patch

from django.contrib.auth.views import redirect_to_login
from django.core.cache import cache
from django.core.management import call_command
from django.db import connection, transaction
from django.test import Client, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from screening.fitting_route import add_months
from screening.models import (
    CONSENT_VERSION,
    PRIVACY_UPDATED_ON,
    Answer,
    NormGroup,
    Questionnaire,
    ReportShare,
    Submission,
    User,
)
from screening.questionnaires import hhia_s, hhie_s, ioi_ha, sadl, ssq12_tw
from screening.questionnaires.definition import RETEST_MONTHS
from screening.tests import test_pages
from screening.tests.helpers import consented_user, submission_with_answers
from screening.views.common import JUST_SAVED

MILD = (4, 4, 2, 0, 0, 0, 0, 0, 0, 2)  # 12 points: 輕到中度


def text(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).strip()


def main(response):
    page = response.content.decode()
    return page[page.index("<main") : page.index("</main>")]


def title(response):
    return text(re.search(r"<h1[^>]*>(.*?)</h1>", response.content.decode(), re.S).group(1))


def taken(submission, *moment):
    """Moves a record to this Taipei moment (year, month, day, hour, minute)."""
    at = timezone.make_aware(datetime(*moment), timezone.get_fixed_timezone(8 * 60))
    Submission.objects.filter(pk=submission.pk).update(created_at=at)
    return submission


class DeleteRecordTests(TestCase):
    fixtures = ("questions_fixture.json",)

    @classmethod
    def setUpTestData(cls):
        call_command("seed_questionnaires", stdout=StringIO())

    def setUp(self):
        self.user = consented_user(username="owner", password="pw-12345678")
        self.client.force_login(self.user)

    def record(self, *moment, scores=MILD, code=hhie_s.CODE, **fields):
        fields = {"wearing_hearing_aid": False} | fields
        return taken(submission_with_answers(self.user, code, scores, **fields), *moment)

    def test_asks_first_then_deletes_with_answers_and_goes_back_to_records(self):
        record = self.record(2026, 11, 28, 10, 0)
        url = reverse("submission_delete", args=[record.id])

        response = self.client.get(url)
        self.assertEqual(title(response), "確定要刪除 2026/11/28 的「聽力對生活的影響」紀錄嗎？")
        self.assertTrue(Submission.objects.filter(pk=record.pk).exists())

        response = self.client.post(url, follow=True)
        self.assertRedirects(response, reverse("my_hearing"))
        self.assertFalse(Submission.objects.filter(pk=record.pk).exists())
        self.assertFalse(Answer.objects.filter(submission_id=record.pk).exists())
        done = re.search(
            r'<div class="system-message system-message-success"[^>]*>(.*?)</div>',
            response.content.decode(),
            re.S,
        )
        self.assertIn(
            "已刪除 2026/11/28 的「聽力對生活的影響（HHIE-S）」紀錄。", text(done.group(1))
        )
        # Nothing left at all: 我的紀錄's empty state, not an error page.
        self.assertContains(response, "還沒有紀錄")

    def test_last_of_its_questionnaire_goes_to_records_showing_another(self):
        self.record(2026, 10, 2, 10, 0, code=ssq12_tw.CODE, scores=[6] * 12)
        record = self.record(2026, 11, 28, 10, 0)
        response = self.client.post(reverse("submission_delete", args=[record.id]), follow=True)
        self.assertRedirects(response, reverse("my_hearing"))
        self.assertContains(response, "已刪除 2026/11/28 的「聽力對生活的影響（HHIE-S）」紀錄。")
        self.assertContains(response, "日常聆聽能力（SSQ12-TW）")

    def test_same_day_record_shows_time_and_goes_back_to_its_tab(self):
        self.record(2026, 11, 28, 9, 30)
        record = self.record(2026, 11, 28, 14, 5)
        url = reverse("submission_delete", args=[record.id])

        response = self.client.get(url)
        self.assertEqual(
            title(response), "確定要刪除 2026/11/28 14:05 的「聽力對生活的影響」紀錄嗎？"
        )
        box = re.search(r'<div class="record-card">(.*?)</div>', main(response), re.S).group(1)
        self.assertIn("2026/11/28 14:05", text(box))
        response = self.client.post(url, follow=True)
        self.assertRedirects(response, f"{reverse('my_hearing')}?questionnaire={hhie_s.CODE}")
        self.assertContains(
            response, "已刪除 2026/11/28 14:05 的「聽力對生活的影響（HHIE-S）」紀錄。"
        )

    def test_every_result_type_ends_its_rows_with_the_red_delete_row(self):
        records = {
            "graded": self.record(2026, 11, 28, 10, 0),
            "average": self.record(2026, 11, 28, 10, 0, code=ssq12_tw.CODE, scores=[6] * 12),
            "norm": self.record(
                2026,
                11,
                28,
                10,
                0,
                code=ioi_ha.CODE,
                scores=[3] * 7,
                norm_group=NormGroup.UNGROUPED,
            ),
            "subscale": self.record(2026, 11, 28, 10, 0, code=sadl.CODE, scores=[4] * 15),
        }
        for kind, record in records.items():
            with self.subTest(kind):
                page = self.client.get(reverse("result", args=[record.id])).content.decode()
                # Under the rows on its own since the owner's 2026-12-02 check, the last card.
                rows = page.index('<div class="result-list">')
                self.assertLess(rows, page.index('<div class="result-delete">'))
                cards = re.findall(
                    r'<a class="link-card action-card[^"]*"[^>]*>.*?</a>', page[rows:], re.S
                )
                last = cards[-1]
                self.assertIn("link-card-danger", last)
                self.assertIn(f'href="{reverse("submission_delete", args=[record.id])}"', last)
                self.assertIn('<span class="link-card-title">刪除這筆紀錄</span>', last)

    def test_guest_result_has_no_delete_row(self):
        cache.clear()
        self.addCleanup(cache.clear)
        guest = Client()
        for code in (hhie_s.CODE, hhia_s.CODE):
            with self.subTest(code=code):
                questionnaire = Questionnaire.objects.get(code=code)
                body = {
                    "questionnaire": questionnaire.pk,
                    "wearing_hearing_aid": False,
                    "answers": [
                        {"question": question.pk, "score": score}
                        for question, score in zip(
                            questionnaire.questions.order_by("question_number"), MILD, strict=True
                        )
                    ],
                    "just_finished": True,
                }
                response = guest.post(
                    "/api/guest-scores/", json.dumps(body), content_type="application/json"
                )
                self.assertEqual(response.status_code, 200)
                html = response.json()["html"]
                self.assertNotIn("result-delete", html)
                self.assertNotIn("刪除這筆紀錄", html)

    def test_the_result_page_just_after_answering_has_the_delete_row_too(self):
        record = self.record(2026, 11, 28, 10, 0)
        session = self.client.session
        session[JUST_SAVED] = record.pk
        session.save()
        page = self.client.get(reverse("result", args=[record.id])).content.decode()
        self.assertIn(f'href="{reverse("submission_delete", args=[record.id])}"', page)
        self.assertIn('<span class="link-card-title">刪除這筆紀錄</span>', page)
        # The page did take the just-saved path: the flag was used up.
        self.assertNotIn(JUST_SAVED, self.client.session)

    def test_confirm_page_shows_which_record_and_cancel_goes_back_to_it(self):
        record = self.record(2026, 11, 28, 10, 0)
        page = main(self.client.get(reverse("submission_delete", args=[record.id])))
        self.assertIn('<div class="narrow-form delete-confirm">', page)
        box = re.search(r'<div class="record-card">(.*?)</div>', page, re.S).group(1)
        self.assertEqual(
            text(box), "聽力對生活的影響（HHIE-S） 2026/11/28 總分：12 助聽器：沒戴 輕度到中度影響"
        )
        cancel = re.search(
            r'<a class="btn btn-outline-primary btn-lg" href="([^"]+)">取消</a>', page
        )
        self.assertEqual(cancel.group(1), reverse("result", args=[record.id]))
        self.assertEqual(self.client.get(cancel.group(1)).status_code, 200)
        self.assertTrue(Submission.objects.filter(pk=record.pk).exists())
        self.assertIn('<button type="submit" class="btn btn-danger btn-lg">確定刪除</button>', page)
        # The owner's picks: no lead over the title, no lines about undoing or the trend chart.
        self.assertNotIn("bird-lead", page)
        self.assertNotIn("無法復原", page)
        self.assertNotIn("趨勢圖", page)

    def assert_untouched(self, record, response, status=404):
        if status is not None:
            self.assertEqual(response.status_code, status)
        self.assertTrue(Submission.objects.filter(pk=record.pk).exists())
        self.assertEqual(Answer.objects.filter(submission=record).count(), 10)

    def test_the_bottom_bar_marks_records_on_the_confirm_page(self):
        record = self.record(2026, 11, 28, 10, 0)
        page = self.client.get(reverse("submission_delete", args=[record.id])).content.decode()
        nav = test_pages.RedesignLayoutTests.NAV.search(page).group()
        current = re.findall(r'aria-current="page">.*?<span>([^<]+)</span>', nav, re.DOTALL)
        self.assertEqual(current, ["紀錄"])

    def test_someone_elses_missing_or_not_offered_record_is_404_and_kept(self):
        someone = consented_user(username="someone")
        theirs = submission_with_answers(someone, hhie_s.CODE, MILD)
        retired = Questionnaire.objects.create(code="retired-q", questionnaire_name="OLD")
        not_offered = Submission.objects.create(user=self.user, questionnaire=retired)
        missing = reverse("submission_delete", args=[theirs.id + not_offered.id + 100])
        for method in ("get", "post"):
            with self.subTest(method):
                url = reverse("submission_delete", args=[theirs.id])
                self.assert_untouched(theirs, getattr(self.client, method)(url))
                url = reverse("submission_delete", args=[not_offered.id])
                self.assertEqual(getattr(self.client, method)(url).status_code, 404)
                self.assertEqual(getattr(self.client, method)(missing).status_code, 404)
        self.assertTrue(Submission.objects.filter(pk=not_offered.pk).exists())

    def test_signed_out_goes_to_login_and_nothing_is_deleted(self):
        record = self.record(2026, 11, 28, 10, 0)
        url = reverse("submission_delete", args=[record.id])
        self.client.logout()
        for method in ("get", "post"):
            with self.subTest(method):
                response = getattr(self.client, method)(url)
                self.assertRedirects(
                    response, redirect_to_login(url).url, fetch_redirect_response=False
                )
        self.assert_untouched(record, response, status=302)

    def test_without_the_latest_consent_goes_to_consent_first(self):
        user = User.objects.create_user(username="not_agreed")
        self.client.force_login(user)
        record = submission_with_answers(user, hhie_s.CODE, MILD)
        url = reverse("submission_delete", args=[record.id])
        consent = redirect_to_login(url, reverse("consent")).url
        self.assertRedirects(self.client.get(url), consent, fetch_redirect_response=False)
        self.assertRedirects(self.client.post(url), consent, fetch_redirect_response=False)
        self.assertTrue(Submission.objects.filter(pk=record.pk).exists())

    def test_post_without_csrf_token_is_refused(self):
        record = self.record(2026, 11, 28, 10, 0)
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        response = client.post(reverse("submission_delete", args=[record.id]))
        self.assertEqual(response.status_code, 403)
        self.assert_untouched(record, response, status=403)

    def test_admin_stays_view_only_and_the_api_has_no_delete(self):
        record = self.record(2026, 11, 28, 10, 0)
        admin = User.objects.create_superuser(username="admin", password="pw-12345678")
        self.client.force_login(admin)
        change = self.client.get(reverse("admin:screening_submission_change", args=[record.pk]))
        self.assertEqual(change.status_code, 200)
        self.assertNotContains(change, "deletelink")
        delete = reverse("admin:screening_submission_delete", args=[record.pk])
        self.assertEqual(self.client.post(delete, {"post": "yes"}).status_code, 403)

        self.client.force_login(self.user)
        self.assertEqual(self.client.delete(f"/api/submissions/{record.pk}/").status_code, 405)
        self.assert_untouched(record, None, status=None)

    def test_the_record_is_gone_from_every_page_and_file(self):
        self.record(2026, 3, 2, 10, 0)
        record = self.record(2026, 11, 28, 10, 0)
        share = ReportShare.objects.create(user=self.user)
        pages = {
            "my_hearing": reverse("my_hearing"),
            "report": reverse("health_report"),
            "shared report": reverse("shared_report", args=[share.token]),
            "my data": reverse("download_my_data"),
        }
        for name, url in pages.items():  # the record is there to begin with
            with self.subTest(before=name):
                content = self.client.get(url).content.decode()
                self.assertTrue("2026/11/28" in content or "2026-11-28" in content)

        # Followed, so the 已刪除 message (which names the date) is shown and gone.
        self.client.post(reverse("submission_delete", args=[record.id]), follow=True)

        for name, url in pages.items():
            with self.subTest(after=name):
                content = self.client.get(url).content.decode()
                self.assertNotIn("2026/11/28", content)
                self.assertNotIn("2026-11-28", content)
                self.assertIn("2026", content)

    def test_home_reckons_the_next_screening_from_the_records_left(self):
        now = timezone.localtime()
        old = now - timedelta(days=240)  # past 6 months: due again
        self.record(old.year, old.month, old.day, 10, 0)
        record = self.record(now.year, now.month, now.day, 0, 0)
        tile = re.compile(r'<div class="journey-tile journey-tile-info">(.*?)</div>', re.S)
        before = text(tile.search(self.client.get(reverse("index")).content.decode()).group(1))
        self.assertNotIn("已到期", before)

        self.client.post(reverse("submission_delete", args=[record.id]))

        after = text(tile.search(self.client.get(reverse("index")).content.decode()).group(1))
        self.assertIn("已到期", after)

    def test_home_shows_the_day_the_record_left_falls_due(self):
        now = timezone.localtime()
        old = now - timedelta(days=30)  # still within 6 months: not due yet
        self.record(old.year, old.month, old.day, 10, 0)
        record = self.record(now.year, now.month, now.day, 0, 0)
        day = re.compile(r'<span class="journey-tile-small">(\d{4}/\d{2}/\d{2})</span>')
        before = day.search(self.client.get(reverse("index")).content.decode()).group(1)
        self.assertEqual(before, f"{add_months(now.date(), RETEST_MONTHS):%Y/%m/%d}")

        self.client.post(reverse("submission_delete", args=[record.id]))

        after = day.search(self.client.get(reverse("index")).content.decode()).group(1)
        self.assertEqual(after, f"{add_months(old.date(), RETEST_MONTHS):%Y/%m/%d}")

    def test_deleting_the_account_afterwards_still_removes_everything(self):
        self.record(2026, 3, 2, 10, 0)
        record = self.record(2026, 11, 28, 10, 0)
        self.client.post(reverse("submission_delete", args=[record.id]))

        self.client.post(reverse("delete_account"), {"password": "pw-12345678"})
        self.assertFalse(User.objects.filter(pk=self.user.pk).exists())
        self.assertFalse(Submission.objects.exists())
        self.assertFalse(Answer.objects.exists())


class PrivacyNoticeTests(TestCase):
    """#796 (spec #794 acceptance 22, the owner's words of 2026-12-01): the notice says owners
    delete single records themselves, and that deleted records stay in backups up to 10 days."""

    def setUp(self):
        self.main = text(main(self.client.get(reverse("privacy"))))

    def test_the_three_places_name_deleting_one_record(self):
        for words in (
            "您的資料會保存到您刪除那筆紀錄、刪除帳號，或要求刪除為止。",
            "您可以自己刪除單筆紀錄：問卷紀錄在那次結果頁最下面按「刪除這筆紀錄」，"
            "或在我的紀錄按「管理」；聽力圖在那張聽力圖的頁面按「刪除這張」。刪除後無法復原。",
            "刪除的資料（包括刪除的紀錄、刪除的帳號、超過 90 天的提問紀錄和意見回饋），"
            "在備份中最多再保留 10 天",
        ):
            with self.subTest(words=words[:12]):
                self.assertIn(words, self.main)
        self.assertNotIn("保存到您刪除帳號或要求刪除為止", self.main)

    def test_those_who_agreed_need_not_agree_again(self):
        # Spec #794 acceptance 22: only words change, so the consent version stays at 9, while the
        # updated date moves to the day it goes live.
        self.assertEqual(CONSENT_VERSION, 9)
        self.assertGreaterEqual(PRIVACY_UPDATED_ON, date(2026, 12, 2))
        self.assertIn(f"{PRIVACY_UPDATED_ON:%Y/%m/%d}", self.main)


class DeleteComparedRecordTests(TestCase):
    """#798: a record chosen for a questionnaire's report comparison (unaided or aided) takes
    that comparison with it; other comparisons and the pair's other record stay."""

    fixtures = ("questions_fixture.json",)
    NOTE = "聽力報告裡「戴與不戴助聽器」的比較也會一起刪掉。"

    @classmethod
    def setUpTestData(cls):
        call_command("seed_questionnaires", stdout=StringIO())

    def setUp(self):
        self.user = consented_user(username="owner", password="pw-12345678")
        self.client.force_login(self.user)
        record = partial(submission_with_answers, self.user)
        self.pair = {
            "unaided": record(hhie_s.CODE, MILD, wearing_hearing_aid=False),
            "aided": record(hhie_s.CODE, (0,) * 10, wearing_hearing_aid=True),
        }
        self.comparison = self.user.report_comparisons.create(
            questionnaire=self.pair["unaided"].questionnaire, **self.pair
        )
        ssq_pair = {
            "unaided": record(ssq12_tw.CODE, [4] * 12, wearing_hearing_aid=False),
            "aided": record(ssq12_tw.CODE, [7] * 12, wearing_hearing_aid=True),
        }
        self.other = self.user.report_comparisons.create(
            questionnaire=ssq_pair["unaided"].questionnaire, **ssq_pair
        )

    def test_confirm_page_says_the_comparison_goes_too(self):
        for side, record in self.pair.items():
            with self.subTest(side):
                page = main(self.client.get(reverse("submission_delete", args=[record.id])))
                note = re.search(
                    r'<div class="system-message system-message-info">(.*?)</div>', page, re.S
                )
                self.assertEqual(text(note.group(1)), self.NOTE)
                # Under the grey box, before the buttons.
                self.assertLess(page.index('class="record-card"'), note.start())
                self.assertLess(note.start(), page.index("<form"))

    def test_record_in_no_comparison_has_no_note(self):
        lone = submission_with_answers(self.user, hhie_s.CODE, MILD, wearing_hearing_aid=False)
        response = self.client.get(reverse("submission_delete", args=[lone.id]))
        self.assertNotIn(self.NOTE, main(response))

    def test_deleting_takes_its_comparison_and_leaves_the_rest(self):
        report_heading = f'id="comparison-{self.comparison.questionnaire_id}"'
        for side, record in self.pair.items():
            other_side = self.pair["aided" if side == "unaided" else "unaided"]
            with self.subTest(side):
                with transaction.atomic():
                    self.assertIn(report_heading, self.get_text(reverse("health_report")))
                    data = self.client.get(reverse("download_my_data")).json()
                    self.assertEqual(len(data["report_comparisons"]), 2)

                    self.client.post(reverse("submission_delete", args=[record.id]))

                    self.assertFalse(Submission.objects.filter(pk=record.pk).exists())
                    self.assertFalse(Answer.objects.filter(submission_id=record.pk).exists())
                    self.assertFalse(
                        self.user.report_comparisons.filter(pk=self.comparison.pk).exists()
                    )
                    # The other questionnaire's comparison and the pair's other record stay,
                    # and no other record is chosen in its place.
                    self.assertEqual(list(self.user.report_comparisons.all()), [self.other])
                    self.assertEqual(Answer.objects.filter(submission=other_side).count(), 10)
                    self.assertNotIn(report_heading, self.get_text(reverse("health_report")))
                    data = self.client.get(reverse("download_my_data")).json()
                    self.assertEqual(
                        [c["questionnaire"] for c in data["report_comparisons"]], ["SSQ12-TW"]
                    )
                    transaction.set_rollback(True)

    def get_text(self, url):
        return self.client.get(url).content.decode()


class DeleteNormBasisTests(TestCase):
    """#799 (spec #794 acceptance 9-12, the #795 mockup part 4 A as the owner picked it): an
    HHIE-S or HHIA-S that one or more IOI-HA took their norm group from stays until they go;
    the basis is never cleared or changed (ADR 0002)."""

    fixtures = ("questions_fixture.json",)
    TITLE = "這筆紀錄現在還不能刪除"

    @classmethod
    def setUpTestData(cls):
        call_command("seed_questionnaires", stdout=StringIO())

    def setUp(self):
        self.user = consented_user(username="owner", password="pw-12345678")
        self.client.force_login(self.user)
        # A norm basis is an unaided HHIE-S or HHIA-S (ADR 0002).
        self.basis = self.unaided_hhie_s(2026, 11, 28, 10, 0)
        self.url = reverse("submission_delete", args=[self.basis.id])

    def record(self, *moment, code, scores, **fields):
        record = taken(submission_with_answers(self.user, code, scores, **fields), *moment)
        record.refresh_from_db()  # taken() moves it in the database only
        return record

    def unaided_hhie_s(self, *moment):
        return self.record(*moment, code=hhie_s.CODE, scores=MILD, wearing_hearing_aid=False)

    def ioi_ha(self, *moment, basis=None):
        basis = basis or self.basis
        return self.record(
            *moment,
            code=ioi_ha.CODE,
            scores=[3] * 7,
            norm_group=NormGroup.MILD_MODERATE,
            norm_basis=basis,
        )

    def rows(self, main):
        rows = re.findall(
            r'<a class="link-card" href="([^"]+)">\s*<span class="link-card-body">(.*?)</span>\s*'
            r'<span class="link-card-arrow" aria-hidden="true">[^<]*</span>\s*</a>',
            main,
            re.S,
        )
        return [(href, text(body)) for href, body in rows]

    def assert_blocked_page(self, response, *ioi_has):
        self.assertEqual(response.status_code, 200)
        page = main(response)
        self.assertEqual(title(response), self.TITLE)
        self.assertNotIn("bird-lead", page)
        box = re.search(r'<div class="record-card">(.*?)</div>', page, re.S).group(1)
        self.assertEqual(
            text(box), "聽力對生活的影響（HHIE-S） 2026/11/28 總分：12 助聽器：沒戴 輕度到中度影響"
        )
        count = "這筆" if len(ioi_has) == 1 else f"這 {len(ioi_has)} 筆"
        self.assertIn(f"<p>先刪掉下面{count}，才能刪這筆。</p>", page)
        self.assertEqual(
            self.rows(page),
            [
                (
                    reverse("result", args=[record.id]),
                    f"{timezone.localtime(record.created_at):%Y/%m/%d} 助聽器使用成效（IOI-HA）",
                )
                for record in ioi_has
            ],
        )
        # No delete and no other button.
        self.assertNotIn("確定刪除", page)
        self.assertNotIn("<form", page)
        self.assertNotIn('class="btn', page)
        return page

    def assert_kept(self, *ioi_has):
        self.assertEqual(Answer.objects.filter(submission=self.basis).count(), 10)
        for record in ioi_has:
            record.refresh_from_db()
            self.assertEqual(record.norm_basis_id, self.basis.pk)
            self.assertEqual(record.norm_group, NormGroup.MILD_MODERATE)

    def test_confirm_page_lists_the_ioi_ha_oldest_first_with_no_delete(self):
        newer = self.ioi_ha(2026, 12, 1, 9, 0)
        older = self.ioi_ha(2026, 11, 30, 9, 0)
        self.assert_blocked_page(self.client.get(self.url), older, newer)

    def test_one_ioi_ha_is_named_as_this_one(self):
        only = self.ioi_ha(2026, 11, 30, 9, 0)
        self.assert_blocked_page(self.client.get(self.url), only)

    def test_same_day_blocking_ioi_ha_show_their_times(self):
        morning = self.ioi_ha(2026, 11, 30, 9, 0)
        afternoon = self.ioi_ha(2026, 11, 30, 14, 5)
        other_day = self.ioi_ha(2026, 12, 1, 10, 0)
        page = main(self.client.get(self.url))
        self.assertIn('<div class="narrow-form delete-confirm">', page)
        self.assertEqual(
            self.rows(page),
            [
                (reverse("result", args=[morning.id]), "2026/11/30 09:00 助聽器使用成效（IOI-HA）"),
                (
                    reverse("result", args=[afternoon.id]),
                    "2026/11/30 14:05 助聽器使用成效（IOI-HA）",
                ),
                (reverse("result", args=[other_day.id]), "2026/12/01 助聽器使用成效（IOI-HA）"),
            ],
        )

    def test_the_blocked_page_asks_as_many_queries_for_two_ioi_ha_as_for_more(self):
        # CODING_STANDARDS 15: the IOI-HA rows grow with the records.
        self.ioi_ha(2026, 11, 30, 9, 0)
        self.ioi_ha(2026, 12, 1, 9, 0)
        with CaptureQueriesContext(connection) as two:
            self.client.get(self.url)
        for day in range(2, 8):
            self.ioi_ha(2026, 12, day, 9, 0)
        with CaptureQueriesContext(connection) as eight:
            self.client.get(self.url)
        self.assertEqual(len(eight), len(two))

    def test_posting_anyway_deletes_nothing_and_shows_the_same_page(self):
        ioi_has = (self.ioi_ha(2026, 11, 30, 9, 0), self.ioi_ha(2026, 12, 1, 9, 0))
        page = self.assert_blocked_page(self.client.get(self.url), *ioi_has)

        response = self.client.post(self.url)

        self.assertEqual(self.assert_blocked_page(response, *ioi_has), page)
        self.assert_kept(*ioi_has)

    def test_when_the_database_still_refuses_it_shows_the_same_page(self):
        # The confirm page's check passed, then an IOI-HA took this record as its basis before
        # the delete: RESTRICT is the last guard, and the page says what blocks it now.
        # No URL reaches that guard (the row lock keeps the IOI-HA out of the gap), so the
        # first check is made stale by hand; the owner kept this test on 2026-12-02 (#794
        # cross review 5) knowing it follows how the view asks for the check.
        real = Submission.deletion
        calls = []

        def stale(record):
            calls.append(record)
            deletion = real(record)
            return replace(deletion, blocked_by=[]) if len(calls) == 1 else deletion

        added = self.ioi_ha(2026, 11, 30, 9, 0)
        with patch.object(Submission, "deletion", stale):
            response = self.client.post(self.url)

        self.assert_blocked_page(response, added)
        self.assert_kept(added)

    def test_once_its_ioi_ha_are_deleted_it_can_be_deleted(self):
        ioi_has = (self.ioi_ha(2026, 11, 30, 9, 0), self.ioi_ha(2026, 12, 1, 9, 0))
        for record in ioi_has:
            self.client.post(reverse("submission_delete", args=[record.id]))

        page = main(self.client.get(self.url))
        self.assertIn('<button type="submit" class="btn btn-danger btn-lg">確定刪除</button>', page)
        self.client.post(self.url)
        self.assertFalse(Submission.objects.filter(pk=self.basis.pk).exists())
        self.assertFalse(Answer.objects.filter(submission_id=self.basis.pk).exists())

    def test_an_ioi_ha_itself_deletes_and_leaves_its_basis_and_the_others_groups(self):
        other_basis = self.unaided_hhie_s(2026, 6, 1, 10, 0)
        doomed = self.ioi_ha(2026, 11, 30, 9, 0)
        sibling = self.ioi_ha(2026, 12, 1, 9, 0)
        elsewhere = self.ioi_ha(2026, 7, 1, 9, 0, basis=other_basis)

        response = self.client.get(reverse("submission_delete", args=[doomed.id]))
        self.assertContains(response, "確定刪除")
        self.client.post(reverse("submission_delete", args=[doomed.id]))

        self.assertFalse(Submission.objects.filter(pk=doomed.pk).exists())
        self.assertFalse(Answer.objects.filter(submission_id=doomed.pk).exists())
        self.assert_kept(sibling)
        elsewhere.refresh_from_db()
        self.assertEqual(
            (elsewhere.norm_basis_id, elsewhere.norm_group),
            (other_basis.pk, NormGroup.MILD_MODERATE),
        )
        # The basis now waits on one IOI-HA only.
        self.assert_blocked_page(self.client.get(self.url), sibling)


class RecordsManageTests(TestCase):
    """Spec #794, the owner's 2026-12-02 addition (the mockup-794-records-manage A, A, A, A):
    我的紀錄's 歷史 has 管理, where each record has a red-framed 刪除 to the same confirm page;
    from there, deleting or 取消 comes back to 管理."""

    fixtures = ("questions_fixture.json",)
    HINT = "按「刪除」會先問您，確定後才刪。"

    @classmethod
    def setUpTestData(cls):
        call_command("seed_questionnaires", stdout=StringIO())

    def setUp(self):
        self.user = consented_user(username="owner", password="pw-12345678")
        self.client.force_login(self.user)
        # Four HHIE-S: three shown, one under 看以前的 1 筆 (RECENT_SHOWN is 3).
        days = ((2026, 11, 28), (2026, 5, 20), (2025, 11, 18), (2025, 5, 2))
        self.records = [
            taken(submission_with_answers(self.user, hhie_s.CODE, MILD), *day, 10, 0)
            for day in days
        ]
        self.tab = f"{reverse('my_hearing')}?questionnaire={hhie_s.CODE}"
        self.manage = f"{self.tab}&manage=1"

    def delete_url(self, record):
        return f"{reverse('submission_delete', args=[record.id])}?from=records"

    def delete_buttons(self, page):
        return re.findall(
            r'<a class="btn btn-outline-danger records-delete" href="([^"]+)">(.*?)</a>', page, re.S
        )

    def test_history_has_manage_and_no_delete_until_it_is_pressed(self):
        page = main(self.client.get(self.tab))
        head = re.search(r'<div class="records-head">(.*?)</div>', page, re.S).group(1)
        self.assertIn('<h2 id="records-title" class="h4">歷史</h2>', head)
        self.assertIn(
            f'<a class="inline-link" href="{self.manage.replace("&", "&amp;")}">管理</a>', head
        )
        self.assertEqual(self.delete_buttons(page), [])
        self.assertNotIn(self.HINT, page)

    def test_manage_gives_every_record_a_delete_and_done_goes_back(self):
        page = main(self.client.get(self.manage))
        head = re.search(r'<div class="records-head">(.*?)</div>', page, re.S).group(1)
        done = re.search(r'<a class="inline-link" href="([^"]+)">完成</a>', head)
        self.assertIsNotNone(done)
        self.assertEqual(done.group(1), self.tab)
        self.assertNotIn(">管理<", head)
        self.assertIn(f"<p>{self.HINT}</p>", page)
        # Recent three sit in .records-rows; 看以前的 1 筆 stays folded and holds the fourth.
        fold = re.search(r'<details class="result-details"([^>]*)>(.*?)</details>', page, re.S)
        self.assertIsNotNone(fold)
        self.assertNotIn("open", fold.group(1))
        self.assertIn("看以前的 1 筆", fold.group(2))
        top_part = page[: fold.start()]
        self.assertEqual(
            [
                (href.replace("&amp;", "&"), text(name))
                for href, name in self.delete_buttons(top_part)
            ],
            [
                (self.delete_url(record), f"刪除 {when} 的紀錄")
                for record, when in zip(
                    self.records[:3], ("2026/11/28", "2026/05/20", "2025/11/18"), strict=True
                )
            ],
        )
        self.assertEqual(
            [
                (href.replace("&amp;", "&"), text(name))
                for href, name in self.delete_buttons(fold.group(2))
            ],
            [(self.delete_url(self.records[3]), "刪除 2025/05/02 的紀錄")],
        )
        # The record cards still open their result pages.
        for record in self.records:
            self.assertIn(
                f'<a class="link-card" href="{reverse("result", args=[record.id])}">', page
            )
        # Following 完成 returns to the default, non-manage view.
        done_page = main(self.client.get(done.group(1)))
        self.assertEqual(self.delete_buttons(done_page), [])
        self.assertNotIn(self.HINT, done_page)
        self.assertIn(">管理<", done_page)

    def test_manage_same_day_records_include_time_in_delete_button_labels(self):
        later = taken(submission_with_answers(self.user, hhie_s.CODE, MILD), 2026, 11, 28, 14, 5)
        page = main(self.client.get(self.manage))
        buttons = [(href.replace("&amp;", "&"), name) for href, name in self.delete_buttons(page)]
        self.assertEqual(
            buttons[:3],
            [
                (
                    self.delete_url(later),
                    '刪除<span class="visually-hidden"> 2026/11/28 14:05 的紀錄</span>',
                ),
                (
                    self.delete_url(self.records[0]),
                    '刪除<span class="visually-hidden"> 2026/11/28 10:00 的紀錄</span>',
                ),
                (
                    self.delete_url(self.records[1]),
                    '刪除<span class="visually-hidden"> 2026/05/20 的紀錄</span>',
                ),
            ],
        )

    def test_from_manage_cancel_and_delete_come_back_to_manage(self):
        record = self.records[1]
        page = main(self.client.get(self.delete_url(record)))
        cancel = re.search(
            r'<a class="btn btn-outline-primary btn-lg" href="([^"]+)">取消</a>', page
        ).group(1)
        cancel_url = cancel.replace("&amp;", "&")
        self.assertEqual(cancel_url, self.manage)
        # Following 取消 returns to this questionnaire's manage mode with nothing deleted.
        back_page = main(self.client.get(cancel_url))
        self.assertIn(self.HINT, back_page)
        self.assertEqual(len(self.delete_buttons(back_page)), 4)
        self.assertTrue(Submission.objects.filter(pk=record.pk).exists())

        response = self.client.post(self.delete_url(record), follow=True)
        self.assertRedirects(response, self.manage)
        self.assertFalse(Submission.objects.filter(pk=record.pk).exists())
        self.assertContains(response, "已刪除 2026/05/20 的「聽力對生活的影響（HHIE-S）」紀錄。")
        self.assertIn(self.HINT, main(response))

    def test_from_manage_the_last_of_a_questionnaire_goes_to_records(self):
        for record in self.records[1:]:
            self.client.post(self.delete_url(record))
        response = self.client.post(self.delete_url(self.records[0]), follow=True)
        self.assertRedirects(response, reverse("my_hearing"))
        self.assertContains(response, "還沒有紀錄")

    def test_from_manage_last_of_questionnaire_with_another_remaining_leaves_manage(self):
        taken(
            submission_with_answers(self.user, ssq12_tw.CODE, (6,) * 12),
            2026,
            10,
            1,
            10,
            0,
        )
        for record in self.records[1:]:
            self.client.post(self.delete_url(record))
        response = self.client.post(self.delete_url(self.records[0]), follow=True)
        self.assertRedirects(response, reverse("my_hearing"))
        page = main(response)
        self.assertNotContains(response, "還沒有紀錄")
        self.assertIn("日常聆聽能力（SSQ12-TW）", page)
        self.assertEqual(self.delete_buttons(page), [])
        self.assertNotIn(self.HINT, page)
        self.assertIn(">管理<", page)

    def test_from_manage_norm_basis_record_is_still_blocked(self):
        basis = self.records[0]
        Submission.objects.filter(pk=basis.pk).update(wearing_hearing_aid=False)
        ioi = taken(
            submission_with_answers(
                self.user,
                ioi_ha.CODE,
                (3,) * 7,
                norm_group=NormGroup.MILD_MODERATE,
                norm_basis=basis,
            ),
            2026,
            12,
            1,
            9,
            0,
        )
        url = self.delete_url(basis)
        for response in (self.client.get(url), self.client.post(url)):
            self.assertEqual(response.status_code, 200)
            self.assertEqual(title(response), "這筆紀錄現在還不能刪除")
            page = main(response)
            self.assertIn(reverse("result", args=[ioi.id]), page)
            self.assertNotIn("確定刪除", page)
            self.assertNotIn("<form", page)
        self.assertTrue(Submission.objects.filter(pk=basis.pk).exists())
        self.assertEqual(Answer.objects.filter(submission=basis).count(), 10)

    def test_from_the_result_page_cancel_still_goes_back_to_the_result(self):
        record = self.records[0]
        page = main(self.client.get(reverse("submission_delete", args=[record.id])))
        result = reverse("result", args=[record.id])
        self.assertIn(f'<a class="btn btn-outline-primary btn-lg" href="{result}">取消</a>', page)

    def test_manage_asks_as_many_queries_for_four_records_as_for_more(self):
        # CODING_STANDARDS 15: the rows, and their delete buttons, grow with the records.
        with CaptureQueriesContext(connection) as four:
            self.client.get(self.manage)
        for day in range(1, 9):
            taken(submission_with_answers(self.user, hhie_s.CODE, MILD), 2024, 1, day, 10, 0)
        with CaptureQueriesContext(connection) as twelve:
            self.client.get(self.manage)
        self.assertEqual(len(twelve), len(four))
