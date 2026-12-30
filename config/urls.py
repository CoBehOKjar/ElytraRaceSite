from django.urls import include, path

from accounts.views import (
    delete_data,
    link_minecraft,
    microsoft_callback,
    minecraft_skin,
    notification_count,
    notifications,
    player_skin,
    profile,
    read_notification,
    save_notify_channel,
    save_timezone,
    search_minecraft,
    unlink_minecraft,
    verify_minecraft,
)
from core import views
from seasons import views as season_views
from seasons.admin import site
from teams.views import (
    team_access,
    team_add,
    team_create,
    team_delete,
    team_edit,
    team_game_role,
    team_invites,
    team_join,
    team_kick,
    team_leave,
    team_move,
    team_requests,
    team_revoke_invite,
    team_swap_roles,
)

urlpatterns = [
    path("api/", include("api.urls")),
    path("", views.home, name="home"),
    path("rules/", views.rules, name="rules"),
    path("rules/history/", views.rules_history, name="rules_history"),
    path("rules/edit/", views.rules_edit, name="rules_edit"),
    path("rules/mentions/", views.rules_mentions, name="rules_mentions"),
    path("seasons/", season_views.season_list, name="season_list"),
    path("seasons/<int:season_id>/", season_views.season_detail, name="season_detail"),
    path(
        "seasons/<int:season_id>/results.csv",
        season_views.season_results_csv,
        name="season_results_csv",
    ),
    path(
        "seasons/<int:season_id>/races/<int:race_id>/", season_views.race_detail, name="race_detail"
    ),
    path(
        "seasons/<int:season_id>/races/<int:race_id>/results.csv",
        season_views.race_results_csv,
        name="race_results_csv",
    ),
    path("races/<int:race_id>/track.webp", season_views.track_image, name="track_image"),
    path("seasons/<int:season_id>/teams/new/", team_create, name="team_create"),
    path("seasons/<int:season_id>/teams/<int:team_id>/edit/", team_edit, name="team_edit"),
    path("seasons/<int:season_id>/teams/<int:team_id>/delete/", team_delete, name="team_delete"),
    path("seasons/<int:season_id>/teams/<int:team_id>/access/", team_access, name="team_access"),
    path("seasons/<int:season_id>/teams/<int:team_id>/add/", team_add, name="team_add"),
    path(
        "seasons/<int:season_id>/teams/<int:team_id>/races/<int:race_id>/requests/",
        team_requests,
        name="team_requests",
    ),
    path("seasons/<int:season_id>/teams/<int:team_id>/invites/", team_invites, name="team_invites"),
    path(
        "seasons/<int:season_id>/teams/<int:team_id>/invites/<int:invite_id>/revoke/",
        team_revoke_invite,
        name="team_revoke_invite",
    ),
    path("seasons/<int:season_id>/teams/<int:team_id>/join/", team_join, name="team_join"),
    path(
        "seasons/<int:season_id>/teams/<int:team_id>/swap/", team_swap_roles, name="team_swap_roles"
    ),
    path("seasons/<int:season_id>/teams/<int:team_id>/leave/", team_leave, name="team_leave"),
    path(
        "seasons/<int:season_id>/teams/<int:team_id>/members/<int:member_id>/kick/",
        team_kick,
        name="team_kick",
    ),
    path(
        "seasons/<int:season_id>/teams/<int:team_id>/members/<int:member_id>/move/",
        team_move,
        name="team_move",
    ),
    path(
        "seasons/<int:season_id>/teams/<int:team_id>/members/<int:member_id>/role/",
        team_game_role,
        name="team_game_role",
    ),
    path("notifications/", notifications, name="notifications"),
    path("notifications/count/", notification_count, name="notification_count"),
    path("notifications/<int:notification_id>/read/", read_notification, name="read_notification"),
    path("profile/", profile, name="profile"),
    path("profile/delete/", delete_data, name="delete_data"),
    path("profile/notifications/", save_notify_channel, name="save_notify_channel"),
    path("profile/timezone/", save_timezone, name="save_timezone"),
    path("profile/minecraft/search/", search_minecraft, name="search_minecraft"),
    path("profile/minecraft/link/", link_minecraft, name="link_minecraft"),
    path("profile/minecraft/unlink/", unlink_minecraft, name="unlink_minecraft"),
    path("profile/minecraft/verify/", verify_minecraft, name="verify_minecraft"),
    path("profile/minecraft/microsoft/callback/", microsoft_callback, name="microsoft_callback"),
    path("profile/minecraft/skin/", minecraft_skin, name="minecraft_skin"),
    path("minecraft/heads/<str:reference>/", player_skin, name="player_skin"),
    path("accounts/", include("allauth.urls")),
    path("staff/", include("core.staff")),
    path("admin/", site.urls),
]
