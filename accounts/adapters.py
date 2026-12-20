"""Адаптеры django-allauth: вход только через Discord."""

from typing import Any

from allauth.account.adapter import DefaultAccountAdapter
from allauth.socialaccount.adapter import DefaultSocialAccountAdapter
from allauth.socialaccount.models import SocialLogin
from django.http import HttpRequest

from accounts.models import User
from accounts.services import AVAILABLE_NOTIFY_CHANNELS, apply_discord_profile


class AccountAdapter(DefaultAccountAdapter):
    def is_open_for_signup(self, request: HttpRequest) -> bool:
        # Регистрация с паролем закрыта, аккаунт создаётся только при входе через Discord.
        return False


class SocialAccountAdapter(DefaultSocialAccountAdapter):
    def generate_state_param(self, state: dict[str, Any]) -> str:
        # Выбор относится к одной попытке входа, даже если открыто несколько вкладок.
        if self.request:
            channel = self.request.POST.get("notify_channel")
            if channel in AVAILABLE_NOTIFY_CHANNELS:
                state["notify_channel"] = channel
        return super().generate_state_param(state)

    def is_open_for_signup(self, request: HttpRequest, sociallogin: SocialLogin) -> bool:
        return True

    def populate_user(
        self, request: HttpRequest, sociallogin: SocialLogin, data: dict[str, Any]
    ) -> User:
        """Новый игрок: имя и аватар берутся из Discord. Сохранит allauth."""
        user = super().populate_user(request, sociallogin, data)
        apply_discord_profile(user, sociallogin.account.extra_data)
        return user

    def pre_social_login(self, request: HttpRequest, sociallogin: SocialLogin) -> None:
        """Повторный вход: та же запись user, имя и аватар обновляются, если сменились."""
        if not sociallogin.is_existing:
            if sociallogin.user:
                sociallogin.user.notify_channel = sociallogin.state.get(
                    "notify_channel", User.NotifyChannel.SITE
                )
            return
        user = sociallogin.user
        changed = apply_discord_profile(user, sociallogin.account.extra_data)
        if changed:
            user.save(update_fields=changed)
