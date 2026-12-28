from django.urls import path

from api.views import ApiVersionView

app_name = "api"
urlpatterns = [
    path("v1", ApiVersionView.as_view(), name="version"),
]
