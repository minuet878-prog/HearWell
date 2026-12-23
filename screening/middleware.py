import secrets

from django.contrib.auth.views import redirect_to_login
from django.urls import reverse

from screening.public_pages import is_public
from screening.views.common import form_page

# Pages a signed-in user may use before agreeing to the privacy notice
# (spec phase7_consent_privacy.md, question 4). Every other page is blocked, so a new
# page is covered without anyone remembering to add it.
# Downloading or deleting one's data is a right, not new processing
# (specs phase7_data_export.md Q5, phase7_account_deletion.md Q4). The family guide holds no
# personal data at all (spec phase8_c1_family_guide.md), and neither do the zone's pages on an
# elder who refuses, on going along to a visit, on what a subsidy still needs and on its deadlines,
# which are for family too and keep nothing (spec #426, #429, #430, #431, #432). The hearing-aid
# guide's chapters show none (spec #218), and keep a 看過 only for a user who has agreed (spec
# #291), so before that they record nothing. Account settings is the way to those two
# rights (spec phase9_ui_refresh_3_structure.md). A shared report is opened by family,
# who may have an account of their own (spec phase8_c1_family_share.md). The Q&A assistant
# reads nobody's records and its answers are the same for everyone (ADR 0032), and family send
# each other its answer links (the owner's call for spec #396, 2026-10-27); typing a question
# there is part of it (#399). The zone's page on how to talk with him came out of the family guide
# with the same words (#469). The forgot-password pages are part of signing in, like the login and
# register pages (owner's acceptance of spec #355, 2026-11-14); so is signing in or up with Google
# or LINE, which makes nothing before the name page (spec #505, #506). The 運作檢查 shows no one's
# data and answers the same for everyone (spec #561). 意見回饋 is open to everyone and kept apart
# from any account (spec #633, ADR 0064), so it is the same before agreeing; 關於聽伴 shows only
# the privacy notice's highlights (#640). A 小卡網址 only sends the scan on to its landing page,
# which the gate then guards as it would anyway, and the cards' print page shows only the cards
# (spec #677). Cancelling the email 重測提醒 from an email's link stops processing, and opens
# without signing in (spec #656 acceptance 39). So does a 確認信's link (security check 2026-11-19),
# which only confirms the email it was sent to. Sending that 確認信 again, from the notice the
# consent page shows right after registering (the owner's 2026-11-27 walkthrough), sends what
# registering already sent, to the same address, at most 3 an hour.
OPEN_PAGES = {
    "index",
    "privacy",
    "consent",
    "add_to_home",
    "login",
    "google_start",
    "google_callback",
    "google_name",
    "google_same_email",
    "line_start",
    "line_callback",
    "line_name",
    "register",
    "password_reset",
    "password_reset_sent",
    "password_reset_confirm",
    "logout",
    "download_my_data",
    "delete_account",
    "account_settings",
    "family_guide",
    "family_talk",
    "family_reluctant",
    "family_hearing_aids",
    "family_visits",
    "family_subsidy_check",
    "family_deadlines",
    "guide_chapter",
    # 補助引導與試算 shows no one's data, as 補助檢核 (#775, ADR 0083); before consent it keeps
    # nothing either (keep_estimate, ADR 0093).
    "guide_subsidy",
    "shared_cover",
    "shared_report",
    "qa_home",
    "qa_topic",
    "qa_answer",
    "qa_search",
    "qa_results",
    "uptime_check",
    "feedback",
    "feedback_sent",
    "about",
    "clinic_card_elder",
    "clinic_card_family",
    "clinic_cards",
    "reminder_cancel",
    "reminder_cancelled",
    "benefit_reminder_cancel",
    "benefit_reminder_cancelled",
    "email_confirm",
    "email_confirm_resend",
}


class ConsentRequiredMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        match = request.resolver_match
        # Namespaced URLs guard themselves: the API with HasConsented, admin and the
        # debug toolbar are staff only.
        if not request.user.is_authenticated or match.namespaces:
            return None
        if match.url_name in OPEN_PAGES or request.user.has_consented():
            return None
        # 確認本人 before deleting the account: without a password it is the only way to delete
        # (spec #505 acceptance 30), and deleting is open before agreeing.
        if match.url_name == "confirm_identity" and request.GET.get("action") == "delete_account":
            return None
        # A form's address takes only POST, and coming back opens it with GET: its page instead.
        if getattr(view_func, "form_address", False):
            return redirect_to_login(form_page(request), reverse("consent"))
        return redirect_to_login(request.get_full_path(), reverse("consent"))


class NotIndexedMiddleware:
    """ADR 0062: every answer but a 公開頁面's tells search engines to keep it out, pages and
    redirects, errors, the API and the admin alike. A view's own stricter header (the shared
    report's nofollow) stays."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        # A public page that answered with anything but itself (an error) is not indexed either.
        if not (response.status_code == 200 and is_public(request.path)):
            response.setdefault("X-Robots-Tag", "noindex")
        return response


class ContentSecurityPolicyMiddleware:
    """Security check 2026-11-19: a page runs only the site's own script files and the inline
    scripts its templates wrote, each marked nonce="{{ request.csp_nonce }}" with this response's
    own nonce, so a script slipped into a page some other way does not run. Styles stay open to
    inline ones: the templates and the emails use style attributes, which a nonce cannot mark."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.csp_nonce = secrets.token_urlsafe(16)
        response = self.get_response(request)
        response["Content-Security-Policy"] = "; ".join(
            (
                "default-src 'self'",
                f"script-src 'self' 'nonce-{request.csp_nonce}'",
                "style-src 'self' 'unsafe-inline'",
                # The stylesheet draws its small marks and arrows as data: images.
                "img-src 'self' data:",
                "object-src 'none'",
                "base-uri 'self'",
                "frame-ancestors 'none'",
            )
        )
        return response
