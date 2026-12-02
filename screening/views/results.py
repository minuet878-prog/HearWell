from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from screening.care_journey import next_step
from screening.main_flow import get_user_state
from screening.models import RetestReminder, Submission, shared_days
from screening.views.common import JUST_SAVED, delete_origin, from_blocked, health_data_page
from screening.views.my_hearing import manage_group, shows_wearing_comparison, wearing_pair


@login_required
@health_data_page
def submission_result(request, submission_id):
    submission = get_object_or_404(
        Submission.objects.defined(), pk=submission_id, user=request.user
    )
    result = submission.result
    just_saved = request.session.pop(JUST_SAVED, None) == submission.pk
    # #455 (ADR 0044): the 照顧旅程's 現在這一步, by the user's state now, not this record's.
    suggested = next_step(request.user, timezone.localdate())
    shared = {
        "submission": submission,
        "just_saved": just_saved,
        "show_comparison": shows_wearing_comparison(request.user, submission.questionnaire),
        "comparison_pair": wearing_pair(request.user, submission),
        "next_step": suggested,
        "retest_reminder": _retest_reminder(request.user, submission),
    }
    return render(request, result.page_template, shared | result.page_context())


def _retest_reminder(user, submission):
    # #661 (spec #656 acceptance 12-15): the email 重測提醒 block, on life-impact result pages
    # only (not THI's or IOI-HA's); while off, the next date by the home page's own reckoning.
    if not submission.questionnaire.definition.life_impact:
        return None
    if RetestReminder.objects.filter(user=user, enabled=True).exists():
        return {"on": True}
    state = get_user_state(user, timezone.localdate())
    return {"on": False, "next_date": state.next_suggested_date}


@login_required
@require_http_methods(["GET", "POST"])
@health_data_page
def submission_delete(request, submission_id):
    # Spec #794 (the #795 mockup): one record of the user's own, found as its result page finds
    # it; GET asks first, POST deletes it for good.
    submission = get_object_or_404(
        Submission.objects.defined(), pk=submission_id, user=request.user
    )
    questionnaire = submission.questionnaire
    # As 我的紀錄's tab of this questionnaire: the time too when another record shares its date.
    same_questionnaire = request.user.submissions.defined().filter(questionnaire=questionnaire)
    moment = timezone.localtime(submission.created_at)
    if moment.date() in shared_days(same_questionnaire.values_list("created_at", flat=True)):
        when = f"{moment:%Y/%m/%d %H:%M}"
    else:
        when = f"{moment:%Y/%m/%d}"
    # Spec #829: from the 管理紀錄 page, 取消 and deleting go back to its group there; otherwise
    # 取消 goes back to the result page.
    group = manage_group(questionnaire)
    cancel = delete_origin(request, group) or reverse("result", args=[submission.id])
    if request.method == "POST" and submission.delete_record():
        name = f"{questionnaire.definition.topic}（{questionnaire.questionnaire_name}）"
        messages.success(request, f"已刪除 {when} 的「{name}」紀錄。")
        # Back to this questionnaire's tab (or group); with none of it left, 我的紀錄 as it opens
        # by itself (or the 管理紀錄 page's top, which goes on to 我的紀錄 when nothing is left).
        if same_questionnaire.exists():
            tab = f"{reverse('my_hearing')}?questionnaire={questionnaire.code}"
            return redirect(delete_origin(request, group) or tab)
        return redirect(delete_origin(request, None) or "my_hearing")
    # A GET, or a POST that deleted nothing: the page as the record stands now (#799).
    deletion = submission.deletion()
    blocked_days = shared_days(record.created_at for record in deletion.blocked_by)
    blocked_same_day = {
        record.id
        for record in deletion.blocked_by
        if timezone.localdate(record.created_at) in blocked_days
    }
    return render(
        request,
        "screening/submission_delete.html",
        {
            "submission": submission,
            "when": when,
            "deletion": deletion,
            "blocked_same_day": blocked_same_day,
            "cancel": cancel,
            "from_blocked": from_blocked(request, submission),
        },
    )
