"""#831 (spec #829, the mockup-records-manage-page as the owner picked it: 一 A, 二 B): one
管理紀錄 page at /my_hearing/manage, questionnaire records grouped as 我的紀錄's tabs, each with a
「刪除這筆」 strip to its confirm page; from there, 取消 and deleting come back to its group."""

import re
from io import StringIO

from django.contrib.auth.views import redirect_to_login
from django.core.management import call_command
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from screening.models import Answer, NormGroup, Submission, User
from screening.questionnaires import hhie_s, ioi_ha, sadl, ssq12_tw
from screening.tests import test_delete_record
from screening.tests.helpers import consented_user, submission_with_answers

MILD = test_delete_record.MILD
main = test_delete_record.main
text = test_delete_record.text
title = test_delete_record.title
taken = test_delete_record.taken

HINT = "按「刪除」會先問您，確定後才刪。刪除後無法復原。"
MANAGE = "/my_hearing/manage"


def strips(page):
    """Each 「刪除這筆」 strip as (href, its accessible name)."""
    return [
        (href.replace("&amp;", "&"), text(name))
        for href, name in re.findall(
            r'<a class="delete-strip" href="([^"]+)">(.*?)</a>', page, re.S
        )
    ]


def cancel(response):
    """A delete confirm page's 取消 href."""
    return re.search(
        r'<a class="btn btn-outline-primary btn-lg" href="([^"]+)">取消</a>', main(response)
    ).group(1)


def groups(page):
    """Each group's heading as (its id, its words)."""
    return [
        (group_id, text(words))
        for group_id, words in re.findall(
            r'<h2 id="([^"]+)" class="manage-group-title">(.*?)</h2>', page, re.S
        )
    ]


