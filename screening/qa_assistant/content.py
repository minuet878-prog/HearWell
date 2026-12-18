from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True)
class Faq:
    # The answer page's address (qa/<code>): English, never changed or reused once live
    # (ADR 0033).
    code: str
    # One of TOPICS' slugs.
    topic: str
    question: str
    # Paragraphs of simple HTML, links as site paths. General wording: 一般來說, 依法規, never
    # 「您……」 (ADR 0032). Where the guide or the family page already says it, a short answer
    # and a link to that chapter, without its amounts or years (ADR 0033).
    answer: str
    # (title, address) pairs, shown under 資料來源.
    sources: tuple
    # 本頁資料查核於: checked with the hearing-aid guide each year (ADR 0033).
    checked_on: date
    # Under the title in search results, reviewed with the answer (spec #583, #587).
    description: str
    # Other ways of asking it, for typed questions (#399).
    other_phrasings: tuple = ()
    # Codes of the related questions shown under the answer (#398).
    related: tuple = ()
    # A referral answer: says where to ask instead of answering (ADR 0032).
    referral: bool = False
    # Whether it is a 公開頁面 (ADR 0062). False only where a guide chapter is the one page for
    # the same search (spec #846): the answer still serves 問答小助手, kept out of search.
    indexed: bool = True


# The four topics in display order (spec #396): (slug, name).
TOPICS = (
    ("using-the-site", "網站怎麼用"),
    ("questionnaires", "問卷是什麼"),
    ("hearing-aids", "助聽器選配與補助"),
    ("hearing-health", "聽力保健常識"),
)

# Each topic page's title and description in search results (spec #583, #587). A topic listing no
# question is no 公開頁面, so 網站怎麼用 has none yet.
TOPIC_SEARCH = {
    "questionnaires": ("聽力問卷的常見問題｜聽伴", "聽伴的問卷在問什麼、分數怎麼看的常見問題。"),  # noqa: RUF001
    "hearing-aids": (
        "助聽器選配與補助的常見問題｜聽伴",  # noqa: RUF001
        "助聽器補助怎麼申請、集音器和助聽器有什麼不同、助聽器去哪裡買的常見問題。",
    ),
    "hearing-health": (
        "聽力保健的常見問題｜聽伴",  # noqa: RUF001
        "聽力檢查去哪裡做、什麼情況要盡快就醫的常見問題。",
    ),
}

