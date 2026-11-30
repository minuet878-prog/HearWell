"""Pure-Python tool functions for the Tingpal public MCP server (ADR 0085).

Each function validates inputs, delegates calculation/data lookup to existing modules under
`screening/`, and returns a JSON-serializable dict containing structured fields plus a
Traditional Chinese summary, disclaimers, checked date (`YYYY/MM/DD`), and full site URLs.
"""

import os
from html.parser import HTMLParser
from types import SimpleNamespace
from typing import Literal

from pydantic import BaseModel, ConfigDict, StrictBool, StrictInt

from screening import assessment_hospitals, audiogram, device_centres, subsidy_estimate
from screening.qa_assistant import content, matching

DEFAULT_SITE_URL = "https://tingpal.tw"

_SUBSIDY_QUESTIONS = (
    subsidy_estimate.CERTIFICATE,
    subsidy_estimate.PROGRESS,
    subsidy_estimate.GRADE,
    subsidy_estimate.EARS,
    subsidy_estimate.HOUSEHOLD,
    subsidy_estimate.MILD_AT_65,
    subsidy_estimate.ELDER,
)
_SUBSIDY_QUESTION_BY_NAME = {q.name: q for q in _SUBSIDY_QUESTIONS}


def get_site_url(site_url=None):
    """Return the site base URL without a trailing slash."""
    raw = site_url if site_url is not None else os.environ.get("SITE_URL", "")
    cleaned = raw.strip().rstrip("/")
    return cleaned or DEFAULT_SITE_URL


def _full_url(url, site_url):
    if url.startswith(("http://", "https://")):
        return url
    return f"{site_url}/{url.lstrip('/')}"


def _serialize_link(link, site_url):
    if link is None:
        return None
    return {"words": link.words, "url": _full_url(link.url, site_url)}


def _format_question(question):
    return {
        "field": question.name,
        "label": question.label,
        "choices": [{"value": value, "label": label} for value, label in question.choices],
    }


def _subsidy_summary(result, page_url):
    lines = []
    if result.amount is not None:
        lines.append(f"{subsidy_estimate.AMOUNT_LABEL}：{result.amount_words}")
    else:
        lines.append("目前沒有符合的身障或低收入戶老人助聽器補助可試算。")
    lines.append(
        f"{subsidy_estimate.NEXT_STEP_LABEL}：{result.next_step.title}。{result.next_step.words}"
    )
    for item in result.reminders:
        lines.append(f"提醒：{item.words}")
    lines.append(subsidy_estimate.AMOUNT_NOTE)
    lines.append(subsidy_estimate.YOUNG_NOTE)
    lines.append(f"完整試算頁：{page_url}")
    return "\n".join(lines)