class RecordsManageQuestionnaireTests(TestCase):
    fixtures = ("questions_fixture.json",)

    @classmethod
    def setUpTestData(cls):
        call_command("seed_questionnaires", stdout=StringIO())

    def setUp(self):
        self.user = consented_user(username="owner", password="pw-12345678")
        self.client.force_login(self.user)

    def hhie(self, *moment, user=None):
        return taken(submission_with_answers(user or self.user, hhie_s.CODE, MILD), *moment)

    def ioi(self, *moment):
        record = submission_with_answers(
            self.user, ioi_ha.CODE, (3,) * 7, norm_group=NormGroup.MILD_MODERATE
        )
        return taken(record, *moment)

    def sadl(self, *moment):
        record = submission_with_answers(self.user, sadl.CODE, (4,) * 15, wearing_hearing_aid=True)
        return taken(record, *moment)

    def delete_url(self, record, origin="manage"):
        url = reverse("submission_delete", args=[record.id])
        return f"{url}?from={origin}" if origin else url

    # Acceptance 1

    def test_history_manage_goes_to_the_manage_page_and_manage_mode_is_gone(self):
        self.hhie(2026, 11, 28, 10, 0)
        self.assertEqual(reverse("records_manage"), MANAGE)
        tab = f"{reverse('my_hearing')}?questionnaire={hhie_s.CODE}"
        for url in (tab, f"{tab}&manage=1"):
            with self.subTest(url):
                page = main(self.client.get(url))
                head = re.search(r'<div class="records-head">(.*?)</div>', page, re.S).group(1)
                # 管理 beside the 歷史 heading, in the same records-head.
                self.assertIn('<h2 id="records-title" class="h4">歷史</h2>', head)
                self.assertIn(f'<a class="inline-link" href="{MANAGE}">管理</a>', head)
                self.assertNotIn(">完成<", head)
                self.assertNotIn("先問您", page)
                self.assertNotIn("delete", page)

    # Acceptance 3

    def test_title_hint_and_a_group_per_questionnaire_with_records_in_tab_order(self):
        self.hhie(2026, 11, 28, 10, 0)
        self.hhie(2026, 5, 20, 10, 0)
        self.ioi(2026, 11, 2, 10, 0)
        response = self.client.get(MANAGE)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(title(response), "管理紀錄")
        page = main(response)
        self.assertIn(HINT, text(page))
        # No SSQ12-TW group: it has no records. HHIE-S before IOI-HA, as 我的紀錄's tabs.
        self.assertEqual(
            groups(page),
            [
                ("manage-hhie-s", "聽力對生活的影響（HHIE-S） 2 筆"),
                ("manage-ioi-ha", "助聽器使用成效（IOI-HA） 1 筆"),
            ],
        )
        self.assertNotIn("日常聆聽能力", page)

    # Acceptance 4

    def test_rows_are_not_links_newest_first_unfolded_with_time_on_shared_days(self):
        later = self.hhie(2026, 11, 28, 14, 5)
        earlier = self.hhie(2026, 11, 28, 9, 30)
        others = [self.hhie(2026, month, 1, 10, 0) for month in (9, 7, 5)]
        ioi = self.ioi(2026, 11, 28, 8, 0)  # same day as two HHIE-S, but another questionnaire
        page = main(self.client.get(MANAGE))
        for record in (later, earlier, *others, ioi):
            self.assertNotIn(reverse("result", args=[record.id]) + '"', page)
        self.assertNotIn("<details", page)
        self.assertNotIn("看以前的", page)
        cards = [
            text(card) for card in re.findall(r'<p class="manage-card-body">(.*?)</p>', page, re.S)
        ]
        self.assertEqual(
            cards,
            [
                "2026/11/28 14:05 總分：12 助聽器：未記錄 輕度到中度影響",
                "2026/11/28 09:30 總分：12 助聽器：未記錄 輕度到中度影響",
                "2026/09/01 總分：12 助聽器：未記錄 輕度到中度影響",
                "2026/07/01 總分：12 助聽器：未記錄 輕度到中度影響",
                "2026/05/01 總分：12 助聽器：未記錄 輕度到中度影響",
                "2026/11/28 IOI-HA 常模組別：輕度至中度",
            ],
        )

    # Acceptance 5

    def test_each_row_has_a_delete_strip_naming_its_date_and_kind(self):
        later = self.hhie(2026, 11, 28, 14, 5)
        earlier = self.hhie(2026, 11, 28, 9, 30)
        ioi = self.ioi(2026, 11, 2, 10, 0)
        self.assertEqual(
            strips(main(self.client.get(MANAGE))),
            [
                (
                    self.delete_url(later),
                    "刪除這筆 2026/11/28 14:05 的「聽力對生活的影響（HHIE-S）」紀錄",
                ),
                (
                    self.delete_url(earlier),
                    "刪除這筆 2026/11/28 09:30 的「聽力對生活的影響（HHIE-S）」紀錄",
                ),
                (self.delete_url(ioi), "刪除這筆 2026/11/02 的「助聽器使用成效（IOI-HA）」紀錄"),
            ],
        )

    # Acceptance 6

    def test_done_goes_back_to_records(self):
        self.hhie(2026, 11, 28, 10, 0)
        page = main(self.client.get(MANAGE))
        self.assertIn(
            f'<a class="btn btn-outline-primary btn-lg w-full" href="{reverse("my_hearing")}">'
            "完成，回我的紀錄</a>",
            page,
        )
        self.assertLess(page.index(HINT.split("。")[0]), page.index("完成，回我的紀錄"))
        self.assertLess(page.rindex("delete-strip"), page.index("完成，回我的紀錄"))

    # Acceptance 7

    def test_with_no_records_goes_to_records(self):
        response = self.client.get(MANAGE, follow=True)
        self.assertRedirects(response, reverse("my_hearing"))
        self.assertContains(response, "還沒有紀錄")

    # Acceptance 8

    def test_from_manage_cancel_and_delete_come_back_to_its_group(self):
        kept = self.hhie(2026, 11, 28, 10, 0)
        record = self.hhie(2026, 5, 20, 10, 0)
        self.ioi(2026, 11, 2, 10, 0)
        back = f"{MANAGE}#manage-hhie-s"

        self.assertEqual(cancel(self.client.get(self.delete_url(record))), back)
        self.assertTrue(Submission.objects.filter(pk=record.pk).exists())

        response = self.client.post(self.delete_url(record))
        self.assertRedirects(response, back, fetch_redirect_response=False)
        response = self.client.get(MANAGE)
        self.assertFalse(Submission.objects.filter(pk=record.pk).exists())
        self.assertFalse(Answer.objects.filter(submission_id=record.pk).exists())
        done = re.search(
            r'<div class="system-message system-message-success"[^>]*>(.*?)</div>',
            response.content.decode(),
            re.S,
        )
        self.assertIn(
            "已刪除 2026/05/20 的「聽力對生活的影響（HHIE-S）」紀錄。", text(done.group(1))
        )
        self.assertEqual([href for href, _ in strips(main(response))][:1], [self.delete_url(kept)])

    # Acceptance 10

    def test_the_last_of_a_group_goes_to_the_top_and_the_last_of_all_to_records(self):
        hhie = self.hhie(2026, 11, 28, 10, 0)
        ioi = self.ioi(2026, 11, 2, 10, 0)

        response = self.client.post(self.delete_url(hhie), follow=True)
        self.assertRedirects(response, MANAGE)
        self.assertEqual(response.redirect_chain[0][0], MANAGE)
        self.assertContains(response, "已刪除 2026/11/28 的「聽力對生活的影響（HHIE-S）」紀錄。")
        self.assertEqual(
            groups(main(response)), [("manage-ioi-ha", "助聽器使用成效（IOI-HA） 1 筆")]
        )

        response = self.client.post(self.delete_url(ioi), follow=True)
        self.assertRedirects(response, reverse("my_hearing"))
        self.assertContains(response, "已刪除 2026/11/02 的「助聽器使用成效（IOI-HA）」紀錄。")
        self.assertContains(response, "還沒有紀錄")

    def test_from_manage_a_norm_basis_record_is_still_blocked(self):
        # Spec #829 acceptance 18: the delete rules stay as #794's.
        basis = self.hhie(2026, 11, 28, 10, 0)
        record = submission_with_answers(
            self.user, ioi_ha.CODE, (3,) * 7, norm_group=NormGroup.MILD_MODERATE, norm_basis=basis
        )
        ioi = taken(record, 2026, 12, 1, 9, 0)
        url = self.delete_url(basis)
        for response in (self.client.get(url), self.client.post(url)):
            self.assertEqual(response.status_code, 200)
            self.assertEqual(title(response), "這筆紀錄現在還不能刪除")
            self.assertIn(reverse("submission_delete", args=[ioi.id]) + "?", main(response))
            self.assertNotIn("<form", main(response))
        self.assertEqual(Answer.objects.filter(submission=basis).count(), 10)

    # Acceptance 11

    def test_from_the_result_page_cancel_and_delete_are_as_before(self):
        kept = self.hhie(2026, 11, 28, 10, 0)
        record = self.hhie(2026, 5, 20, 10, 0)
        self.assertEqual(
            cancel(self.client.get(self.delete_url(record, origin=None))),
            reverse("result", args=[record.id]),
        )
        response = self.client.post(self.delete_url(record, origin=None))
        tab = f"{reverse('my_hearing')}?questionnaire={hhie_s.CODE}"
        self.assertRedirects(response, tab, fetch_redirect_response=False)
        response = self.client.post(self.delete_url(kept, origin=None))
        self.assertRedirects(response, reverse("my_hearing"), fetch_redirect_response=False)

    # Acceptance 12

    def test_an_unknown_from_is_the_default_and_never_another_site(self):
        self.hhie(2026, 11, 28, 10, 0)
        tab = f"{reverse('my_hearing')}?questionnaire={hhie_s.CODE}"
        for origin in ("records", "MANAGE", "https://evil.example/", "//evil.example", ""):
            with self.subTest(origin):
                record = self.hhie(2026, 5, 20, 10, 0)
                url = f"{reverse('submission_delete', args=[record.id])}?from={origin}"
                self.assertEqual(cancel(self.client.get(url)), reverse("result", args=[record.id]))
                response = self.client.post(url)
                self.assertRedirects(response, tab, fetch_redirect_response=False)

    # Acceptance 19

    def test_signed_out_goes_to_login(self):
        self.client.logout()
        self.assertRedirects(
            self.client.get(MANAGE), redirect_to_login(MANAGE).url, fetch_redirect_response=False
        )

    def test_without_the_latest_consent_goes_to_consent_first(self):
        user = User.objects.create_user(username="not_agreed")
        self.hhie(2026, 11, 28, 10, 0, user=user)
        self.client.force_login(user)
        consent = redirect_to_login(MANAGE, reverse("consent")).url
        self.assertRedirects(self.client.get(MANAGE), consent, fetch_redirect_response=False)

    def test_never_cached(self):
        self.hhie(2026, 11, 28, 10, 0)
        self.assertIn("no-store", self.client.get(MANAGE)["Cache-Control"])

    # Acceptance 20

    def test_only_the_owners_records(self):
        someone = consented_user(username="someone")
        theirs = self.hhie(2026, 10, 1, 10, 0, user=someone)
        taken(submission_with_answers(someone, ssq12_tw.CODE, (6,) * 12), 2026, 10, 2, 10, 0)
        # Only someone else's records: nothing of the owner's, so back to 我的紀錄.
        self.assertRedirects(
            self.client.get(MANAGE), reverse("my_hearing"), fetch_redirect_response=False
        )
        mine = self.hhie(2026, 11, 28, 10, 0)
        page = main(self.client.get(MANAGE))
        self.assertEqual([href for href, _ in strips(page)], [self.delete_url(mine)])
        self.assertEqual(groups(page), [("manage-hhie-s", "聽力對生活的影響（HHIE-S） 1 筆")])
        self.assertNotIn(f"/submission/{theirs.id}/", page)
        # Someone else's record from the manage page is still 404 and kept.
        for method in ("get", "post"):
            response = getattr(self.client, method)(self.delete_url(theirs))
            self.assertEqual(response.status_code, 404)
        self.assertTrue(Submission.objects.filter(pk=theirs.pk).exists())

    # CODING_STANDARDS 15

    def test_as_many_queries_for_two_records_as_for_more(self):
        self.hhie(2026, 11, 28, 10, 0)
        self.ioi(2026, 11, 2, 10, 0)
        # SADL: the only one whose score reads each answer (the answers' prefetch).
        self.sadl(2026, 11, 3, 10, 0)
        with CaptureQueriesContext(connection) as two:
            self.client.get(MANAGE)
        for day in range(1, 9):
            self.hhie(2024, 1, day, 10, 0)
            self.ioi(2024, 2, day, 10, 0)
            self.sadl(2024, 3, day, 10, 0)
        with CaptureQueriesContext(connection) as more:
            self.client.get(MANAGE)
        self.assertEqual(len(more), len(two))
