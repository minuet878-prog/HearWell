from urllib.parse import urlencode

from django.templatetags.static import static
from django.urls import reverse

from screening.public_pages import (
    PREVIEW_IMAGE,
    PROTOCOL,
    SITE_DESCRIPTION,
    page_at,
    structured_data_json,
)

# Spec #633 Q5: the pages whose footer link names which one, by its code; every other page is
# named by its kind alone, so no record number or share code goes with it.
NAMED_BY_CODE = {"guide_chapter": "chapter", "qa_answer": "code"}
# A shared report's address is its share code, and a reminder cancel page's its cancel code
# (spec #656): no way back from there, so the code never rides into the feedback pages'
# addresses (cross review of spec #633, P2). The feedback pages themselves also have no way back
# here, or crawlers following the footer link would nest /feedback?page=feedback&next=/feedback...
# without end.
NO_WAY_BACK = {
    "shared_cover",
    "shared_report",
    "reminder_cancel",
    "benefit_reminder_cancel",
    "feedback",
    "feedback_sent",
}


def feedback_link(request):
    """The footer's 意見回饋 link (spec #633, #636): which page it is on (views.feedback turns it
    into words) and the way back to it, which is never kept."""
    match = request.resolver_match
    page = match.url_name if match and match.url_name else ""
    if page in NAMED_BY_CODE:
        page = f"{page}:{match.kwargs[NAMED_BY_CODE[page]]}"
    query = {"page": page}
    if page not in NO_WAY_BACK:
        query["next"] = request.get_full_path()
    query = urlencode(query)
    return {"feedback_url": f"{reverse('feedback')}?{query}"}


def page_head(request):
    """The 公開頁面 being shown, for the layout's title, description and canonical address, and
    what a LINE preview of any page shows (spec #583). public_page is None on every other page,
    which keeps its own title and takes the site's description in its preview."""
    host = f"{PROTOCOL}://{request.get_host()}"
    # Full address, as og:image needs; the static file's name changes with its content.
    preview = {"preview_image_url": f"{host}{static(PREVIEW_IMAGE)}"}
    page = page_at(request.path)
    if page is None:
        return {"public_page": None, "preview_description": SITE_DESCRIPTION, **preview}
    return {
        "public_page": page,
        # The address without query parameters, so /guide?edit=x is not a second page.
        "canonical_url": f"{host}{page.path}",
        "structured_data_json": structured_data_json(page, host),
        "preview_description": page.description,
        **preview,
    }
