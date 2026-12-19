from django.contrib import admin
from django.urls import include, path

from accounts.views import profile
from core import views

urlpatterns = [
    path("", views.home, name="home"),
    path("profile/", profile, name="profile"),
    path("accounts/", include("allauth.urls")),
    path("admin/", admin.site.urls),
]
