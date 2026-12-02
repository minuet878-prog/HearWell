import re
from functools import wraps

from django.contrib.auth.views import redirect_to_login
from django.shortcuts import render
from django.urls import reverse
from django.utils.cache import add_never_cache_headers
from django.utils.http import url_has_allowed_host_and_scheme, urlencode
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from screening import oidc
from screening.models import Submission

# Spec #741's 實作中本人補充 (2026-11-21): the record whose answers this session has just sent,
# from the answer page (the API) or the web form, taken by the next result page opened. Only that
# record's page then shows the green line and 做完了; opened again later, 這是您這一次的結果.
# In the session, so no address can bring it back; logging out or in as someone else empties it.
JUST_SAVED = "screening.just_saved"


def safe_next(request):
    # Only same-site URLs; anything else is treated as no next (open redirect guard).
    next_url = request.POST.get("next") or request.GET.get("next", "")
    if url_has_allowed_host_and_scheme(
        next_url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return next_url
    return ""


# Spec #829 user story 12: the 管理紀錄 page opened from the audiogram list's 管理
# (from=audiograms) sends 完成 back there; its confirm pages carry that side as
# from=manage-audiograms, and come back to the page opened that way.
MANAGE_FROM_AUDIOGRAMS = "audiograms"
FROM_MANAGE = "manage"
FROM_MANAGE_AUDIOGRAMS = "manage-audiograms"
MANAGE_ORIGINS = {FROM_MANAGE: "", FROM_MANAGE_AUDIOGRAMS: f"?from={MANAGE_FROM_AUDIOGRAMS}"}


def _back_to_manage(request, group):
    url = reverse("records_manage") + MANAGE_ORIGINS[request.GET.get("from")]
    return f"{url}#{group}" if group else url


def _back_to_blocked(request, group):
    # #834: back to the 還不能刪除 page of record= (the user's own offered record, else the
    # default), opened from where back= says.
    record = request.GET.get("record", "")
    if not (record.isascii() and record.isdecimal()):
        return None
    original = Submission.objects.defined().filter(pk=record, user=request.user).first()
    if original is None:
        return None
    url = reverse("submission_delete", args=[original.id])
    back = request.GET.get("back")
    return f"{url}?from={back}" if back in MANAGE_ORIGINS else url


# Spec #829: a delete confirm page's from= (where it was opened) and where its 取消 and a
# deletion go back to. Only these values count; the address is built here, never taken from the
# request (open redirect guard).
DELETE_ORIGINS = {
    FROM_MANAGE: _back_to_manage,
    FROM_MANAGE_AUDIOGRAMS: _back_to_manage,
    "blocked": _back_to_blocked,
}
# An audiogram's confirm page is opened only from the 管理紀錄 page (or its own page).
AUDIOGRAM_DELETE_ORIGINS = {origin: DELETE_ORIGINS[origin] for origin in MANAGE_ORIGINS}


def from_blocked(request, submission):
    """The query a blocking IOI-HA's 刪除這筆 carries on submission's 還不能刪除 page (#834): its
    confirm page comes back here, to this page opened from where it was."""
    query = {"from": "blocked", "record": submission.id}
    if request.GET.get("from") in MANAGE_ORIGINS:
        query["back"] = request.GET["from"]
    return f"?{urlencode(query)}"


def delete_origin(request, group, origins=DELETE_ORIGINS):
    """Where a delete confirm page goes back to by its from=, or None for the page's own default.
    group: the 管理紀錄 page's anchor of the record's group; None when that group is gone.
    origins: the from= values this confirm page takes."""
    back = origins.get(request.GET.get("from"))
    return back(request, group) if back else None


def form_address(view):
    """A form's address, not a page: signed in and POST only (in place of login_required and
    require_http_methods). The login and consent page send on to the page the form was on (its
    next), else the home page, not here: coming back opens the address with GET, which is 405
    (tingpal.tw, 2026-11-13: a tick on the home page before agreeing to the new version)."""
    view = require_http_methods(["POST"])(view)

    @wraps(view)
    def signed_in_only(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect_to_login(form_page(request))
        return view(request, *args, **kwargs)

    signed_in_only.form_address = True
    return signed_in_only


def form_page(request):
    """The page a form_address's form was on, to come back to."""
    return safe_next(request) or reverse("index")


def health_data_page(view):
    """Mark a 健康資料頁面 (GLOSSARY.md): never cached, so after logging out on a shared computer
    the back button cannot show it again (#182). test_standards checks every logged-in view."""
    view = never_cache(view)
    view.health_data_page = True
    return view


# #465 (the #464 mockup 8A, 8E): 我的紀錄 lists the newest this many records of a tab, or
# audiograms, and folds the older ones under 「看以前的 N 筆／張」.
RECENT_SHOWN = 3


def older_fold(rows, day, unit):
    """The rows past the newest RECENT_SHOWN (rows: newest first), the fold's title (a draft)
    and the first to last day folded; None when nothing is folded. day: a row's date."""
    older = rows[RECENT_SHOWN:]
    if not older:
        return None
    return {
        "rows": older,
        "title": f"看以前的 {len(older)} {unit}",
        "dates": f"{day(older[-1]):%Y/%m/%d} 到 {day(older[0]):%Y/%m/%d}",
    }


# Spec #505, #506: why a Google or LINE trip did not end signed in, said once on the login or
# register page.
SIGN_IN_ERROR = "screening.sign_in_error"


# LINE publishes no User-Agent format (looked up 2026-11-13; login-research.md section 9). LINE's
# own LIFF SDK decides "is this LINE's browser" with exactly this pattern: @liff/util 2.32.0
# (npm, published 2026-11-09), isLINEBrowser = /Line\/\d+\.\d+\.\d+/ (isLIFFBrowser adds " LIFF").
# Strings seen in the wild, both covered:
#   iOS (Classmethod, 2025-08-18): "... Mobile/15E148 Safari Line/15.12.1"
#   Android (ua-parser-js 2.0.10 test data): "... Mobile Safari/537.36 Line/6.5.1/IAB"
# It also matches the LIFF browser, where Google is just as blocked. Case-sensitive, as in LIFF.
LINE_USER_AGENT = re.compile(r"Line/\d+\.\d+\.\d+")


def is_line_in_app_browser(request):
    """True when the page was opened inside LINE, where Google refuses to sign in (an embedded
    web view, Google's disallowed_useragent). The login, register and save card pages and the
    LINE spec (#506) all ask here."""
    return bool(LINE_USER_AGENT.search(request.headers.get("user-agent", "")))


def works_here(request, provider):
    """Whether a provider's button can be offered on this page: its keys are set, and it is not
    Google inside LINE, where Google refuses to sign in (#505 acceptance 3); LINE works there as
    anywhere. The one place this rule is written."""
    if provider == "google" and is_line_in_app_browser(request):
        return False
    return oidc.enabled(provider)


def provider_logo(provider):
    """The template that draws a provider's icon, for a button or a row."""
    return f"screening/{provider}_logo.html"


def sign_in_choices(request):
    """What the login and register pages show around the password form: above it the LINE and
    the Google button, each when set up, but inside LINE no Google: a way out to Safari or Chrome
    under the form instead (#506, the #539 mockup D3); and the error a trip came back with (taken
    out, so said once)."""
    return {
        "line_sign_in": works_here(request, "line"),
        "google_sign_in": works_here(request, "google"),
        "open_outside_url": line_way_out(request) if oidc.enabled("google") else "",
        "sign_in_error": request.session.pop(SIGN_IN_ERROR, ""),
    }


def line_way_out(request):
    """Inside LINE, the open-in-Safari-or-Chrome URL that takes a Google button's place on a
    page; empty anywhere else (#511: account settings, the confirm and delete pages)."""
    return open_outside_url(request) if is_line_in_app_browser(request) else ""


def open_outside_url(request):
    """This page again with LINE's openExternalBrowser=1, which makes LINE open it in Safari or
    Chrome instead of its own browser (login-research.md L10); the page's own query is kept."""
    query = request.GET.copy()
    query["openExternalBrowser"] = "1"
    return f"{request.path}?{query.urlencode()}"


def email_link_page(request, template, context=None, status=200):
    # Opened from an email without signing in, as a shared report is (reports._family_page): it
    # names the account, so never cached, indexed, or referred on (spec #656 acceptance 39).
    response = render(request, template, context, status=status)
    add_never_cache_headers(response)
    response["X-Robots-Tag"] = "noindex, nofollow"
    response["Referrer-Policy"] = "no-referrer"
    return response
