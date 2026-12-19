from django.urls import include, path

from accounts.views import profile
from core import views
from seasons.admin import site

urlpatterns = [
    path("", views.home, name="home"),
    path("profile/", profile, name="profile"),
    path("accounts/", include("allauth.urls")),
    path("admin/", site.urls),
]
