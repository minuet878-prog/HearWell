"""#833 (spec #829, the mockup-records-manage-page as the owner picked it: 一 A, 二 B and its
入口 column): the 管理紀錄 page's 聽力圖 group on top, the audiogram list's 聽力圖 heading with
管理, and the audiogram confirm page's way back with from=manage."""

import re
from datetime import date
from io import StringIO

from django.core.management import call_command
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from screening.models import Audiogram, AudiogramPoint, AudiogramSource, NormGroup
from screening.questionnaires import hhie_s, ioi_ha
from screening.tests import test_delete_record, test_records_manage
from screening.tests.helpers import consented_user, submission_with_answers

MILD = test_delete_record.MILD
main = test_delete_record.main
text = test_delete_record.text
title = test_delete_record.title
taken = test_delete_record.taken
strips = test_records_manage.strips
groups = test_records_manage.groups
cancel = test_records_manage.cancel
MANAGE = test_records_manage.MANAGE
GROUP = f"{MANAGE}#manage-audiograms"
# Spec user story 12: the 管理紀錄 page as opened from the audiogram list's 管理.
FROM_AUDIOGRAMS = f"{MANAGE}?from=audiograms"


def done(page):
    """Where the 管理紀錄 page's 「完成，回我的紀錄」 goes."""
    return re.search(r'href="([^"]+)" data-return-link>完成，回我的紀錄</a>', page).group(1)


