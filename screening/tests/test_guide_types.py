import re
from pathlib import Path

from django.conf import settings
from django.test import TestCase
from django.urls import reverse

from screening.tests import test_guide

# Wording finalised in #220 (D2–D18a), shortened in the guide chapters tidy-up (2026-10-23, the
# owner's request): the limits as rows of numbers, each level's features folded away. RIC and
# 擴音器 renamed on 2026-10-27 (the owner's request). #467 (H1 + H2): the parts titled as
# questions, read after the key cards.
SENTENCES = (
    "適合哪一種外型，要看聽損程度、耳朵形狀和手的靈活度，請和聽力師討論。",
    "有哪幾種外型？",
    "耳掛型",
    "掛在耳朵後面，機體比較大、好操作，可以接耳塞或客製耳模。適合輕度到極重度。",
    # The owner's canvas of 2026-12-22, from here to the levels' table and the search.
    "RIC（迷你耳掛型）",
    "機體小、掛在耳後，喇叭放進耳道，戴起來比較不悶。適合輕到重度。",
    "耳內型",
    "依耳朵形狀訂製。適合輕到重度。"
    "更小的有耳道型（適合輕到中重度）和深耳道型（最不明顯，適合輕度到中度）。",
    "文中的程度對應聽力圖的程度。",
    "擴音器、輔聽器可以代替助聽器嗎？",
    # #467 (H2): the answer in sight, the rest behind 看更多.
    "擴音器、輔聽器一般不是醫療器材，依法不能宣稱改善聽損。",
    "助聽器是醫療器材，要有衛生福利部的醫療器材許可證，由有醫療器材販賣許可的業者販售。",
    "買之前需確認是不是有許可證的助聽器。",
    "補助分哪幾級？",
    "簡易型，每只最多補助 2,000 元",
    "中階型，每只最多補助 10,000 元",
    "進階型，每只最多補助 20,000 元",
    "雙對側傳聲型，每組最多補助 30,000 元",
    "各等級有哪些功能",
    "功能 簡易型 中階型 進階型",
    "訊號處理 類比或數位 數位 數位",
    "雙對側傳聲型：兩件一組",
    "好的那一耳 進階型助聽器",
    "另一耳 無線收音麥克風",
    "實際售價依等級與店家差異很大，買之前請店家提供報價單與保固內容。",
    "要去哪裡買？",
    "在有醫療器材販賣業許可的聽力所或醫院買。",
    "保固書上要有醫療器材許可證字號，核銷補助時會用到。",
    "想確認是不是合法上市的助聽器",
    "到食藥署「西藥、醫療器材及化粧品許可證暨相關資料查詢」網站，輸入其中一項查詢：",
    "許可證字號 中文品名 廠商名稱",
    "到食藥署網站查詢",
)
FDA_SEARCH = "https://lmspiq.fda.gov.tw/web/MDPIQ/MDPIQ1000"
# research.md §2 (subsidy table), §5 (Medical Devices Act), §6 (the SFAA leaflet).
SOURCES = (
    (
        "助聽器 構造／種類／功能",
        "https://hearingcare.psa.org.tw/documents/助聽器%20構造_種類_功能.pdf",
    ),
    (
        "身心障礙者輔具費用補助基準表",
        "https://law.moj.gov.tw/LawClass/LawGetFile.ashx?FileId=0000326887&amp;lan=C",
    ),
    ("醫療器材管理法", "https://law.moj.gov.tw/LawClass/LawAll.aspx?PCODE=L0030106"),
)


def flat_text(response):
    """The visible text with all whitespace removed, so a link inside a sentence still matches."""
    return "".join(test_guide.text_of(response).split())


