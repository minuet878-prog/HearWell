"""#832 (spec #829 acceptance 13-14, the records manage page mockup part 3): the audiogram's
delete confirm page looks like the questionnaire record's, and the confirm pages' titles are
centred."""

import re
from datetime import date
from io import StringIO

from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from screening.models import Audiogram, AudiogramPoint, NormGroup
from screening.questionnaires import hhie_s, ioi_ha
from screening.tests.helpers import consented_user, read_site_css, submission_with_answers

MILD = (4, 4, 2, 0, 0, 0, 0, 0, 0, 2)
CONFIRM = '<div class="narrow-form delete-confirm">'


def text(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).strip()


def main(response):
    page = response.content.decode()
    return page[page.index("<main") : page.index("</main>")]


class AudiogramConfirmPageTests(TestCase):
    def setUp(self):
        self.user = consented_user(username="owner")
        self.client.force_login(self.user)
        self.audiogram = Audiogram.objects.create(user=self.user, tested_on=date(2026, 10, 5))
        AudiogramPoint.objects.bulk_create(
            AudiogramPoint(
                audiogram=self.audiogram, ear="right", conduction="air", frequency=f, db=db
            )
            for f, db in zip((500, 1000, 2000, 4000), (30, 35, 40, 40), strict=True)
        )
        self.url = reverse("audiogram_delete", args=[self.audiogram.id])

    # Acceptance 13
    def test_looks_like_the_record_confirm_page(self):
        page = main(self.client.get(self.url))
        # Narrowed as the questionnaire record's confirm page, with no lead over the title and
        # no line about undoing.
        self.assertIn(CONFIRM, page)
        self.assertNotIn("bird-lead", page)
        self.assertNotIn("刪除之前，請再確認一次。", page)
        self.assertNotIn("無法復原", page)
        # The grey card: 聽力圖 and its date, the thumbnail, each ear's level.
        card = page[page.index('<div class="record-card">') : page.index("<form")]
        self.assertIn('<p class="mb-2"><strong>聽力圖　2026/10/05</strong></p>', card)
        self.assertIn('<svg class="audiogram-thumbnail"', card)
        badge = r'\s*<span class="level-badge level-badge-{}">{}</span>'
        self.assertRegex(card, "右耳：" + badge.format("mild_to_moderate", "輕度"))
        self.assertRegex(card, "左耳：" + badge.format("unknown", "資料不足"))
        # 確定刪除 in red, 取消 in a blue frame, centred under the card.
        form = page[page.index("<form") : page.index("</form>")]
        self.assertIn('<form method="post" class="flex flex-wrap justify-center gap-4 mt-6">', form)
        self.assertIn('<button type="submit" class="btn btn-danger btn-lg">確定刪除</button>', form)
        self.assertRegex(form, r'<a class="btn btn-outline-primary btn-lg" href="[^"]+">取消</a>')

    # The cancel link and where a delete goes are as before (#831 owns any change to them).
    def test_cancel_and_delete_go_where_they_did(self):
        page = main(self.client.get(self.url))
        detail = reverse("audiogram_detail", args=[self.audiogram.id])
        self.assertIn(f'href="{detail}">取消</a>', page)
        response = self.client.post(self.url)
        self.assertRedirects(response, reverse("audiogram_list"))
        self.assertFalse(Audiogram.objects.filter(pk=self.audiogram.pk).exists())


class CentredTitleTests(TestCase):
    """Acceptance 14: the three confirm pages' titles are centred (site.css centres the title
    inside .delete-confirm); the site's other bird titles are not."""

    fixtures = ("questions_fixture.json",)

    @classmethod
    def setUpTestData(cls):
        call_command("seed_questionnaires", stdout=StringIO())

    def setUp(self):
        self.user = consented_user(username="owner")
        self.client.force_login(self.user)

    def assert_centred(self, url, title):
        page = main(self.client.get(url))
        self.assertIn(CONFIRM, page)
        inside = page[page.index(CONFIRM) :]
        found = re.search(r'<h1 class="bird-title"[^>]*>(.*?)</h1>', inside, re.S)
        self.assertEqual(re.sub(r"<[^>]+>", "", found.group(1)), title)

    def test_the_three_confirm_pages_title_sits_inside_the_centring_box(self):
        audiogram = Audiogram.objects.create(user=self.user, tested_on=date(2026, 10, 5))
        record = submission_with_answers(self.user, hhie_s.CODE, MILD, wearing_hearing_aid=False)
        with self.subTest(page="audiogram"):
            self.assert_centred(
                reverse("audiogram_delete", args=[audiogram.id]),
                "確定要刪除 2026/10/05 的聽力圖嗎？",
            )
        with self.subTest(page="record"):
            page = main(self.client.get(reverse("submission_delete", args=[record.id])))
            self.assertIn(CONFIRM, page)
            self.assertRegex(page[page.index(CONFIRM) :], r'<h1 class="bird-title"[^>]*>確定要刪除')
        with self.subTest(page="blocked"):
            submission_with_answers(
                self.user,
                ioi_ha.CODE,
                (3,) * 7,
                norm_group=NormGroup.MILD_MODERATE,
                norm_basis=record,
            )
            self.assert_centred(
                reverse("submission_delete", args=[record.id]), "這筆紀錄現在還不能刪除"
            )

    def test_site_css_centres_only_the_confirm_pages_titles(self):
        css = read_site_css()
        rule = re.search(r"\.delete-confirm \.bird-title \{([^}]*)\}", css)
        self.assertIsNotNone(rule)
        self.assertIn("text-align: center", rule.group(1))
        # The site's bird title stays as it was.
        site = re.search(r"^\s*\.bird-title \{([^}]*)\}", css, re.M).group(1)
        self.assertNotIn("text-align", site)
