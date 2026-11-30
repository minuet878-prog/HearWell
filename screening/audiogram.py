"""Rule-based audiogram interpretation (spec docs/specs/phase-05/phase5_audiogram.md 4.3).

Ported from the standalone audiogram tool; no Django code here.
"""

from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from enum import StrEnum
from itertools import pairwise
from math import log2

from screening.scoring import UNKNOWN

AIR_FREQUENCIES = (250, 500, 1000, 2000, 3000, 4000, 6000, 8000)
BONE_FREQUENCIES = (500, 1000, 2000, 4000)
PTA_FREQUENCIES = (500, 1000, 2000, 4000)
DB_MIN = -10
# Apple's Health PDF draws down to -20 (spec #702 Q3): only imported audiograms go below DB_MIN.
APPLE_DB_MIN = -20
DB_STEP = 5
# The highest level each conduction can mark; a no-response point sits exactly here.
DB_MAX = {"air": 120, "bone": 80}


def point_input_error(conduction, frequency, db, no_response, *, self_test_air=False):
    """Validation shared by manual entry and MCP, with finer air data for self tests."""
    frequencies = AIR_FREQUENCIES if conduction == "air" else BONE_FREQUENCIES
    if frequency not in frequencies:
        return "這個頻率不能標記"
    min_db, step = (APPLE_DB_MIN, 1) if self_test_air and conduction == "air" else (DB_MIN, DB_STEP)
    if not min_db <= db <= DB_MAX[conduction] or db % step:
        return "dB 值不正確"
    if no_response and db != DB_MAX[conduction]:
        return "無反應的點要標在最大值"
    return None


NORMAL_LIMIT = 25  # dB HL; applies to both air and bone conduction averages
MILD_LIMIT = 40  # dB HL; 輕度's upper limit, over it 建議評估選配 needs no questionnaire
AIR_BONE_GAP = 15  # dB; a gap this large or larger is significant

# Upper limit (inclusive) of each degree, checked in order.
DEGREES = (
    (NORMAL_LIMIT, "正常"),
    (MILD_LIMIT, "輕度"),
    (55, "中度"),
    (70, "中重度"),
    (90, "重度"),
)


# Colour group of each degree, named like the questionnaire levels so both share one set of
# badge colours (spec phase9_ui_refresh_1_shared.md 4.4; the owner's clinical choice).
DEGREE_LEVELS = {
    "正常": "normal",
    "輕度": "mild_to_moderate",
    "中度": "mild_to_moderate",
    "中重度": "severe",
    "重度": "severe",
    "極重度": "severe",
}


def degree_level(name):
    """Badge level of a degree; None (not enough data) is unknown."""
    return DEGREE_LEVELS.get(name, "unknown")


def pta(thresholds):
    """Four-frequency average, or None if any of the four is missing."""
    values = [thresholds.get(f) for f in PTA_FREQUENCIES]
    if None in values:
        return None
    return sum(values) / len(values)


def degree(ac_pta):
    for limit, name in DEGREES:
        if ac_pta <= limit:
            return name
    return "極重度"


def hearing_type(ac_pta, bc_pta):
    """Type of loss, or None when bone conduction is needed but missing."""
    if ac_pta <= NORMAL_LIMIT:
        return "正常"
    if bc_pta is None:
        return None
    if ac_pta - bc_pta < AIR_BONE_GAP:
        return "感音神經性"
    return "傳導性" if bc_pta <= NORMAL_LIMIT else "混合性"


def _interpret_ear(points):
    air = {p.frequency: p for p in points if p.conduction == "air"}
    bone = {p.frequency: p for p in points if p.conduction == "bone"}
    # No-response points count at the level they were marked (spec 4.3).
    ac_pta = pta({f: p.db for f, p in air.items()})
    if ac_pta is None:
        return {"pta": None, "degree": None, "type": None, "no_response": False}
    bc_pta = pta({f: p.db for f, p in bone.items()})
    used = [air[f] for f in PTA_FREQUENCIES]
    # Bone only enters the result when the type depends on it.
    if ac_pta > NORMAL_LIMIT and bc_pta is not None:
        used += [bone[f] for f in PTA_FREQUENCIES]
    return {
        "pta": ac_pta,
        "degree": degree(ac_pta),
        "type": hearing_type(ac_pta, bc_pta),
        "no_response": any(p.no_response for p in used),
    }


def interpret(points):
    """{"right": {...}, "left": {...}}.

    Each point has ear, conduction, frequency, db and no_response attributes.
    """
    points = list(points)
    return {ear: _interpret_ear([p for p in points if p.ear == ear]) for ear in ("right", "left")}


