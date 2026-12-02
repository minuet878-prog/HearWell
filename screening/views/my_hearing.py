from django.contrib.auth.decorators import login_required
from django.db.models import Prefetch
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone

from screening.audiogram_thumbnail import thumbnail
from screening.care_journey import first_questionnaire_url
from screening.main_flow import get_user_state
from screening.models import AidAndSubsidy, Answer, NormGroup, ReportComparison, shared_days
from screening.questionnaires.ioi_ha import CODE as IOI_HA
from screening.questionnaires.results import GradedResult
from screening.scoring import (
    IOI_HA_ITEM_NAMES,
    IOI_HA_NORMS,
    LOWER_IS_BETTER,
    NORM_COMPARISON_TEXT,
    TREND_STATUS_TEXT,
    change_label_text,
    compare_to_norm,
)
from screening.views.common import (
    FROM_MANAGE,
    FROM_MANAGE_AUDIOGRAMS,
    MANAGE_FROM_AUDIOGRAMS,
    RECENT_SHOWN,
    health_data_page,
    older_fold,
)


def _item_scores(submission):
    return {
        answer.question.question_number: answer.score
        for answer in submission.answers.select_related("question")
    }


def _ioi_ha_chart(records):
    # records: this user's IOI-HA, newest first. Grid row 1 is score 5, row 5 is score 1.
    latest = records[0]
    grouped = latest.norm_group != NormGroup.UNGROUPED
    previous = records[1] if grouped and len(records) > 1 else None
    if previous is not None and previous.norm_group != latest.norm_group:
        previous = None  # another group's band would mislead
    latest_scores = _item_scores(latest)
    previous_scores = _item_scores(previous) if previous else {}
    columns = []
    for number, name in IOI_HA_ITEM_NAMES.items():
        score = latest_scores[number]
        column = {"name": name, "latest_row": 6 - score}
        text = f"{name}：最近一次 {score} 分"
        if previous:
            column["previous_row"] = 6 - previous_scores[number]
            text += f"，上一次 {previous_scores[number]} 分"
        if grouped:
            lower, upper = IOI_HA_NORMS[latest.norm_group][number]
            column["band_rows"] = f"{6 - upper} / {7 - lower}"
            comparison = compare_to_norm(latest.norm_group, number, score)
            text += f"，常模 {lower} 到 {upper} 分，{NORM_COMPARISON_TEXT[comparison]}"
        column["text"] = text
        columns.append(column)
    return {"latest": latest, "previous": previous, "grouped": grouped, "columns": columns}


# 「和上一次比」's extra line when the two records were worn differently (ticket #214). A
# life-impact tab never shows one: it compares records worn the same way.
WEARING_CHANGE_TEXT = {
    (False, True): "上次沒戴、這次有戴助聽器。",
    (True, False): "上次有戴、這次沒戴助聽器。",
}
# Legend order, the template's shape for each status (spec 4b) and its name.
TREND_LEGEND = (
    (False, "unaided", "沒戴助聽器"),
    (True, "aided", "有戴助聽器"),
    (None, "unrecorded", "未記錄"),
)


def _trend_chart(records, since_last, fitted_on):
    # records: one tab's records (HHIE-S, HHIA-S, THI), newest first; since_last: the page's
    # 「和上一次比」 or None; fitted_on: the current pair's fitting day or None (#650).
    # React draws only the chart itself, so the text around it is on the page from the start
    # and nothing below moves when it arrives. The wording is fixed by spec
    # phase9_ui_refresh_2_data.md 4.2.
    latest = records[0]
    definition = latest.questionnaire.definition
    wearing = latest.wearing_hearing_aid
    status = TREND_STATUS_TEXT[wearing]
    if since_last is not None:
        change = None  # 「和上一次比」 above the chart says it (decision 2026-10-22, #162)
    elif len(records) == 1:
        # THI is not a screening (GLOSSARY: 篩檢問卷 is not every questionnaire).
        change = f"再做一次{'篩檢' if definition.life_impact else ''}，就能看到分數的變化。"
    elif wearing is None:
        change = "這筆沒有記錄助聽器，不和其他紀錄比較。"
    else:
        change = f"這是第一筆{status}的紀錄。"
    statuses = {r.wearing_hearing_aid for r in records}
    return {
        "change": change,
        # #650 (spec #644 R2): the chart marks it between its first and last day; the sentence
        # under the chart says it whatever the day.
        "fitted_on": fitted_on,
        "legend": [
            {"shape": shape, "text": text}
            for value, shape, text in TREND_LEGEND
            if value in statuses
        ],
    }


