"""#834 (spec #829 acceptance 15-18, the mockup-records-manage-page's 四 A): on 「這筆紀錄現在還不能
刪除」, each IOI-HA that takes the record as its norm basis is a 管理紀錄 card with 「刪除這筆」;
its confirm page comes back here, and once none is left this is the usual confirm page."""

import re
from io import StringIO

from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from screening.models import Answer, NormGroup, Questionnaire, Submission
from screening.questionnaires import hhie_s, ioi_ha
from screening.tests import test_delete_record, test_records_manage
from screening.tests.helpers import consented_user, submission_with_answers

MILD = test_delete_record.MILD
main = test_delete_record.main
text = test_delete_record.text
title = test_delete_record.title
taken = test_delete_record.taken
strips = test_records_manage.strips
cancel = test_records_manage.cancel

BLOCKED = "這筆紀錄現在還不能刪除"
MANAGE = "/my_hearing/manage"


def cards(page):
    """Each card's words (its 刪除這筆 strip left out) and the strip's (href, name)."""
    found = re.findall(
        r'<div class="manage-card">\s*<p class="manage-card-body">(.*?)</p>\s*'
        r'(<a class="delete-strip".*?</a>)\s*</div>',
        page,
        re.S,
    )
    return [(text(body), strips(strip)[0]) for body, strip in found]