class RecordsManageAudiogramTests(TestCase):
    fixtures = ("questions_fixture.json",)

    @classmethod
    def setUpTestData(cls):
        call_command("seed_questionnaires", stdout=StringIO())

    def setUp(self):
        self.user = consented_user(username="owner", password="pw-12345678")
        self.client.force_login(self.user)

    def audiogram(self, tested_on, right=40, left=50, user=None, **fields):
        """An audiogram with the four air frequencies of each ear at one level."""
        audiogram = Audiogram.objects.create(user=user or self.user, tested_on=tested_on, **fields)
        AudiogramPoint.objects.bulk_create(
            AudiogramPoint(
                audiogram=audiogram, ear=ear, conduction="air", frequency=frequency, db=db
            )
            for ear, db in (("right", right), ("left", left))
            for frequency in (500, 1000, 2000, 4000)
        )
        return audiogram

    def hhie(self, *moment, user=None):
        return taken(submission_with_answers(user or self.user, hhie_s.CODE, MILD), *moment)

    def delete_url(self, audiogram, origin="manage"):
        url = reverse("audiogram_delete", args=[audiogram.id])
        return f"{url}?from={origin}" if origin else url

    def cards(self, page):
        return re.findall(r'<div class="manage-card">(.*?)</div>', page, re.S)

    # Spec acceptance 2

    def test_audiogram_list_has_a_heading_with_manage_only_with_audiograms(self):
        response = self.client.get(reverse("audiogram_list"))
        self.assertNotIn("records-head", main(response))
        self.assertNotIn(MANAGE, main(response))

        self.audiogram(date(2026, 10, 5))
        page = main(self.client.get(reverse("audiogram_list")))
        head = re.search(r'<div class="records-head">(.*?)</div>', page, re.S).group(1)
        self.assertIn('<h2 id="records-title" class="h4">聽力圖</h2>', head)
        # Spec user story 12: from=audiograms, so the 管理紀錄 page's 完成 comes back here.
        self.assertIn(f'<a class="inline-link" href="{MANAGE}?from=audiograms">管理</a>', head)
        # Above the list.
        self.assertLess(page.index("records-head"), page.index("audiogram-card"))

    # Spec acceptance 3, 4

    def test_audiogram_group_on_top_with_its_count_rows_not_links_newest_first(self):
        older = self.audiogram(date(2025, 9, 12), right=20, left=40)
        newer = self.audiogram(date(2026, 10, 5), source=AudiogramSource.SELF_TEST)
        self.hhie(2026, 11, 28, 10, 0)
        page = main(self.client.get(MANAGE))
        self.assertEqual(
            groups(page),
            [
                ("manage-audiograms", "聽力圖 2 張"),
                ("manage-hhie-s", "聽力對生活的影響（HHIE-S） 1 筆"),
            ],
        )
        for audiogram in (older, newer):
            self.assertNotIn(reverse("audiogram_detail", args=[audiogram.id]) + '"', page)
        cards = self.cards(page)
        self.assertEqual(
            [text(card).split(" 刪除這筆")[0] for card in cards[:2]],
            ["2026/10/05 自我測試 右耳： 輕度 左耳： 中度", "2025/09/12 右耳： 正常 左耳： 輕度"],
        )
        for card in cards[:2]:
            self.assertIn('class="audiogram-thumbnail"', card)
        # The self test's grey tag, as on the audiogram list; the exam has none.
        self.assertIn('<span class="source-tag">自我測試</span>', cards[0])
        self.assertNotIn("source-tag", cards[1])

    def test_more_than_three_audiograms_are_all_unfolded(self):
        audiograms = [self.audiogram(date(2026, month, 1)) for month in range(1, 6)]
        page = main(self.client.get(MANAGE))
        self.assertEqual(groups(page), [("manage-audiograms", "聽力圖 5 張")])
        # All five as strips, newest first, none under a fold as on the audiogram list.
        self.assertEqual(
            [href for href, _ in strips(page)],
            [self.delete_url(audiogram) for audiogram in reversed(audiograms)],
        )
        self.assertNotIn("<details", page)
        self.assertNotIn("看以前的", page)

    def test_no_audiogram_group_without_audiograms(self):
        self.hhie(2026, 11, 28, 10, 0)
        page = main(self.client.get(MANAGE))
        self.assertNotIn("manage-audiograms", page)
        self.assertNotIn("聽力圖", page)

    def test_with_only_audiograms_the_manage_page_opens(self):
        self.audiogram(date(2026, 10, 5))
        response = self.client.get(MANAGE)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(groups(main(response)), [("manage-audiograms", "聽力圖 1 張")])

    # Spec acceptance 5

    def test_each_audiogram_has_a_delete_strip_naming_its_date(self):
        newer = self.audiogram(date(2026, 10, 5))
        older = self.audiogram(date(2025, 9, 12))
        self.assertEqual(
            strips(main(self.client.get(MANAGE))),
            [
                (self.delete_url(newer), "刪除這筆 2026/10/05 的聽力圖"),
                (self.delete_url(older), "刪除這筆 2025/09/12 的聽力圖"),
            ],
        )

    # Spec acceptance 9

    def test_from_manage_cancel_and_delete_come_back_to_the_audiogram_group(self):
        kept = self.audiogram(date(2026, 10, 5))
        gone = self.audiogram(date(2025, 9, 12))

        self.assertEqual(cancel(self.client.get(self.delete_url(gone))), GROUP)
        self.assertTrue(Audiogram.objects.filter(pk=gone.pk).exists())

        response = self.client.post(self.delete_url(gone))
        self.assertRedirects(response, GROUP, fetch_redirect_response=False)
        self.assertFalse(Audiogram.objects.filter(pk=gone.pk).exists())
        self.assertFalse(AudiogramPoint.objects.filter(audiogram_id=gone.pk).exists())
        response = self.client.get(MANAGE)
        done = re.search(
            r'<div class="system-message system-message-success"[^>]*>(.*?)</div>',
            response.content.decode(),
            re.S,
        )
        self.assertIn("已刪除 2025/09/12 的聽力圖。", text(done.group(1)))
        self.assertEqual([href for href, _ in strips(main(response))], [self.delete_url(kept)])

    # Spec acceptance 10

    def test_the_last_audiogram_goes_to_the_top_and_the_last_of_all_to_records(self):
        audiogram = self.audiogram(date(2026, 10, 5))
        hhie = self.hhie(2026, 11, 28, 10, 0)

        response = self.client.post(self.delete_url(audiogram), follow=True)
        self.assertEqual(response.redirect_chain, [(MANAGE, 302)])
        self.assertContains(response, "已刪除 2026/10/05 的聽力圖。")
        self.assertEqual(
            groups(main(response)), [("manage-hhie-s", "聽力對生活的影響（HHIE-S） 1 筆")]
        )

        hhie_delete = f"{reverse('submission_delete', args=[hhie.id])}?from=manage"
        self.client.post(hhie_delete)
        audiogram = self.audiogram(date(2026, 10, 6))
        response = self.client.post(self.delete_url(audiogram), follow=True)
        self.assertRedirects(response, reverse("my_hearing"))
        self.assertContains(response, "已刪除 2026/10/06 的聽力圖。")
        self.assertContains(response, "還沒有紀錄")

    # Spec acceptance 11

    def test_from_the_audiogram_page_cancel_and_delete_are_as_before(self):
        audiogram = self.audiogram(date(2026, 10, 5))
        url = self.delete_url(audiogram, origin=None)
        self.assertEqual(
            cancel(self.client.get(url)), reverse("audiogram_detail", args=[audiogram.id])
        )
        self.assertRedirects(
            self.client.post(url), reverse("audiogram_list"), fetch_redirect_response=False
        )

    # Spec acceptance 12

    def test_an_unknown_from_is_the_default_and_never_another_site(self):
        for origin in ("records", "MANAGE", "https://evil.example/", "//evil.example", ""):
            with self.subTest(origin):
                audiogram = self.audiogram(date(2026, 10, 5))
                url = f"{reverse('audiogram_delete', args=[audiogram.id])}?from={origin}"
                self.assertEqual(
                    cancel(self.client.get(url)),
                    reverse("audiogram_detail", args=[audiogram.id]),
                )
                self.assertRedirects(
                    self.client.post(url), reverse("audiogram_list"), fetch_redirect_response=False
                )

    def test_an_audiogram_confirm_page_takes_no_from_blocked(self):
        # Spec: only the values it lists; from=blocked belongs to a questionnaire record's.
        audiogram = self.audiogram(date(2026, 10, 5))
        hhie = self.hhie(2026, 11, 28, 10, 0)
        for query in (
            f"from=blocked&record={hhie.id}",
            f"from=blocked&record={hhie.id}&back=manage",
        ):
            with self.subTest(query):
                url = f"{reverse('audiogram_delete', args=[audiogram.id])}?{query}"
                self.assertEqual(
                    cancel(self.client.get(url)),
                    reverse("audiogram_detail", args=[audiogram.id]),
                )
        self.assertRedirects(
            self.client.post(url), reverse("audiogram_list"), fetch_redirect_response=False
        )

    # Spec user story 12

    def test_done_goes_back_to_the_side_the_manage_page_was_opened_from(self):
        self.audiogram(date(2026, 10, 5))
        self.assertEqual(done(main(self.client.get(FROM_AUDIOGRAMS))), reverse("audiogram_list"))
        for url in (MANAGE, f"{MANAGE}?from=records", f"{MANAGE}?from=//evil.example"):
            with self.subTest(url):
                self.assertEqual(done(main(self.client.get(url))), reverse("my_hearing"))

    def test_from_the_audiogram_side_deleting_and_cancel_keep_that_side(self):
        kept = self.audiogram(date(2026, 10, 5))
        gone = self.audiogram(date(2025, 9, 12))
        self.hhie(2026, 11, 28, 10, 0)
        hhie = self.hhie(2026, 11, 29, 10, 0)  # the newest, so the group's first
        page = main(self.client.get(FROM_AUDIOGRAMS))
        self.assertEqual(
            [href for href, _ in strips(page)][:3],
            [
                self.delete_url(kept, "manage-audiograms"),
                self.delete_url(gone, "manage-audiograms"),
                f"{reverse('submission_delete', args=[hhie.id])}?from=manage-audiograms",
            ],
        )
        group = f"{FROM_AUDIOGRAMS}#manage-audiograms"
        url = self.delete_url(gone, "manage-audiograms")
        self.assertEqual(cancel(self.client.get(url)), group)
        response = self.client.post(url, follow=True)
        self.assertEqual(response.redirect_chain, [(group, 302)])
        self.assertEqual(done(main(response)), reverse("audiogram_list"))

        hhie_url = f"{reverse('submission_delete', args=[hhie.id])}?from=manage-audiograms"
        hhie_group = f"{FROM_AUDIOGRAMS}#manage-hhie-s"
        self.assertEqual(cancel(self.client.get(hhie_url)), hhie_group)
        self.assertRedirects(self.client.post(hhie_url), hhie_group, fetch_redirect_response=False)

    def test_from_the_audiogram_side_the_blocked_page_keeps_that_side(self):
        basis = submission_with_answers(self.user, hhie_s.CODE, MILD, wearing_hearing_aid=False)
        basis = taken(basis, 2026, 5, 20, 10, 0)
        ioi = submission_with_answers(
            self.user, ioi_ha.CODE, (3,) * 7, norm_group=NormGroup.MILD_MODERATE, norm_basis=basis
        )
        ioi = taken(ioi, 2026, 11, 2, 9, 0)
        blocked = f"{reverse('submission_delete', args=[basis.id])}?from=manage-audiograms"
        response = self.client.get(blocked)
        self.assertEqual(title(response), "這筆紀錄現在還不能刪除")
        self.assertEqual(cancel(response), f"{FROM_AUDIOGRAMS}#manage-hhie-s")
        ioi_url = (
            f"{reverse('submission_delete', args=[ioi.id])}"
            f"?from=blocked&record={basis.id}&back=manage-audiograms"
        )
        self.assertEqual([href for href, _ in strips(main(response))], [ioi_url])
        self.assertEqual(cancel(self.client.get(ioi_url)), blocked)
        self.assertRedirects(self.client.post(ioi_url), blocked, fetch_redirect_response=False)

    # Spec acceptance 20

    def test_only_the_owners_audiograms(self):
        someone = consented_user(username="someone")
        theirs = self.audiogram(date(2026, 9, 1), user=someone)
        # Only someone else's audiogram: nothing of the owner's, so back to 我的紀錄.
        self.assertRedirects(
            self.client.get(MANAGE), reverse("my_hearing"), fetch_redirect_response=False
        )
        mine = self.audiogram(date(2026, 10, 5))
        page = main(self.client.get(MANAGE))
        self.assertEqual([href for href, _ in strips(page)], [self.delete_url(mine)])
        self.assertEqual(groups(page), [("manage-audiograms", "聽力圖 1 張")])
        for method in ("get", "post"):
            response = getattr(self.client, method)(self.delete_url(theirs))
            self.assertEqual(response.status_code, 404)
        self.assertTrue(Audiogram.objects.filter(pk=theirs.pk).exists())

    # CODING_STANDARDS 15

    def test_as_many_queries_for_two_audiograms_as_for_more(self):
        self.audiogram(date(2026, 10, 5))
        self.audiogram(date(2026, 10, 6))
        with CaptureQueriesContext(connection) as two:
            self.client.get(MANAGE)
        for day in range(1, 9):
            self.audiogram(date(2024, 1, day))
        with CaptureQueriesContext(connection) as more:
            self.client.get(MANAGE)
        self.assertEqual(len(more), len(two))
