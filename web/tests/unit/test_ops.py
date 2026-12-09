from unittest import mock

from django.db import DatabaseError
from django.http import HttpRequest, HttpResponse
from django.test import Client, RequestFactory

from shortlist.common.ids import uuid7
from shortlist.ops.middleware import (
    PERMISSIONS_POLICY,
    PermissionsPolicyMiddleware,
    ServerTimingMiddleware,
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
