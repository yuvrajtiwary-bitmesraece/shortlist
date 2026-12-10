# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from allauth.socialaccount.adapter import DefaultSocialAccountAdapter
from allauth.socialaccount.models import SocialApp
from django.conf import settings
from django.http import HttpRequest


class SocialAccountAdapter(DefaultSocialAccountAdapter):
    """Google's OAuth client comes from settings (environment variables), never the database.

    allauth normally also reads its SocialApp table, which costs a database query on
    every page that shows a "Sign in with Google" button, including the anonymous
    landing page. Building the app from settings alone removes that query.
    """

    def list_apps(
        self, request: HttpRequest | None, provider: str | None = None, client_id: str | None = None
    ) -> list[SocialApp]:
        apps: list[SocialApp] = []
        for provider_id, config in settings.SOCIALACCOUNT_PROVIDERS.items():
            for app_config in config.get("APPS", []):
                app = SocialApp(
                    provider=provider_id,
                    name=provider_id.title(),
                    client_id=app_config["client_id"],
                    secret=app_config["secret"],
                    key=app_config.get("key", ""),
                )
                if provider and provider != provider_id:
                    continue
                if client_id and client_id != app.client_id:
                    continue
                apps.append(app)
        return apps
