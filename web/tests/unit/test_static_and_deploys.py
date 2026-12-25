# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Free-tier hygiene in the deploy config (delta 2026-12-09): static files a browser can
keep, the CDN answering /sw.js and friends, and builds only for the project that
changed."""

import json
import os
import re
import subprocess
from pathlib import Path

import pytest
from django.conf import settings
from django.contrib.messages.storage.cookie import CookieStorage
from django.templatetags.static import static
from django.test import Client, override_settings

WEB = Path(__file__).resolve().parents[2]
VERCEL = json.loads((WEB / "vercel.json").read_text(encoding="utf-8"))
AI_VERCEL = json.loads((WEB.parent / "ai" / "vercel.json").read_text(encoding="utf-8"))


@override_settings(GIT_SHA="fe608ffc4b4f")
def test_static_urls_carry_the_deploy() -> None:
    assert static("js/run.js") == "/static/js/run.js?v=fe608ffc4b4f"
    assert static("css/app.css") == "/static/css/app.css?v=fe608ffc4b4f"
    # app.css asks for fonts by plain path; the preload must match it exactly.
    assert static("fonts/geist-latin.woff2") == "/static/fonts/geist-latin.woff2"


@override_settings(GIT_SHA="local")
def test_static_urls_stay_plain_locally() -> None:
    assert static("js/run.js") == "/static/js/run.js"


def test_only_versioned_static_urls_are_kept_a_year() -> None:
    rules = {(rule["source"], json.dumps(rule.get("has"))): rule for rule in VERCEL["headers"]}
    versioned = rules[("/static/(.*)", json.dumps([{"type": "query", "key": "v"}]))]
    assert versioned["headers"] == [
        {"key": "Cache-Control", "value": "public, max-age=31536000, immutable"}
    ]
    assert all(
        "immutable" not in header["value"]
        for rule in VERCEL["headers"]
        if rule is not versioned
        for header in rule["headers"]
    )


def test_the_cdn_answers_files_browsers_ask_for_at_the_root() -> None:
    for rewrite in VERCEL["rewrites"]:
        assert rewrite["destination"].startswith("/static/"), rewrite
        if rewrite["source"] != "/":  # the landing page is written by the build
            assert (WEB / rewrite["destination"].lstrip("/")).is_file(), rewrite
    assert {rewrite["source"] for rewrite in VERCEL["rewrites"]} >= {
        "/sw.js",
        "/robots.txt",
        "/favicon.ico",
    }


def test_the_cdn_answers_the_home_page_only_for_a_plain_signed_out_visit() -> None:
    # A session, a message waiting to be shown ("Everything is deleted") or a page to
    # go on to after signing in: those need Django.
    (rewrite,) = [rule for rule in VERCEL["rewrites"] if rule["source"] == "/"]
    assert rewrite["destination"] == "/static/landing.html"
    assert {(m["type"], m["key"]) for m in rewrite["missing"]} == {
        ("cookie", settings.SESSION_COOKIE_NAME),
        ("cookie", CookieStorage.cookie_name),
        ("query", "next"),
    }


def test_the_landing_page_has_the_same_headers_from_the_cdn(client: Client) -> None:
    (rewrite,) = [rule for rule in VERCEL["rewrites"] if rule["source"] == "/"]
    (rule,) = [rule for rule in VERCEL["headers"] if rule["source"] == "/"]
    assert rule["missing"] == rewrite["missing"]  # else a page could go without them
    ours = {header["key"]: header["value"] for header in rule["headers"]}
    django = dict(client.get("/").headers)
    for name in ("Content-Type", "Content-Length", "Vary", "Server-Timing", "X-Request-Id"):
        django.pop(name, None)
    # The landing page never talks to the AI service, so its policy doesn't allow it.
    django["Content-Security-Policy"] = re.sub(
        r"(?<=connect-src 'self')[^;]+", "", django["Content-Security-Policy"]
    )
    assert ours == django


@pytest.mark.parametrize("config", [VERCEL, AI_VERCEL], ids=["web", "ai"])
def test_only_main_deploys_and_only_when_its_folder_changed(config: dict) -> None:
    assert config["git"] == {"deploymentEnabled": {"*": False, "main": True}}
    command = config["ignoreCommand"]
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"],  # noqa: S607
        cwd=WEB,
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    if not head:
        pytest.skip("not a git checkout")

    def exit_code(previous: str) -> int:
        env = {**os.environ, "VERCEL_GIT_PREVIOUS_SHA": previous, "VERCEL_GIT_COMMIT_SHA": head}
        shell = ["sh", "-c", command]  # Vercel runs the command with a shell too
        return subprocess.run(shell, cwd=WEB, env=env, check=False).returncode  # noqa: S603

    # Exit 1 builds. With no previous deploy, or a redeploy of the same commit, or a
    # commit git doesn't know (Vercel clones 10 deep), it always builds.
    assert exit_code("") == 1
    assert exit_code(head) == 1
    assert exit_code("0" * 40) == 1
