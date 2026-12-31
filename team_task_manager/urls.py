from django.contrib import admin
from django.urls import include, path
from drf_spectacular.views import SpectacularAPIView, SpectacularSwaggerView

from core.nande_i18n import set_nande_language
from core.views import EcosystemSummaryView, HealthCheckView, HomeView, ReadinessCheckView
from workspaces.views import InvitationAcceptView

urlpatterns = [
    path("i18n/language/", set_nande_language, name="nande-set-language"),
    path("", HomeView.as_view(), name="home"),
    path("healthz/", HealthCheckView.as_view(), name="healthz"),
    path("readyz/", ReadinessCheckView.as_view(), name="readyz"),
    path("ecosystem/summary/", EcosystemSummaryView.as_view(), name="ecosystem-summary"),
    path("accounts/", include("accounts.urls")),
    path(
        "invitations/<uuid:token>/accept/",
        InvitationAcceptView.as_view(),
        name="invitation-accept",
    ),
    path("api/schema/", SpectacularAPIView.as_view(), name="api-schema"),
    path("api/docs/", SpectacularSwaggerView.as_view(url_name="api-schema"), name="api-docs"),
    path("api/", include("api.urls")),
    path("workspaces/", include("workspaces.urls")),
    path("", include("comments.urls")),
    path("", include("projects.urls")),
    path("", include("tasks.urls")),
    path("admin/", admin.site.urls),
]
