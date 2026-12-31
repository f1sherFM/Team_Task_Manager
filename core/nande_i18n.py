"""Shared NANDE language selection; keep identical across products."""

from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from django.conf import settings
from django.http import HttpResponseBadRequest, HttpResponseRedirect
from django.middleware.locale import LocaleMiddleware
from django.utils import translation
from django.utils.cache import patch_vary_headers
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.http import require_POST

SUPPORTED_LANGUAGES = ("en", "ru")
# Localize browser UI, not machine-oriented endpoint contracts.
MACHINE_PATHS = ("/api", "/healthz", "/readyz", "/ecosystem/summary", "/static", "/media")


def language_code():
    """Normalize en-us/ru-ru defaults for the two explicit choices."""
    language = (translation.get_language() or settings.LANGUAGE_CODE).split("-")[0]
    return language if language in SUPPORTED_LANGUAGES else "en"


def _machine_path(request):
    path = request.path_info
    return any(path == prefix or path.startswith(prefix + "/") for prefix in MACHINE_PATHS)


def _language_cookie(response, language):
    response.set_cookie(
        settings.LANGUAGE_COOKIE_NAME,
        language,
        max_age=settings.LANGUAGE_COOKIE_AGE,
        path=settings.LANGUAGE_COOKIE_PATH,
        domain=settings.LANGUAGE_COOKIE_DOMAIN,
        secure=settings.LANGUAGE_COOKIE_SECURE,
        httponly=settings.LANGUAGE_COOKIE_HTTPONLY,
        samesite=settings.LANGUAGE_COOKIE_SAMESITE,
    )
    patch_vary_headers(response, ("Cookie",))


def url_with_language(url, language=None):
    """Add only a normalized language to the configured destination URL."""
    language = language if language in SUPPORTED_LANGUAGES else language_code()
    try:
        parts = urlsplit(url)
        query = [
            (key, value)
            for key, value in parse_qsl(parts.query, keep_blank_values=True)
            if key != "lang"
        ]
        query.append(("lang", language))
        return urlunsplit(parts._replace(query=urlencode(query)))
    except ValueError:
        # Keep a malformed deployment setting unchanged rather than failing every UI page.
        return url


def _without_nested_language(value, request):
    hosts = {request.get_host()} if request is not None else set()
    if not url_has_allowed_host_and_scheme(
        value, allowed_hosts=hosts, require_https=request.is_secure() if request else False
    ):
        return value
    try:
        nested = urlsplit(value)
    except ValueError:
        return value
    if not nested.path.startswith("/") or nested.path.startswith("//") or "\\" in nested.path:
        return value
    query = [
        (key, val) for key, val in parse_qsl(nested.query, keep_blank_values=True) if key != "lang"
    ]
    return urlunsplit(nested._replace(query=urlencode(query)))


def without_language(url, request=None):
    """Remove stale overrides, including one validated login next URL."""
    try:
        parts = urlsplit(url)
        query = [
            (key, _without_nested_language(value, request) if key == "next" else value)
            for key, value in parse_qsl(parts.query, keep_blank_values=True)
            if key != "lang"
        ]
        return urlunsplit(parts._replace(query=urlencode(query)))
    except ValueError:
        return "/"


def _safe_next(request, url):
    if not url or not url_has_allowed_host_and_scheme(
        url, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return "/"
    try:
        parts = urlsplit(url)
    except ValueError:
        return "/"
    # Even same-host absolute URLs must have a valid local absolute path.
    if not parts.path.startswith("/") or parts.path.startswith("//") or "\\" in parts.path:
        return "/"
    local = without_language(
        urlunsplit(("", "", parts.path, parts.query, parts.fragment)), request=request
    )
    if not url_has_allowed_host_and_scheme(
        local, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return "/"
    return local


class NandeLocaleMiddleware(LocaleMiddleware):
    """Django locale negotiation plus an explicit cross-app link preference."""

    def process_request(self, request):
        request._nande_machine_path = _machine_path(request)
        if request._nande_machine_path:
            # Explicitly reset any locale inherited in a reused worker context.
            translation.activate(settings.LANGUAGE_CODE)
            return
        super().process_request(request)
        # One exact language selection; never honor query language on mutations.
        values = request.GET.getlist("lang")
        if (
            request.method in ("GET", "HEAD")
            and request.accepts("text/html")
            and len(values) == 1
            and values[0] in SUPPORTED_LANGUAGES
        ):
            translation.activate(values[0])
            request.LANGUAGE_CODE = values[0]
            request._nande_selected_language = values[0]

    def process_response(self, request, response):
        if getattr(request, "_nande_machine_path", False):
            return response
        response = super().process_response(request, response)
        patch_vary_headers(response, ("Cookie",))
        selected = getattr(request, "_nande_selected_language", None)
        if selected and request.COOKIES.get(settings.LANGUAGE_COOKIE_NAME) != selected:
            _language_cookie(response, selected)
        return response


@require_POST
@csrf_protect
def set_nande_language(request):
    """Select one of the two supported languages; safe same-host redirect only."""
    values = request.POST.getlist("language")
    if len(values) != 1 or values[0] not in SUPPORTED_LANGUAGES:
        return HttpResponseBadRequest(translation.gettext("Unsupported language."))
    response = HttpResponseRedirect(_safe_next(request, request.POST.get("next", "/")))
    _language_cookie(response, values[0])
    translation.activate(values[0])
    request.LANGUAGE_CODE = values[0]
    return response
