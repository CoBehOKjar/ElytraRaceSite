from django.urls import include, path

from accounts.views import profile, save_timezone
from core import views
from seasons.admin import site

urlpatterns = [
    path("", views.home, name="home"),
    path("profile/", profile, name="profile"),
    path("profile/timezone/", save_timezone, name="save_timezone"),
    path("accounts/", include("allauth.urls")),
    path("admin/", site.urls),
]