# Disability assessment, hearing function (b230), level 1 starts at this dual-ear ratio (%):
# 身心障礙者鑑定作業辦法 附表二甲 (docs/planning/hearing-aid-guide/research.md section 1).
ASSESSMENT_THRESHOLD = Decimal("45.0")


def _ear_ratio_uncapped(ear_pta):
    return (Decimal(str(ear_pta)) - NORMAL_LIMIT) * Decimal("1.5")


def _ear_ratio(ear_pta):
    """One ear's impairment ratio (%): (PTA - 25) x 1.5, at most 100. Below 25 dB it counts as 0
    (the form says nothing; the owner's choice, grill Q14)."""
    return min(max(_ear_ratio_uncapped(ear_pta), Decimal(0)), Decimal(100))


def assessment_estimate(points):
    """The dual-ear impairment ratio the b230 assessment would compute from this audiogram (ADR
    0017, spec #218): the better ear (the smaller ratio) counts five times, the worse ear once,
    rounded half up to one decimal as the assessment form says.

    A no-response point counts at its marked level, so the ratio is a lower bound: reaching the
    threshold is certain, missing it is not ("uncertain", grill Q10). Only the air points of the
    four PTA frequencies make the ratio, so only they raise the no-response flag.
    """
    points = list(points)
    ears = {}
    no_response = False
    for ear in ("right", "left"):
        air = {p.frequency: p for p in points if p.ear == ear and p.conduction == "air"}
        ear_pta = pta({f: p.db for f, p in air.items()})
        ears[ear] = {"pta": ear_pta, "ratio": None if ear_pta is None else _ear_ratio(ear_pta)}
        no_response |= any(air[f].no_response for f in PTA_FREQUENCIES if f in air)
    if None in (ears["right"]["pta"], ears["left"]["pta"]):
        return {**ears, "ratio": None, "status": "insufficient", "no_response": no_response}
    better, worse = sorted(e["ratio"] for e in ears.values())
    ratio = ((better * 5 + worse) / 6).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
    if ratio >= ASSESSMENT_THRESHOLD:
        status = "reached"
    else:
        status = "uncertain" if no_response else "not_reached"
    return {
        **ears,
        "better": better,
        "worse": worse,
        # An ear under the normal limit was counted as 0% rather than below it, and one whose
        # ratio went over 100% as 100% ("超過 100% 以 100% 計", the assessment form).
        "zeroed": any(e["pta"] < NORMAL_LIMIT for e in ears.values()),
        "capped": any(_ear_ratio_uncapped(e["pta"]) > 100 for e in ears.values()),
        "ratio": ratio,
        "status": status,
        "no_response": no_response,
    }


class FittingAdvice(StrEnum):
    """建議評估選配's five results (GLOSSARY, ADR 0067)."""

    RECOMMEND = "recommend"
    TRACK = "track"  # 輕度, the latest life-impact record 無／極輕微影響
    NORMAL = "normal"
    QUESTIONNAIRE_FIRST = "questionnaire-first"  # 輕度 without a life-impact record
    UNKNOWN = "unknown"  # an ear without a PTA could change the result


def _mild_advice(life_impact):
    # 輕度 by the latest life-impact record's level, not by a score of its own (spec #693); a
    # 無法判讀 one tells nothing of the impact, so it counts as none (the owner, 2026-11-17).
    level = None if life_impact is None else life_impact.result.level["level"]
    if level in (None, UNKNOWN["level"]):
        return FittingAdvice.QUESTIONNAIRE_FIRST
    if level == "normal":
        return FittingAdvice.TRACK
    return FittingAdvice.RECOMMEND


def over_mild(ptas):
    """Either ear's PTA over 40 dB HL (中度 on), alone enough for 建議評估選配's 建議; an ear
    without a PTA is not."""
    return any(p is not None and p > MILD_LIMIT for p in ptas)


def fitting_advice(points, life_impact):
    """Whether to suggest an audiologist's hearing-aid assessment (ADR 0067, spec #693): either
    ear's PTA over 40 dB HL (中度 on), or the worse ear 輕度 and the latest life-impact record
    (HHIE-S or HHIA-S, None before one) graded other than 無／極輕微影響. Someone wearing
    hearing aids is not judged by it; that is the caller's to leave out."""
    ptas = [r["pta"] for r in interpret(points).values()]
    known = [p for p in ptas if p is not None]
    if over_mild(known):
        return FittingAdvice.RECOMMEND
    mild = any(p > NORMAL_LIMIT for p in known)
    advice = _mild_advice(life_impact) if mild else FittingAdvice.NORMAL
    # An ear without a PTA could still be over 40, unless the other already recommends.
    if None in ptas and advice != FittingAdvice.RECOMMEND:
        return FittingAdvice.UNKNOWN
    return advice


