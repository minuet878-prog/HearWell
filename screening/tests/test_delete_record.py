"""#797 (spec #794, the #795 mockup as the owner picked it): the owner deletes one questionnaire
record from its result page, after a confirm page; it goes for good with its answers."""

import re
from datetime import datetime
from io import StringIO

from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from screening.models import Answer, Submission
from screening.questionnaires import hhie_s
from screening.tests.helpers import consented_user, submission_with_answers

MILD = (4, 4, 2, 0, 0, 0, 0, 0, 0, 2)  # 12 points: 輕到中度


def text(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).strip()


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

    def record(self, *moment, scores=MILD, code=hhie_s.CODE):
        return taken(
            submission_with_answers(self.user, code, scores, wearing_hearing_aid=False), *moment
        )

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
        self.assertContains(response, "已刪除 2026/11/28 的「聽力對生活的影響（HHIE-S）」紀錄。")

    def test_same_day_record_shows_time_and_goes_back_to_its_tab(self):
        self.record(2026, 11, 28, 9, 30)
        record = self.record(2026, 11, 28, 14, 5)
        url = reverse("submission_delete", args=[record.id])

        self.assertEqual(
            title(self.client.get(url)), "確定要刪除 2026/11/28 14:05 的「聽力對生活的影響」紀錄嗎？"
        )
        response = self.client.post(url, follow=True)
        self.assertRedirects(response, f"{reverse('my_hearing')}?questionnaire={hhie_s.CODE}")
        self.assertContains(
            response, "已刪除 2026/11/28 14:05 的「聽力對生活的影響（HHIE-S）」紀錄。"
        )
