from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),
    path("", include("core.urls")),
    path("", include("accounts.urls")),
    path("", include("employees.urls")),
    path("", include("payroll.urls")),
    path("", include("finance.urls")),
    path("", include("payments.urls")),
    path("", include("documents.urls")),
    path("", include("chat.urls")),
    path("", include("assets.urls")),
    path("", include("leaves.urls")),
    path("", include("accounting.urls")),
    path("", include("budgets.urls")),
]

if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)

handler403 = "core.views.forbidden"
