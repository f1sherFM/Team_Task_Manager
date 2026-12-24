from urllib.parse import urlencode, urlsplit, urlunsplit

from django.http import HttpResponse
from django.urls import Resolver404, resolve, reverse
from django.utils.http import url_has_allowed_host_and_scheme

# HTMX actions can only return fragments or accept POST. A login redirect must
# navigate back to a real page, never replay a mutation with a GET.
FULL_PAGE_ROUTES = {
    "home",
    "workspace-list",
    "workspace-detail",
    "workspace-project-list",
    "project-detail",
    "project-task-list",
    "task-detail",
    "task-edit",
    "workspace-members",
    "workspace-activity",
}


def _local_page_url(request, url):
    if not url or not url_has_allowed_host_and_scheme(
        url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return None
    try:
        parts = urlsplit(url)
        # Never turn an absolute same-origin URL into a protocol-relative URL.
        if not parts.path.startswith("/") or parts.path.startswith("//"):
            return None
        if resolve(parts.path).url_name not in FULL_PAGE_ROUTES:
            return None
    except (Resolver404, ValueError):
        return None
    return urlunsplit(("", "", parts.path, parts.query, ""))


def _return_page(request):
    current_page = _local_page_url(request, request.headers.get("HX-Current-URL", ""))
    if current_page:
        return current_page

    if request.method == "GET":
        request_page = _local_page_url(request, request.get_full_path())
        if request_page:
            return request_page

    match = request.resolver_match
    route_kwargs = match.kwargs if match else {}
    if "workspace_slug" in route_kwargs and "project_slug" in route_kwargs:
        project_kwargs = {
            key: route_kwargs[key] for key in ("workspace_slug", "project_slug")
        }
        if "task_slug" in route_kwargs:
            return reverse(
                "task-detail", kwargs={**project_kwargs, "task_slug": route_kwargs["task_slug"]}
            )
        return reverse("project-task-list", kwargs=project_kwargs)
    return reverse("home")


class HtmxSessionExpiryMiddleware:
    """Redirect expired HTMX sessions to login without swapping login HTML.

    Return only to a validated, local, full GET page. Authenticated errors
    remain unchanged so the client can show the error without losing its page.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)

        if (
            request.headers.get("HX-Request") != "true"
            or request.headers.get("HX-History-Restore-Request") == "true"
            or request.user.is_authenticated
        ):
            return response

        login_path = reverse("login")
        location = response.get("Location", "")
        try:
            is_login_redirect = (
                response.status_code in (301, 302, 303, 307, 308)
                and urlsplit(location).path == login_path
            )
        except ValueError:
            is_login_redirect = False
        if is_login_redirect or response.status_code in (401, 403):
            htmx_response = HttpResponse(status=200)
            query = urlencode({"next": _return_page(request)})
            htmx_response["HX-Redirect"] = f"{login_path}?{query}"
            return htmx_response
        return response
