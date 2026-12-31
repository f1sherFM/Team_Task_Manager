from django.conf import settings
from django.utils.translation import gettext as _

from .nande_i18n import language_code, url_with_language, without_language


def ecosystem(request):
    labels = {
        "dev_dashboard": _("Home"),
        "knowledge_system": _("Knowledge"),
        "knowledge_base": _("Base"),
        "team_task_manager": _("Tasks"),
    }
    language = language_code()
    return {
        # The existing raw values remain available to non-navigation consumers.
        "ecosystem_apps": settings.ECOSYSTEM_APPS,
        "ecosystem_current_service": settings.ECOSYSTEM_CURRENT_SERVICE,
        "ecosystem_urls": settings.ECOSYSTEM_URLS,
        "ecosystem_localized_apps": [
            {
                **app,
                "label": labels.get(app["id"], app["label"]),
                "url": url_with_language(app["url"], language),
            }
            for app in settings.ECOSYSTEM_APPS
        ],
        "ecosystem_home_url": url_with_language(settings.ECOSYSTEM_URLS["dev_dashboard"], language),
        "nande_language_code": language,
        "nande_language_next": without_language(request.get_full_path(), request=request),
    }