def shows_wearing_comparison(user, questionnaire):
    # The 「比較戴與不戴助聽器」 entry on 我的紀錄 and the result pages (ticket #186): only once
    # this questionnaire has comparable records both with and without a hearing aid.
    comparison = questionnaire.definition.comparison
    if comparison is None:
        return False
    comparable = comparison.records(user.submissions.filter(questionnaire=questionnaire))
    return (
        comparable.filter(wearing_hearing_aid=True).exists()
        and comparable.filter(wearing_hearing_aid=False).exists()
    )


def wearing_pair(user, submission):
    """The result page's 戴上助聽器，差多少？ (the owner's 2026-11-27 walkthrough): this record
    and the newest comparable one worn the other way, as an unsaved pair; None when this record
    cannot be compared or has no such other."""
    comparison = submission.questionnaire.definition.comparison
    if comparison is None or submission.wearing_hearing_aid is None:
        return None
    comparable = comparison.records(user.submissions.filter(questionnaire=submission.questionnaire))
    if not comparable.filter(pk=submission.pk).exists():
        return None
    other = (
        comparable.filter(wearing_hearing_aid=not submission.wearing_hearing_aid)
        .order_by("-created_at", "-id")
        .first()
    )
    if other is None:
        return None
    unaided, aided = (other, submission) if submission.wearing_hearing_aid else (submission, other)
    return ReportComparison(
        user=user, questionnaire=submission.questionnaire, unaided=unaided, aided=aided
    )


@login_required
@health_data_page
def my_hearing(request):
    # SADL's satisfaction score reads submission.answers directly (questionnaires/results.py), so
    # it needs its own prefetch: with_scores() only annotates the score sums.
    answers = Answer.objects.select_related("question")
    submissions = list(
        request.user.submissions.defined()
        .select_related("questionnaire")
        .prefetch_related(Prefetch("answers", queryset=answers))
        .with_scores()
    )
    if not submissions:
        # Ticket #270 (ADR 0019): opened plainly with only audiograms, show those instead of an
        # empty page; the switch's 問卷 link (view=questionnaires) always stays here.
        if request.GET.get("view") != "questionnaires" and request.user.audiograms.exists():
            return redirect("audiogram_list")
        href = first_questionnaire_url(request.user, timezone.localdate())
        context = {"submissions": [], "first_questionnaire_href": href}
        return render(request, "screening/my_hearing.html", context)
    # One tab per questionnaire this user has answered, in questionnaire order (HHIE-S first).
    questionnaires = sorted({s.questionnaire for s in submissions}, key=lambda q: q.id)
    # Default: the newest record's questionnaire; an unknown or empty choice falls back to it.
    current = next(
        (q for q in questionnaires if q.code == request.GET.get("questionnaire")),
        submissions[0].questionnaire,
    )
    records = [s for s in submissions if s.questionnaire_id == current.id]
    # Records sharing a Taipei date with another of this tab show their time too
    # (spec phase9_ui_refresh_2_data.md 4.3).
    days = shared_days(s.created_at for s in records)
    same_day = {s.id for s in records if timezone.localdate(s.created_at) in days}
    # Ticket #162: the same retest reminder as the home page (ADR 0010).
    user_state = get_user_state(request.user, today=timezone.localdate())
    # Ticket #162: a life-impact tab compares its newest record with the one before it worn
    # the same way, as the trend chart does (decision 2026-10-22). Ticket #214: another graded
    # tab (THI) compares it with the record just before, whatever was worn (ADR 0016).
    since_last = None
    if current.definition.result is GradedResult:
        latest = records[0]
        if current.definition.life_impact:
            previous = latest.previous_same_wearing(records[1:])
        else:
            previous = records[1] if len(records) > 1 else None
        if previous is not None:
            since_last = {
                "latest": latest,
                "previous": previous,
                "label": change_label_text(latest.total_answer_score - previous.total_answer_score),
                "lower_is_better": LOWER_IS_BETTER,
                "wearing_change": WEARING_CHANGE_TEXT.get(
                    (previous.wearing_hearing_aid, latest.wearing_hearing_aid)
                ),
            }
    trend_chart = None
    if current.definition.trend_chart:
        # #650: only the current pair's day is kept (spec #644, owner 2026-11-16).
        aids = AidAndSubsidy.for_user(request.user)
        trend_chart = _trend_chart(records, since_last, aids.fitted_on if aids else None)
    return render(
        request,
        "screening/my_hearing.html",
        {
            "submissions": records[:RECENT_SHOWN],
            "older": older_fold(records, lambda s: timezone.localdate(s.created_at), "筆"),
            # #465 (the #464 mockup 1A): 和上一次比 and the trend chart's 最近一次 as one block.
            "score_block": (
                {
                    "latest": records[0],
                    "status": TREND_STATUS_TEXT[records[0].wearing_hearing_aid],
                    "change": trend_chart["change"] if trend_chart else None,
                }
                if since_last or trend_chart
                else None
            ),
            "same_day": same_day,
            "questionnaires": questionnaires,
            "current": current,
            "user_state": user_state,
            "since_last": since_last,
            "show_comparison": shows_wearing_comparison(request.user, current),
            "saved_comparison": request.user.report_comparisons.filter(questionnaire=current)
            .select_related("unaided__questionnaire", "aided__questionnaire")
            .first(),
            "ioi_ha_chart": _ioi_ha_chart(records) if current.code == IOI_HA else None,
            "trend_chart": trend_chart,
        },
    )


