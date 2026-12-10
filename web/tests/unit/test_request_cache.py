# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Rows read once per web request (shortlist/common/request_cache.py), and signed-out
HTMX requests sent to sign in as a whole page (ops/middleware.py)."""

from typing import cast

from django.http import HttpRequest, HttpResponse, HttpResponseBase, HttpResponseRedirect
from django.test import RequestFactory
from django_htmx.middleware import HtmxMiddleware

from shortlist.common import request_cache
from shortlist.ops.middleware import HtmxLoginRedirectMiddleware


def test_outside_a_request_every_read_is_fresh() -> None:
    reads: list[int] = []

    def make() -> int:
        reads.append(1)
        return len(reads)

    assert [request_cache.get_or_make("k", make) for _ in range(2)] == [1, 2]


def test_inside_a_request_a_row_is_read_once_and_forgotten_on_demand(rf: RequestFactory) -> None:
    reads: list[int] = []

    def make() -> int:
        reads.append(1)
        return len(reads)

    def view(request: HttpRequest) -> HttpResponse:
        first = request_cache.get_or_make(("profile", 1), make)
        second = request_cache.get_or_make(("profile", 1), make)
        request_cache.forget(("profile", 1))
        third = request_cache.get_or_make(("profile", 1), make)
        return HttpResponse(f"{first} {second} {third}")

    def content(response: HttpResponseBase) -> bytes:
        return cast("HttpResponse", response).content

    assert content(request_cache.RequestCacheMiddleware(view)(rf.get("/"))) == b"1 1 2"
    # The next request starts empty.
    assert content(request_cache.RequestCacheMiddleware(view)(rf.get("/"))) == b"3 3 4"


def _signed_out(request: HttpRequest) -> HttpResponse:
    return HttpResponseRedirect("/accounts/login/?next=/jobs/1/fit")


def _call(request: HttpRequest) -> HttpResponseBase:
    middleware = HtmxMiddleware(HtmxLoginRedirectMiddleware(_signed_out))
    return cast("HttpResponseBase", middleware(request))


def test_a_signed_out_htmx_request_goes_to_sign_in_as_a_whole_page(rf: RequestFactory) -> None:
    request = rf.get(
        "/jobs/1/fit",
        headers={"HX-Request": "true", "HX-Current-URL": "http://testserver/jobs/1?tab=x"},
    )
    response = _call(request)
    assert response.status_code == 200
    assert response["HX-Redirect"] == "/accounts/login/?next=%2Fjobs%2F1%3Ftab%3Dx"


def test_a_page_load_keeps_its_ordinary_redirect(rf: RequestFactory) -> None:
    response = _call(rf.get("/jobs/1/fit"))
    assert response.status_code == 302 and "HX-Redirect" not in response


def test_another_site_in_current_url_isnt_trusted_for_next(rf: RequestFactory) -> None:
    request = rf.get(
        "/jobs/1/fit",
        headers={"HX-Request": "true", "HX-Current-URL": "https://evil.example/phish"},
    )
    assert _call(request)["HX-Redirect"] == "/accounts/login/?next=%2F"
