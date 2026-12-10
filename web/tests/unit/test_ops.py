# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from unittest import mock

from django.db import DatabaseError
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.test import Client, RequestFactory

from shortlist.common.ids import uuid7
from shortlist.ops.middleware import (
    PERMISSIONS_POLICY,
    SPECULATION_RULES_HEADER,
    PermissionsPolicyMiddleware,
    ServerTimingMiddleware,
    SpeculationRulesMiddleware,
    _QueryTimer,
)


def test_query_timer_counts_queries_and_time() -> None:
    timer = _QueryTimer()

    def execute(sql: str, params: object, many: bool, context: object) -> str:
        return "rows"

    assert timer(execute, "SELECT 1", None, False, {}) == "rows"
    assert timer(execute, "SELECT 2", None, False, {}) == "rows"
    assert timer.count == 2
    assert timer.seconds >= 0


def test_server_timing_header_format(rf: RequestFactory) -> None:
    def view(request: HttpRequest) -> HttpResponse:
        return HttpResponse("ok")

    response = ServerTimingMiddleware(view)(rf.get("/"))
    db_part, total_part = response["Server-Timing"].split(", ")
    assert db_part.startswith("db;dur=") and db_part.endswith('desc="0 queries"')
    assert total_part.startswith("total;dur=")


def test_every_page_turns_off_browser_features_it_doesnt_use(rf: RequestFactory) -> None:
    def view(request: HttpRequest) -> HttpResponse:
        return HttpResponse("ok")

    response = PermissionsPolicyMiddleware(view)(rf.get("/"))
    assert response["Permissions-Policy"] == PERMISSIONS_POLICY
    assert "camera=()" in PERMISSIONS_POLICY and "notifications" not in PERMISSIONS_POLICY


def test_full_pages_name_the_speculation_rules(rf: RequestFactory) -> None:
    def page(request: HttpRequest) -> HttpResponse:
        return HttpResponse("<p>ok</p>")

    def data(request: HttpRequest) -> HttpResponse:
        return JsonResponse({})

    middleware = SpeculationRulesMiddleware(page)
    assert middleware(rf.get("/"))["Speculation-Rules"] == SPECULATION_RULES_HEADER
    assert "Speculation-Rules" not in middleware(rf.get("/", headers={"HX-Request": "true"}))
    assert "Speculation-Rules" not in SpeculationRulesMiddleware(data)(rf.get("/"))


def test_the_rules_prefetch_only_pages_that_change_nothing(client: Client) -> None:
    response = client.get("/speculation-rules.json")
    assert response.status_code == 200
    assert response["Content-Type"] == "application/speculationrules+json"
    assert "public" in response["Cache-Control"]
    rules = response.json()
    assert set(rules) == {"prefetch"}  # never prerender: no scripts run early
    (rule,) = rules["prefetch"]
    assert rule["eagerness"] == "conservative"
    allowed, excluded = rule["where"]["and"]
    pages = allowed["href_matches"]
    for path in ("/notifications", "/demo", "/eb/*", "/accounts/*", "/privacy/*"):
        assert path not in pages
    assert excluded == {"not": {"href_matches": ["/jobs/*/*", "/applications/*/*"]}}


def test_a_prefetch_leaves_messages_for_the_page_the_user_opens(client: Client) -> None:
    from django.contrib.messages import constants
    from django.contrib.messages.storage.cookie import CookieStorage

    request = RequestFactory().get("/")
    storage = CookieStorage(request)
    storage.add(constants.SUCCESS, "Deleted “Lighthouse Keeper”.")
    response = HttpResponse()
    storage.update(response)
    client.cookies[CookieStorage.cookie_name] = response.cookies[CookieStorage.cookie_name].value
    prefetched = client.get("/", headers={"Sec-Purpose": "prefetch"}).content.decode()
    assert "Lighthouse Keeper" not in prefetched
    opened = client.get("/").content.decode()
    assert "Deleted “Lighthouse Keeper”." in opened


def test_healthz_reports_database_down(client: Client) -> None:
    with mock.patch("shortlist.ops.views.connection.cursor", side_effect=DatabaseError("down")):
        response = client.get("/healthz")
    assert response.status_code == 503
    assert response.json()["database"] == "unreachable"
    assert response["Cache-Control"] == "no-store"


def test_healthz_ok(client: Client) -> None:
    with mock.patch("shortlist.ops.views.connection.cursor"):
        response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok", "version": "local"}


def test_uuid7_ids_are_version_7_and_time_ordered() -> None:
    ids = [uuid7() for _ in range(50)]
    assert all(i.version == 7 for i in ids)
    assert ids == sorted(ids)