# The 管理紀錄 page's anchor of the audiograms' group (spec #829).
MANAGE_AUDIOGRAMS = "manage-audiograms"


def manage_group(questionnaire):
    """The 管理紀錄 page's anchor of this questionnaire's group (spec #829)."""
    return f"manage-{questionnaire.code.lower()}"


@login_required
@health_data_page
def manage(request):
    # Spec #829 (the mockup-records-manage-page's 一 A): every record of the user's own,
    # unfolded, the audiograms' group (#833) then one per questionnaire in 我的紀錄's tab order,
    # each row only to delete.
    audiograms = list(request.user.audiograms.prefetch_related("points"))
    for audiogram in audiograms:
        # From the points already loaded with the list, as the audiogram list: no query per card.
        audiogram.thumbnail = thumbnail(audiogram.points.all())
    answers = Answer.objects.select_related("question")
    submissions = list(
        request.user.submissions.defined()
        .select_related("questionnaire")
        .prefetch_related(Prefetch("answers", queryset=answers))
        .with_scores()
    )
    if not submissions and not audiograms:
        return redirect("my_hearing")
    groups = []
    same_day = set()
    for questionnaire in sorted({s.questionnaire for s in submissions}, key=lambda q: q.id):
        records = [s for s in submissions if s.questionnaire_id == questionnaire.id]
        days = shared_days(s.created_at for s in records)
        same_day |= {s.id for s in records if timezone.localdate(s.created_at) in days}
        groups.append(
            {"id": manage_group(questionnaire), "questionnaire": questionnaire, "records": records}
        )
    # Spec user story 12: opened from the audiogram list, 完成 goes back there, and its confirm
    # pages back to this page opened that way.
    from_audiograms = request.GET.get("from") == MANAGE_FROM_AUDIOGRAMS
    context = {
        "done": reverse("audiogram_list" if from_audiograms else "my_hearing"),
        "delete_from": FROM_MANAGE_AUDIOGRAMS if from_audiograms else FROM_MANAGE,
        "audiograms": audiograms,
        "audiograms_group": MANAGE_AUDIOGRAMS,
        "groups": groups,
        "same_day": same_day,
    }
    return render(request, "screening/records_manage.html", context)