def readable_for_aid_wearer(points):
    """Whether an audiogram can tell for someone wearing hearing aids, whom fitting_advice does
    not judge: either ear's PTA over 25 dB HL, or both ears' known, as before spec #693."""
    ptas = [r["pta"] for r in interpret(points).values()]
    return any(p is not None and p > NORMAL_LIMIT for p in ptas) or None not in ptas


def _compare_rows(new, old, frequencies):
    rows = []
    for frequency in frequencies:
        n, o = new.get(frequency), old.get(frequency)
        if n is None and o is None:
            continue
        # "missing": one side has no value; "no_response": a value that is only a lower bound.
        if n is None or o is None:
            reason = "missing"
        elif n.no_response or o.no_response:
            reason = "no_response"
        else:
            reason = None
        diff = None if reason else n.db - o.db
        rows.append({"frequency": frequency, "new": n, "old": o, "diff": diff, "reason": reason})
    return rows


def _more_or_less(diff):
    # Numbers and direction only, never better or worse (ADR 0013).
    return f"{'多' if diff > 0 else '少'} {abs(diff):g} dB"


def average_change(pta):
    """「舊 31.25 → 新 36.25 dB HL，多 5 dB」, or None when either average is missing (#203)."""
    if pta["diff"] is None:
        return None
    change = "兩次一樣" if pta["diff"] == 0 else _more_or_less(pta["diff"])
    return f"舊 {pta['old']:g} → 新 {pta['new']:g} dB HL，{change}"


def largest_change(rows):
    """The air frequencies whose difference is largest in size, or None (#203).

    Only rows with both values and a response count; ties are all kept, in frequency order,
    and nothing is returned when every difference is 0.
    """
    diffs = [(row["frequency"], row["diff"]) for row in rows if row["reason"] is None]
    size = max((abs(diff) for _, diff in diffs), default=0)
    if size == 0:
        return None
    pairs = [(frequency, diff) for frequency, diff in diffs if abs(diff) == size]
    same = len({diff for _, diff in pairs}) == 1
    if same:
        each = "各" if len(pairs) > 1 else ""
        text = f"{'、'.join(str(f) for f, _ in pairs)} Hz，{each}{_more_or_less(pairs[0][1])}"
    else:
        text = "、".join(f"{f} Hz {_more_or_less(diff)}" for f, diff in pairs)
    return {"pairs": pairs, "size": size, "same": same, "text": text}


def compare(new_points, old_points):
    """Two audiograms side by side (spec docs/specs/phase-05/phase5_audiogram_2.md 4.2).

    The averages come from interpret(), the same path as the detail page; this only subtracts.
    """
    new_points, old_points = list(new_points), list(old_points)
    new_result, old_result = interpret(new_points), interpret(old_points)

    def by_frequency(points, ear, conduction):
        return {p.frequency: p for p in points if p.ear == ear and p.conduction == conduction}

    result = {}
    for ear in ("right", "left"):
        n, o = new_result[ear], old_result[ear]
        both = n["pta"] is not None and o["pta"] is not None
        # Only the air points the difference is made of; the result cards' flag can include bone.
        pta_points = [
            p
            for p in new_points + old_points
            if p.ear == ear and p.conduction == "air" and p.frequency in PTA_FREQUENCIES
        ]
        air = _compare_rows(
            by_frequency(new_points, ear, "air"),
            by_frequency(old_points, ear, "air"),
            AIR_FREQUENCIES,
        )
        result[ear] = {
            "pta": {
                "new": n["pta"],
                "old": o["pta"],
                "new_degree": n["degree"],
                "old_degree": o["degree"],
                "diff": n["pta"] - o["pta"] if both else None,
                "no_response": both and any(p.no_response for p in pta_points),
            },
            "air": air,
            "largest": largest_change(air),
            "bone": _compare_rows(
                by_frequency(new_points, ear, "bone"),
                by_frequency(old_points, ear, "bone"),
                BONE_FREQUENCIES,
            ),
        }
        result[ear]["pta"]["change"] = average_change(result[ear]["pta"])
    return result