def estimate_hearing_aid_subsidy(
    *,
    certificate=None,
    progress=None,
    grade=None,
    ears=None,
    household=None,
    mild_at_65=None,
    elder=None,
    site_url=None,
):
    """Estimate Taiwan hearing-aid subsidy maximum amount and next step.

    Delegates all rules and wording to `screening.subsidy_estimate.estimate`.
    """
    base_url = get_site_url(site_url)
    page_url = _full_url("/guide/subsidy", base_url)
    provided = {
        "certificate": certificate,
        "progress": progress,
        "grade": grade,
        "ears": ears,
        "household": household,
        "mild_at_65": mild_at_65,
        "elder": elder,
    }

    answers = {}
    errors = {}
    for name, raw_value in provided.items():
        if raw_value is None or raw_value == "":
            continue
        question = _SUBSIDY_QUESTION_BY_NAME[name]
        allowed = {value for value, _ in question.choices}
        if raw_value not in allowed:
            errors[name] = {
                "message": f"「{name}」的值「{raw_value}」不在允許選項中。",
                "allowed": [{"value": value, "label": label} for value, label in question.choices],
            }
        else:
            answers[name] = raw_value

    if errors:
        return {
            "status": "invalid_input",
            "errors": errors,
            "page_url": page_url,
            "summary": "輸入參數有誤，請依允許選項重新傳入：" + "、".join(errors),
        }

    outcome = subsidy_estimate.estimate(answers)
    if isinstance(outcome, subsidy_estimate.Question):
        options_text = "、".join(f"{label}（{value}）" for value, label in outcome.choices)
        return {
            "status": "needs_more_info",
            "next_question": _format_question(outcome),
            "page_url": page_url,
            "summary": f"還需要確認：{outcome.label} 可選：{options_text}",
        }

    return {
        "status": "result",
        "max_amount": outcome.amount,
        "amount_words": outcome.amount_words if outcome.amount is not None else None,
        "each_aid": outcome.each,
        "next_step": {
            "title": outcome.next_step.title,
            "words": outcome.next_step.words,
            "link": _serialize_link(outcome.next_step.link, base_url),
        },
        "reminders": [
            {"words": item.words, "link": _serialize_link(item.link, base_url)}
            for item in outcome.reminders
        ],
        "amount_note": subsidy_estimate.AMOUNT_NOTE,
        "young_note": subsidy_estimate.YOUNG_NOTE,
        "sources": [
            {"title": title, "url": _full_url(url, base_url)}
            for title, url in subsidy_estimate.SOURCES
        ],
        "checked_on": subsidy_estimate.CHECKED_ON.strftime("%Y/%m/%d"),
        "page_url": page_url,
        "summary": _subsidy_summary(outcome, page_url),
    }


def find_assistive_device_centres(*, county=None):
    """Look up assistive device centres by county or list available counties."""
    page_url = _full_url("/guide/form-9#issuer-title", get_site_url())
    centres_by_county = dict(device_centres.CENTRES_BY_COUNTY)
    counties = list(centres_by_county)
    requested, matches = _match_county(county, counties)
    note = "服務內容與電話可能調整，出發前請先向輔具中心確認。"
    data = {
        "county": None,
        "centres": [],
        "page_url": page_url,
        "checked_on": device_centres.CHECKED_ON,
        "sources": [{"title": "輔具資源入口網", "url": device_centres.SOURCE_URL}],
        "note": note,
    }

    if len(matches) != 1:
        choices = matches or counties
        return {
            **data,
            "status": "invalid_input" if requested and not matches else "needs_more_info",
            "counties": choices,
            "summary": f"請選擇要查詢的縣市：{'、'.join(choices)}。",
        }

    county_name = matches[0]
    centres = []
    lines = [f"{county_name}輔具資源中心"]
    for centre in centres_by_county[county_name]:
        phones = [
            {
                "display": " ".join(
                    part for part in (phone.before, phone.number, phone.after) if part
                ),
                "dial": phone.dial,
            }
            for phone in centre.phones
        ]
        centres.append({"name": centre.name, "phones": phones})
        numbers = "、".join(phone["display"] for phone in phones)
        lines.append(f"{centre.name}：{numbers}")
    lines.extend((note, page_url))
    return {
        **data,
        "status": "result",
        "county": county_name,
        "centres": centres,
        "summary": "\n".join(lines),
    }


def _match_county(county, counties):
    requested = (county or "").strip().replace("台", "臺")
    if requested in counties:
        return requested, [requested]
    return requested, [
        name for name in counties if name.removesuffix("縣").removesuffix("市") == requested
    ]