# The answers below are placeholders for the owner to review; #402 writes the real ones.
FAQS = (
    Faq(
        code="my-results",
        topic="questionnaires",
        question="我的分數代表什麼？",
        answer=(
            "<p>小助手只回答一般的問題，不解讀個人的結果。每次做完問卷，結果頁都有分級和建議，"
            "做過的問卷都留在「我的紀錄」。</p>"
            "<p>想進一步了解，可以把結果頁帶給聽力師看。</p>"
            '<p><a href="/my_hearing">到「我的紀錄」看結果</a></p>'
        ),
        sources=(("聽伴隱私權說明：不是醫療診斷", "/privacy#diagnosis-title"),),
        checked_on=date(2026, 10, 27),
        description="每次做完問卷，結果頁都有分級和建議。小助手不解讀個人的結果，想進一步了解可以把結果帶給聽力師看。",
        other_phrasings=("分數代表什麼", "結果是什麼意思", "我幾分算嚴重"),
        related=("diagnosis-and-medication", "brands-and-shops"),
        referral=True,
    ),
    Faq(
        code="diagnosis-and-medication",
        topic="hearing-health",
        question="聽力變差是什麼病？要吃什麼藥？",
        answer=(
            "<p>診斷和用藥要由醫師看過、做過檢查才能判斷，小助手不回答個人的診斷和用藥。</p>"
            "<p>一般來說，聽力變差、耳朵不舒服，或想知道某種藥會不會影響聽力，"
            "請到耳鼻喉科就診，問耳鼻喉科醫師。</p>"
        ),
        sources=(("聽伴隱私權說明：不是醫療診斷", "/privacy#diagnosis-title"),),
        checked_on=date(2026, 10, 27),
        description="診斷和用藥要由醫師看過、做過檢查才能判斷。聽力變差或耳朵不舒服，請到耳鼻喉科就診。",
        other_phrasings=("要吃什麼藥", "耳朵的病要怎麼治療"),
        related=("sudden-hearing-loss", "my-results"),
        referral=True,
    ),
    Faq(
        code="brands-and-shops",
        topic="hearing-aids",
        question="哪個牌子的助聽器比較好？去哪家店買？",
        answer=(
            "<p>小助手不推薦品牌、型號或店家。一般來說，適合的助聽器要看聽力圖和生活需要，"
            "由聽力師評估後一起挑選。</p>"
            "<p>助聽器有哪些外型、價格和補助上限，請看選配指引的"
            '<a href="/guide/types-and-prices">「助聽器的種類與價格」</a>。'
            "要申請身障補助，先要到鑑定醫院做身障鑑定，可以用"
            '<a href="/guide/assessment#hospitals-title">「去哪家醫院鑑定？」</a>'
            "查各縣市的醫院。</p>"
        ),
        sources=(
            ("助聽器選配與補助：助聽器的種類與價格", "/guide/types-and-prices"),
            ("助聽器選配與補助：身障鑑定與鑑定醫院", "/guide/assessment"),
        ),
        checked_on=date(2026, 10, 27),
        description="適合的助聽器要看聽力圖和生活需要，由聽力師評估後一起挑選。這裡不推薦品牌或店家，可以先看助聽器的外型、價格和補助上限。",
        other_phrasings=("推薦哪個牌子", "去哪裡買助聽器", "哪家店比較好"),
        related=("my-results", "diagnosis-and-medication"),
        referral=True,
    ),
    Faq(
        code="sudden-hearing-loss",
        topic="hearing-health",
        question="突然聽不到、耳朵流血，該怎麼辦？",
        answer=(
            "<p><strong>請盡快到耳鼻喉科就醫，不要等下次回診。</strong></p>"
            "<p>一般來說，突然聽不到或聽力變差（一耳或兩耳，幾小時到幾天內發生）"
            "可能是突發性聽力損失，越早治療效果越好。耳朵痛、流膿或流血、嚴重暈眩，"
            "或頭部受傷後聽力改變，也要盡快就醫。</p>"
            "<p>如果同時出現臉歪嘴斜、單側手腳無力、說話不清楚，可能是中風，"
            "請立刻撥打 119。</p>"
            "<p>完整的說明在給家人看的"
            '<a href="/family#urgent-title">「什麼時候要馬上就醫」</a>。</p>'
        ),
        sources=(
            (
                "AAO-HNSF〈Clinical Practice Guideline: Sudden Hearing Loss (Update)〉",
                "https://pubmed.ncbi.nlm.nih.gov/31369359/",
            ),
            (
                "NIDCD〈Sudden Sensorineural Hearing Loss〉",
                "https://www.nidcd.nih.gov/health/sudden-deafness",
            ),
        ),
        checked_on=date(2026, 10, 27),
        description="請盡快到耳鼻喉科就醫，不要等下次回診。突然聽不到可能是突發性聽力損失，越早治療效果越好。",
        other_phrasings=("突然聽不到", "耳朵流血", "一邊耳朵突然聽不見"),
        related=("diagnosis-and-medication", "my-results"),
        referral=True,
    ),
    # The 2026-11-14 walkthrough (mockup 2A): where the care journey's 還沒，看要去哪裡檢查 leads.
    # Reviewed and approved by the owner, an audiologist, on 2026-11-14.
    Faq(
        code="where-to-get-a-hearing-test",
        topic="hearing-health",
        question="還沒做過聽力檢查，要去哪裡做？",
        answer=(
            "<p>一般來說，可以到醫院或診所掛<strong>耳鼻喉科</strong>，"
            "跟醫師說想做聽力檢查。耳鼻喉科醫師會找出耳朵的問題，"
            "聽力檢查常由聽力師來做。</p>"
            "<p>聽力檢查通常在安靜的隔音室裡做：戴上耳機聽聲音，聽到就按按鈕或舉手。</p>"
            "<p>做完可以跟醫院或診所要一份聽力檢查報告（聽力圖），"
            '回來<a href="/audiograms/new">記到聽伴</a>，首頁就會往下一步。</p>'
        ),
        sources=(
            (
                "NIDCD〈Age-Related Hearing Loss (Presbycusis)〉",
                "https://www.nidcd.nih.gov/health/age-related-hearing-loss",
            ),
        ),
        checked_on=date(2026, 11, 14),
        description="可以到醫院或診所掛耳鼻喉科，跟醫師說想做聽力檢查。做完可以要一份聽力檢查報告（聽力圖）。",
        other_phrasings=("去哪裡做聽力檢查", "哪裡可以檢查聽力", "聽力檢查要掛哪一科"),
        related=("sudden-hearing-loss", "diagnosis-and-medication"),
    ),
    Faq(
        code="hearing-aid-subsidy",
        topic="hearing-aids",
        question="助聽器補助要怎麼申請？",
        answer=(
            "<p>依法規，有聽覺機能身心障礙證明的人，先找聽力師或縣市輔具中心做評估、"
            "拿到「九號表」，再到戶籍所在地的公所申請助聽器補助。一般來說，"
            "要先拿到核定通知再買，沒核定就先買的不補助。</p>"
            "<p>誰可以申請、申請流程和補助多少，請看選配指引的"
            '<a href="/guide/form-9">「九號表：申請助聽器補助」</a>。</p>'
        ),
        sources=(("助聽器選配與補助：九號表：申請助聽器補助", "/guide/form-9"),),
        checked_on=date(2026, 10, 27),
        description="有聽覺機能身心障礙證明的人，先做評估拿到九號表，再到戶籍所在地的公所申請。要先拿到核定通知再買。",
        other_phrasings=("助聽器有補助嗎", "怎麼申請補助", "補助可以拿多少"),
        related=("sound-amplifier-vs-hearing-aid", "brands-and-shops"),
        indexed=False,
    ),
    Faq(
        code="sound-amplifier-vs-hearing-aid",
        topic="hearing-aids",
        question="集音器和助聽器有什麼不同？",
        answer=(
            "<p>一般來說，助聽器是醫療器材，要有衛生福利部的醫療器材許可證，"
            "由有醫療器材販賣許可的業者販售。集音器、輔聽器一般不是醫療器材，"
            "依法不能宣稱改善聽損。</p>"
            "<p>買之前，先確認是不是有許可證的助聽器，說明在選配指引的"
            '<a href="/guide/types-and-prices#sound-amplifier-title">'
            "「擴音器、輔聽器可以代替助聽器嗎？」</a>。</p>"
        ),
        sources=(
            ("助聽器選配與補助：助聽器的種類與價格", "/guide/types-and-prices"),
            (
                "醫療器材管理法（全國法規資料庫）",
                "https://law.moj.gov.tw/LawClass/LawAll.aspx?PCODE=L0030106",
            ),
        ),
        checked_on=date(2026, 10, 27),
        description="助聽器是醫療器材，要有醫療器材許可證；集音器、輔聽器一般不是，依法不能宣稱改善聽損。",
        other_phrasings=("集音器是不是助聽器", "集音器可以代替助聽器嗎", "集音器跟助聽器差在哪"),
        related=("hearing-aid-subsidy", "brands-and-shops"),
    ),
)

BY_CODE = {faq.code: faq for faq in FAQS}

# Pinned above everything on the home page (ADR 0032).
URGENT_CODE = "sudden-hearing-loss"

# 大家常問 in display order, the owner's pick (#402 settles the real 3 to 5).
POPULAR = ("my-results", "brands-and-shops", "diagnosis-and-medication")

# Codes of questions taken out (ADR 0033): their old addresses go to the home page, and no new
# question may use them again. Add a code here when its question leaves FAQS.
RETIRED_CODES = frozenset()

# Typed questions (#399): a colloquial word or a common typo, and the standard word the questions
# and their other phrasings use. 集音器 is never a 助聽器: it is not a medical device (the
# guide's 集音器不是助聽器), and it has a question of its own.
SYNONYMS = {
    "耳機": "助聽器",
    "助聽氣": "助聽器",
    "補貼": "補助",
    "品牌": "牌子",
    "廠牌": "牌子",
    "聽不見": "聽不到",
}