# The speech banana (ADR 0040): read off the Children's Hearing Foundation poster and reviewed by
# the owner (docs/planning/speech-banana/research.md). Checked yearly. (Hz, dB HL) along each edge;
# it runs past 8000 Hz, and the chart crops what falls outside.
SPEECH_BANANA_CHECKED_ON = date(2026, 11, 6)
SPEECH_BANANA = {
    "top": (
        (281, 36),
        (308, 33),
        (397, 36),
        (535, 38.5),
        (723, 40),
        (1000, 40),
        (2000, 40),
        (3000, 38),
        (4000, 36),
        (6000, 28),
        (8000, 23),
        (9580, 21.5),
    ),
    "bottom": (
        (10660, 26),
        (10500, 31),
        (9000, 38),
        (8000, 40),
        (6000, 45),
        (4000, 52),
        (3000, 56),
        (2000, 58),
        (1000, 56),
        (500, 53),
        (362, 49),
        (308, 43.5),
    ),
}

# One representative point judges each whole group (#436), so every result says 「可能」.
SPEECH_GROUPS = (
    {
        "rows": ("ㄩㄧㄨ", "ㄝㄜㄛㄦ"),
        "frequency": 460,
        "db": 44,
        "description": "母音的低音部分",
        "examples": "ㄧ「一」、ㄨ「五」、ㄩ「魚」",
    },
    {
        "rows": ("ㄚㄨㄛ", "ㄚㄜㄦ"),
        "frequency": 1200,
        "db": 46,
        "description": "母音",
        "examples": "ㄚ「阿」、ㄛ「喔」、ㄜ「鵝」",
    },
    {
        "rows": ("ㄝㄩㄇㄖ", "ㄧㄋㄌ"),
        "frequency": 2400,
        "db": 48,
        "description": "鼻音、ㄌ 和母音的高音部分",
        "examples": "ㄇ「媽」、ㄋ「你」、ㄌ「老」",
    },
    {
        "rows": ("ㄏㄅㄉㄍ", "ㄆㄎㄊ"),
        "frequency": 3300,
        "db": 44,
        "description": "短促的子音",
        "examples": "ㄅ「爸」、ㄉ「大」、ㄍ「哥」、ㄎ「看」",
    },
    {
        "rows": ("ㄈㄐㄑㄓ", "ㄔㄒㄕ"),
        "frequency": 5500,
        "db": 39,
        "description": "高音的子音",
        "examples": "ㄕ「是」、ㄑ「七」、ㄒ「西」、ㄔ「吃」",
    },
    {
        "rows": ("ㄗㄙㄘ",),
        "frequency": 6600,
        "db": 35,
        "description": "最高音的子音",
        "examples": "ㄙ「四」、ㄘ「菜」、ㄗ「字」",
    },
)

SPEECH_RESULTS = {
    "heard": "可能聽得到",
    "hard": "可能不容易聽到",
    "broken": "無法確定（聽力線在這裡因無反應斷開）",
    "no_mark": "這個頻率沒有標記，無法估計",
}


def _speech_status(marks, group):
    frequency = group["frequency"]
    for lower, upper in pairwise(marks):
        if lower.frequency <= frequency <= upper.frequency:
            # A no-response point breaks the line; its 120 dB is never compared.
            if lower.no_response or upper.no_response:
                return "broken"
            # Straight on the log frequency axis, like the line drawn on the chart.
            along = log2(frequency / lower.frequency) / log2(upper.frequency / lower.frequency)
            line = lower.db + along * (upper.db - lower.db)
            # A threshold is what is heard only half the time, so equal is not heard (ADR 0040).
            return "heard" if group["db"] > line else "hard"
    return "no_mark"


def _speech_stretches(marks):
    pieces = [[]]
    for mark in marks:
        if mark.no_response:
            pieces.append([])
        else:
            pieces[-1].append((mark.frequency, mark.db))
    return [piece for piece in pieces if len(piece) > 1]


def air_marks(points, ear):
    """One ear's air conduction marks in frequency order: all the speech banana reads or draws."""
    return sorted(
        (p for p in points if p.ear == ear and p.conduction == "air"),
        key=lambda p: p.frequency,
    )


def speech_banana(points):
    """{"right": {"results": [...], "stretches": [...]}, "left": {...}} (ADR 0040, spec #436).

    Air conduction only, masked or not. results: one {"status", "text"} per SPEECH_GROUPS entry.
    stretches: the unbroken pieces of the line, each [(frequency, db), ...] of two marks or more.
    """
    points = list(points)
    result = {}
    for ear in ("right", "left"):
        marks = air_marks(points, ear)
        statuses = [_speech_status(marks, group) for group in SPEECH_GROUPS]
        result[ear] = {
            "results": [{"status": s, "text": SPEECH_RESULTS[s]} for s in statuses],
            "stretches": _speech_stretches(marks),
        }
    return result