class DeleteBlockedTests(TestCase):
    fixtures = ("questions_fixture.json",)

    @classmethod
    def setUpTestData(cls):
        call_command("seed_questionnaires", stdout=StringIO())

    def setUp(self):
        self.user = consented_user(username="owner", password="pw-12345678")
        self.client.force_login(self.user)
        # A norm basis is an unaided HHIE-S or HHIA-S (ADR 0002).
        self.basis = self.hhie(2026, 5, 20, 10, 0)

    def hhie(self, *moment, user=None):
        record = submission_with_answers(
            user or self.user, hhie_s.CODE, MILD, wearing_hearing_aid=False
        )
        return taken(record, *moment)

    def ioi(self, *moment, basis=None):
        record = submission_with_answers(
            self.user,
            ioi_ha.CODE,
            (3,) * 7,
            norm_group=NormGroup.MILD_MODERATE,
            norm_basis=basis or self.basis,
        )
        return taken(record, *moment)

    def delete_url(self, record, query=""):
        return f"{reverse('submission_delete', args=[record.id])}{query}"

    def from_blocked(self, record, back=None):
        query = f"?from=blocked&record={record.id}"
        return f"{query}&back={back}" if back else query

    # Acceptance 15

    def test_each_blocking_ioi_ha_is_a_card_with_a_delete_strip_and_cancel_goes_back(self):
        morning = self.ioi(2026, 11, 2, 9, 0)
        afternoon = self.ioi(2026, 11, 2, 14, 5)
        later = self.ioi(2026, 11, 30, 9, 0)
        for origin, back, gone_back_to in (
            ("", None, reverse("result", args=[self.basis.id])),
            ("?from=manage", "manage", f"{MANAGE}#manage-hhie-s"),
        ):
            with self.subTest(origin=origin):
                response = self.client.get(self.delete_url(self.basis, origin))
                self.assertEqual(title(response), BLOCKED)
                page = main(response)
                self.assertIn("<p>先刪掉下面這 3 筆，才能刪這筆。</p>", page)
                query = self.from_blocked(self.basis, back)
                self.assertEqual(
                    cards(page),
                    [
                        (
                            # As its row on 我的紀錄 (the owner, 2026-12-02): the name once.
                            f"{when} IOI-HA 常模組別：輕度至中度",
                            (
                                self.delete_url(record, query),
                                f"刪除這筆 {when} 的「助聽器使用成效（IOI-HA）」紀錄",
                            ),
                        )
                        for record, when in (
                            (morning, "2026/11/02 09:00"),
                            (afternoon, "2026/11/02 14:05"),
                            (later, "2026/11/30"),
                        )
                    ],
                )
                # No delete of this record, only 取消 back where it was opened from.
                self.assertNotIn("確定刪除", page)
                self.assertNotIn("<form", page)
                self.assertEqual(cancel(response), gone_back_to)

    # Acceptance 16

    def test_the_ioi_ha_confirm_page_comes_back_to_the_blocked_page_with_its_origin(self):
        first = self.ioi(2026, 11, 2, 9, 0)
        second = self.ioi(2026, 11, 30, 9, 0)
        for back, blocked in (
            (None, self.delete_url(self.basis)),
            ("manage", self.delete_url(self.basis, "?from=manage")),
        ):
            with self.subTest(back=back):
                url = self.delete_url(first, self.from_blocked(self.basis, back))
                response = self.client.get(url)
                self.assertContains(response, "確定刪除")
                self.assertEqual(cancel(response), blocked)
                self.assertTrue(Submission.objects.filter(pk=first.pk).exists())

        response = self.client.post(self.delete_url(first, self.from_blocked(self.basis, "manage")))
        blocked = self.delete_url(self.basis, "?from=manage")
        self.assertRedirects(response, blocked, fetch_redirect_response=False)
        self.assertFalse(Submission.objects.filter(pk=first.pk).exists())
        response = self.client.get(blocked)
        self.assertContains(response, "已刪除 2026/11/02 的「助聽器使用成效（IOI-HA）」紀錄。")
        self.assertEqual(title(response), BLOCKED)
        self.assertEqual(
            [strip for _, strip in cards(main(response))],
            [
                (
                    self.delete_url(second, self.from_blocked(self.basis, "manage")),
                    "刪除這筆 2026/11/30 的「助聽器使用成效（IOI-HA）」紀錄",
                )
            ],
        )
        self.assertEqual(cancel(response), f"{MANAGE}#manage-hhie-s")

    # Acceptance 17

    def test_with_none_left_it_is_the_usual_confirm_page_and_goes_back_where_it_was_opened(self):
        kept = self.hhie(2026, 11, 28, 10, 0)
        for back, deleted_to in (
            ("manage", f"{MANAGE}#manage-hhie-s"),
            (None, f"{reverse('my_hearing')}?questionnaire={hhie_s.CODE}"),
        ):
            with self.subTest(back=back):
                basis = self.hhie(2026, 6, 1, 10, 0)  # setUp's basis is on 2026/05/20
                ioi = self.ioi(2026, 11, 2, 9, 0, basis=basis)
                origin = "?from=manage" if back else ""
                blocked = self.delete_url(basis, origin)
                response = self.client.post(self.delete_url(ioi, self.from_blocked(basis, back)))
                self.assertRedirects(response, blocked, fetch_redirect_response=False)

                response = self.client.get(blocked)
                self.assertEqual(
                    title(response), "確定要刪除 2026/06/01 的「聽力對生活的影響」紀錄嗎？"
                )
                self.assertContains(
                    response,
                    '<button type="submit" class="btn btn-danger btn-lg">確定刪除</button>',
                )
                self.assertEqual(cards(main(response)), [])
                response = self.client.post(blocked)
                self.assertRedirects(response, deleted_to, fetch_redirect_response=False)
                self.assertFalse(Submission.objects.filter(pk=basis.pk).exists())
                self.assertFalse(Answer.objects.filter(submission_id=basis.pk).exists())
        self.assertTrue(Submission.objects.filter(pk=kept.pk).exists())

    # Acceptance 12 for the new from=blocked

    def test_a_record_not_the_users_own_offered_one_is_the_default(self):
        ioi = self.ioi(2026, 11, 2, 9, 0)
        other = consented_user(username="other")
        theirs = self.hhie(2026, 5, 20, 10, 0, user=other)
        retired = Questionnaire.objects.create(code="retired-q", questionnaire_name="OLD")
        not_offered = Submission.objects.create(user=self.user, questionnaire=retired)
        result = reverse("result", args=[ioi.id])
        for query in (
            f"?from=blocked&record={theirs.id}",
            f"?from=blocked&record={not_offered.id}",
            "?from=blocked&record=999999",
            "?from=blocked&record=99999999999999999999999",
            "?from=blocked&record=",
            "?from=blocked&record=//evil.example",
            "?from=blocked&record=-1",
            "?from=blocked",
        ):
            with self.subTest(query):
                self.assertEqual(cancel(self.client.get(self.delete_url(ioi, query))), result)

        response = self.client.post(self.delete_url(ioi, f"?from=blocked&record={theirs.id}"))
        self.assertRedirects(response, reverse("my_hearing"), fetch_redirect_response=False)
        self.assertTrue(Submission.objects.filter(pk=theirs.pk).exists())

    def test_back_other_than_manage_goes_to_the_blocked_page_as_opened_from_its_result(self):
        for back in ("blocked", "https://evil.example/", "//evil.example", "MANAGE"):
            with self.subTest(back):
                ioi = self.ioi(2026, 11, 2, 9, 0)
                query = f"{self.from_blocked(self.basis)}&back={back}"
                response = self.client.get(self.delete_url(ioi, query))
                self.assertEqual(cancel(response), self.delete_url(self.basis))
                # Deleting it goes to the same page (spec acceptance 12).
                response = self.client.post(self.delete_url(ioi, query))
                self.assertRedirects(
                    response, self.delete_url(self.basis), fetch_redirect_response=False
                )
