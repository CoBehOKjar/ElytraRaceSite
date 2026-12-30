from django.urls import path

from api import views

app_name = "api"
urlpatterns = [
    path("v1", views.ApiVersionView.as_view(), name="version"),
    path(
        "v1/seasons/<int:season_id>/status", views.SeasonStatusView.as_view(), name="season_status"
    ),
    path("v1/races/<int:race_id>/status", views.RaceStatusView.as_view(), name="race_status"),
    path("v1/seasons", views.SeasonList.as_view(), name="seasons"),
    path("v1/seasons/<int:season_id>/races", views.RaceList.as_view(), name="races"),
    path("v1/seasons/<int:season_id>/teams", views.TeamList.as_view(), name="teams"),
    path(
        "v1/seasons/<int:season_id>/participants",
        views.ParticipantList.as_view(),
        name="participants",
    ),
    path("v1/races/<int:race_id>/results", views.RaceResultList.as_view(), name="results"),
]