class TypesAndPricesChapterTests(TestCase):
    """#224: the hearing aid types and prices chapter."""

    def setUp(self):
        self.url = reverse("guide_chapter", args=["types-and-prices"])

    def test_logged_out_visitor_reads_the_finalised_sentences_in_order(self):
        with self.assertNumQueries(0):
            response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "<title>助聽器是不是都很貴？種類、價格與補助上限")
        self.assertContains(response, '<h1 class="bird-title">助聽器的種類與價格</h1>')
        text = "".join(test_guide.article_text(response).split())
        positions = [text.index("".join(sentence.split())) for sentence in SENTENCES]
        self.assertEqual(positions, sorted(positions))

    # Every level's cell says 有 or 沒有列出 in words, not only a tick or a dash. What each level
    # has is the subsidy table's (research.md §2): 進階型 is 中階型 plus the last two.
    def test_the_levels_table_says_what_each_level_has(self):
        content = self.client.get(self.url).content.decode()
        body = content[content.index("<tbody>") : content.index("</tbody>")]
        rows = {}
        for row in re.findall(r"<tr>(.*?)</tr>", body, re.S):
            name = re.sub(r"<[^>]+>", "", re.search(r"<th.*?</th>", row, re.S).group()).strip()
            cells = re.findall(r"<td>(.*?)</td>", row, re.S)
            rows[name] = [re.sub(r"<[^>]+>|\s|—", "", cell) for cell in cells]
        no, yes = "沒有列出", "有"
        self.assertEqual(
            rows,
            {
                "訊號處理": ["類比或數位", "數位", "數位"],
                "6 個以上壓縮頻道": [no, yes, yes],
                "多個程式": [no, yes, yes],
                "自動降噪": [no, yes, yes],
                "自動消除回饋音": [no, yes, yes],
                "指向性麥克風": [no, no, yes],
                "可以接無線傳輸": [no, no, yes],
            },
        )

    def test_the_licence_search_names_and_links_the_fda_site(self):
        content = self.client.get(self.url).content.decode()
        self.assertIn(
            f'<a class="btn btn-outline-primary btn-lg" href="{FDA_SEARCH}">到食藥署網站查詢</a>',
            content,
        )
        self.assertNotIn("info.fda.gov.tw", content)

    def test_footer_has_the_check_date_and_official_sources(self):
        response = self.client.get(self.url)
        test_guide.assert_footer(self, response, "2026/10/22", SOURCES)

    def test_the_only_amounts_are_the_four_subsidy_limits_and_no_brand_is_named(self):
        text = test_guide.text_of(self.client.get(self.url))
        self.assertEqual(
            re.findall(r"[\d,]+ *元", text), ["2,000 元", "10,000 元", "20,000 元", "30,000 元"]
        )
        # Brands and models are written in Latin letters; the only one here is RIC (a type, not a
        # brand).
        self.assertEqual(set(re.findall(r"[A-Za-z]+", text)), {"RIC"})
        for brand in ("峰力", "奧迪康", "西嘉", "瑞聲達", "唯聽", "斯達克", "優利康", "伯納峰"):
            with self.subTest(brand=brand):
                self.assertNotIn(brand, text)

    def test_the_only_outside_links_are_the_fda_search_and_the_official_sources(self):
        # No shop or brand site: every link leaving 聽伴 is one of these.
        content = self.client.get(self.url).content.decode()
        # The page's links: the head's canonical address (spec #583) is this page's own.
        body = content[content.index("<body") :]
        outside = set(re.findall(r'href="(https?://[^"]+)"', body))
        self.assertEqual(outside, {FDA_SEARCH} | {url for _, url in SOURCES})

    def test_each_aid_type_renders_its_decorative_illustration(self):
        content = self.client.get(self.url).content.decode()
        art_dir = Path(settings.BASE_DIR) / "screening/static/screening/hearing_aids"
        for code in ("type_bte", "type_ric", "type_ite"):
            with self.subTest(code=code):
                match = re.search(rf"<img[^>]*screening/hearing_aids/{code}\.jpg[^>]*>", content)
                self.assertIsNotNone(match)
                self.assertIn('alt=""', match.group())
                self.assertTrue((art_dir / f"{code}.jpg").is_file())