def find_assessment_hospitals(*, county=None, keyword=None):
    """Filter the published b230 hearing assessment hospital roster."""
    roster = assessment_hospitals.roster()
    requested, matches = _match_county(county, roster["counties"])
    term = (keyword or "").strip().replace("台", "臺").casefold()
    page_url = _full_url("/guide/assessment#hospitals-title", get_site_url())
    note = "名冊可能更新，掛號前請向醫院確認是否辦理聽覺機能身障鑑定。"
    data = {
        "version": roster["version"],
        "page_url": page_url,
        "checked_on": "2026/10/22",
        "sources": [
            {
                "title": "衛福部各縣市身心障礙鑑定醫院名冊",
                "url": "https://dep.mohw.gov.tw/DONAHC/cp-1037-5217-104.html",
            }
        ],
        "note": note,
    }
    if (requested and len(matches) != 1) or not (requested or term):
        choices = matches or roster["counties"]
        return {
            **data,
            "status": "invalid_input" if requested and not matches else "needs_more_info",
            "county": None,
            "counties": choices,
            "hospitals": [],
            "count": 0,
            "summary": f"請選擇縣市或輸入醫院名稱：{'、'.join(choices)}。",
        }

    county_name = matches[0] if matches else None
    hospitals = [
        hospital.copy()
        for hospital in roster["hospitals"]
        if (county_name is None or hospital["county"] == county_name)
        and term in hospital["name"].replace("台", "臺").casefold()
    ]
    count = len(hospitals)
    return {
        **data,
        "status": "result",
        "county": county_name,
        "hospitals": hospitals,
        "count": count,
        "summary": f"找到 {count} 家符合條件的聽覺機能鑑定醫院。{note}\n{page_url}",
    }


class _FAQText(HTMLParser):
    def __init__(self, site_url):
        super().__init__()
        self.site_url = site_url
        self.parts = []
        self.href = None

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.href = dict(attrs).get("href")

    def handle_endtag(self, tag):
        if tag == "a" and self.href:
            self.parts.append(f"（{_full_url(self.href, self.site_url)}）")
            self.href = None
        if tag == "p":
            self.parts.append("\n\n")

    def handle_data(self, data):
        self.parts.append(data)


def _faq_entry(faq, site_url):
    return {
        "code": faq.code,
        "topic": faq.topic,
        "question": faq.question,
        "page_url": _full_url(f"/qa/{faq.code}", site_url),
    }


def _faq_answer(faq, site_url):
    parser = _FAQText(site_url)
    parser.feed(faq.answer)
    parser.close()
    return {
        **_faq_entry(faq, site_url),
        "answer": "".join(parser.parts).strip(),
        "referral": faq.referral,
        "sources": [
            {"title": title, "url": _full_url(url, site_url)} for title, url in faq.sources
        ],
        "checked_on": faq.checked_on.strftime("%Y/%m/%d"),
        "summary": faq.description,
    }


def search_hearing_faq(*, query=None, topic=None, code=None):
    """Find a published answer or give the caller an index of available questions."""
    site_url = get_site_url()
    query = (query or "").strip()
    topic = (topic or "").strip()
    code = (code or "").strip()
    codes = matching.match(query) if query else []
    if content.URGENT_CODE in codes:
        faq = content.BY_CODE[content.URGENT_CODE]
    elif code:
        faq = content.BY_CODE.get(code)
    else:
        faq = next(
            (
                content.BY_CODE[key]
                for key in codes
                if not topic or content.BY_CODE[key].topic == topic
            ),
            None,
        )

    note = "問答提供一般資訊，個人的診斷與治療請詢問醫療專業人員。"
    if faq is not None:
        return {"matched": True, **_faq_answer(faq, site_url), "note": note}

    topics = dict(content.TOPICS)
    known_topic = topic if topic in topics else None
    index = [
        _faq_entry(item, site_url)
        for item in content.FAQS
        if known_topic is None or item.topic == known_topic
    ]
    return {
        "matched": False,
        "topics": [{"value": slug, "label": name} for slug, name in content.TOPICS],
        "faqs": index,
        "urgent": _faq_answer(content.BY_CODE[content.URGENT_CODE], site_url),
        "page_url": _full_url(f"/qa/topic/{known_topic}" if known_topic else "/qa", site_url),
        "summary": "沒有找到相符的答案，您可以從下列題目查找。"
        if query or code
        else "請選擇題目。",
        "note": note,
    }


