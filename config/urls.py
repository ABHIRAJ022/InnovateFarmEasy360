from django.conf import settings
from django.contrib import admin
from django.contrib.staticfiles.views import serve as serve_static_file
from django.urls import include, path, re_path
from django.views.i18n import set_language

from market import views

urlpatterns = [
    path("admin/", admin.site.urls),
    path("i18n/setlang/", set_language, name="set_language"),
    path("health/", views.health, name="health"),
    path("favicon.ico", views.favicon, name="favicon"),
    path("", include("market.urls")),
]

# `runserver` skips static files when DEBUG=False. Serve finder assets locally;
# Vercel publishes STATIC_ROOT through its CDN instead.
if not settings.VERCEL_DEPLOYMENT:
    urlpatterns.insert(
        0,
        re_path(r"^static/(?P<path>.*)$", serve_static_file, {"insecure": True}),
    )

handler404 = "market.views.not_found"
handler500 = "market.views.server_error"