class AudiogramPoint(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ear: Literal["right", "left"]
    frequency: StrictInt
    db: StrictInt
    conduction: Literal["air", "bone"] = "air"
    no_response: StrictBool = False


def _audiogram_input_error(source, points):
    if not points:
        return "請至少提供一個聽力圖點位。"
    seen = set()
    for index, point in enumerate(points, start=1):
        air = point.conduction == "air"
        frequencies = audiogram.AIR_FREQUENCIES if air else audiogram.BONE_FREQUENCIES
        if point.frequency not in frequencies:
            return f"第 {index} 個點位的頻率不適用於此導程。"
        min_db, step = audiogram.DB_MIN, audiogram.DB_STEP
        if source == "self_test" and air:
            min_db, step = audiogram.APPLE_DB_MIN, 1
        max_db = audiogram.DB_MAX[point.conduction]
        if not min_db <= point.db <= max_db or point.db % step:
            return f"第 {index} 個點位的分貝應在 {min_db} 到 {max_db} 之間，間距為 {step} dB。"
        if point.no_response and point.db != max_db:
            return f"第 {index} 個點位標記為無反應，分貝應為此導程的上限 {max_db} dB。"
        key = (point.ear, point.conduction, point.frequency)
        if key in seen:
            return f"第 {index} 個點位的耳別、導程及頻率與前面的點位重複。"
        seen.add(key)
    return None


def _disability_assessment(source, points):
    if source == "self_test":
        return {"available": False, "reason": "自我測試無法用來估算身障鑑定比率。"}
    estimate = audiogram.assessment_estimate(points)
    if estimate["ratio"] is None:
        return {
            "available": False,
            "status": estimate["status"],
            "reason": "需要左右耳各四個指定頻率的氣導資料才能估算。",
        }
    return {
        "available": True,
        "status": estimate["status"],
        "ratio": float(estimate["ratio"]),
        "no_response": estimate["no_response"],
    }


def interpret_audiogram(*, source, points, wearing_hearing_aid=False, life_impact_level=None):
    """Read supplied points using Tingpal's audiogram rules without looking up any records."""
    site_url = get_site_url()
    page_url = _full_url("/audiograms/new", site_url)
    error = _audiogram_input_error(source, points)
    if error:
        return {"status": "invalid_input", "summary": error, "page_url": page_url}

    ears = audiogram.interpret(points)
    assessment = _disability_assessment(source, points)
    advice = readable = None
    if wearing_hearing_aid:
        readable = audiogram.readable_for_aid_wearer(points)
    else:
        # Supply the declared level through the same interface used by website records.
        life_impact = SimpleNamespace(result=SimpleNamespace(level={"level": life_impact_level}))
        advice = audiogram.fitting_advice(points, life_impact)

    checked_on = audiogram.SPEECH_BANANA_CHECKED_ON.strftime("%Y/%m/%d")
    judged = audiogram.speech_banana(points)
    speech = {
        "checked_on": checked_on,
        "source": "財團法人雅文兒童聽語文教基金會〈聽力圖和語言香蕉區〉",
    }
    for ear in ("right", "left"):
        speech[ear] = [
            {**group, **result}
            for group, result in zip(audiogram.SPEECH_GROUPS, judged[ear]["results"], strict=True)
        ]
    note = (
        "結果僅供參考，不能取代聽力師判讀或正式身障鑑定。"
        "語言香蕉區估算未戴助聽器時的情況；聽得到不等於聽得清楚。"
    )
    lines = [
        f"右耳：{ears['right']['degree'] or '資料不足'}。",
        f"左耳：{ears['left']['degree'] or '資料不足'}。",
    ]
    if any(result["no_response"] for result in ears.values()):
        lines.append("含無反應的頻率，實際聽力可能更差。")
    if advice == audiogram.FittingAdvice.QUESTIONNAIRE_FIRST:
        lines.append("建議先完成生活影響問卷，再評估是否需要了解助聽器選配。")
    if not assessment["available"]:
        lines.append(assessment["reason"])
    return {
        "status": "result",
        "source": source,
        "ears": ears,
        "disability_assessment": assessment,
        "fitting_advice": advice,
        "readable_for_aid_wearer": readable,
        "speech_banana": speech,
        "note": note,
        "checked_on": checked_on,
        "page_url": page_url,
        "links": {
            "disability_assessment": _full_url("/guide/assessment", site_url),
            "fitting_guide": _full_url("/guide", site_url),
        },
        "summary": "\n".join((*lines, note)),
    }
