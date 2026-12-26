# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Exa client (delta 2026-12-08): people search on Shortlist's own key, and the web and
company searches that find work emails (emails/finder.py).

Checked against Exa's docs in December 2026:
- POST https://api.exa.ai/search with a JSON body; the key goes in the x-api-key header.
- `category: "people"` returns public professional profiles. A result can carry a
  person entity with `workHistory` (title, company, dates) and `educationHistory`.
  People search doesn't take `excludeDomains` or published-date filters.
- `category: "company"` returns company home pages. With no category it searches the
  whole web; `contents.text.maxCharacters` returns each page's text as `text`.
- About $0.007 a search ("auto", up to 10 results), $0.004 for "lite"; each result
  beyond 10 adds $0.001, and so does page text or highlights, per page. The answer says
  what it cost in `costDollars.total`. `excludeDomains` leaves sites out (lite takes
  it; people search refuses it). The old `includeText` filter is deprecated: to find
  pages that mention something, quote it in the query and check the returned text.
- The free plan gives $10 of credit a month (it resets on the 1st, and doesn't pile up)
  and 10 searches a second. When it's used up, searches fail with 402; nothing is billed.

Nothing about the people found is logged: only counts, link hosts and the shape of
dates, so a change in Exa's answer shows up in the logs without anyone's details.
"""

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from shortlist.common import outside
from shortlist.common.text import storable

if TYPE_CHECKING:
    import httpx

logger = logging.getLogger(__name__)

URL = "https://api.exa.ai/search"
TIMEOUT_S = 15.0
CONNECT_TIMEOUT_S = 4.0
MAX_RESULTS = 25

INVALID = "invalid"
OUT_OF_CREDITS = "out_of_credits"
BUSY = "busy"
UNAVAILABLE = "unavailable"

MESSAGES = {
    INVALID: "People search isn't working right now. We've been told; try again later.",
    OUT_OF_CREDITS: "Shortlist's free people searches are used up for this month. They "
    "come back on the 1st. The free LinkedIn links below still work.",
    BUSY: "People search is busy. Try again in a minute.",
    UNAVAILABLE: "People search didn't answer. Try again in a minute.",
}
_UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


class ExaError(Exception):
    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind
        self.message = MESSAGES[kind]


@dataclass(frozen=True)
class SearchResult:
    results: list[dict[str, Any]] = field(default_factory=list)
    cost_usd: float = 0.0


def search(
    key: str,
    query: str,
    *,
    num_results: int = 10,
    highlight: str = "",
    category: str | None = "people",
    text_chars: int = 0,
    search_type: str = "auto",
    exclude_domains: Sequence[str] = (),
) -> SearchResult:
    """One search (people, by default). `highlight`: also return the passages of each
    result that best match this text (used to show where someone studied). `text_chars`:
    also return up to this much of each page's text. `search_type`: "auto", or "lite"
    ($0.004, for the email searches). `exclude_domains`: sites to leave out (not with
    people search, which refuses it). Raises ExaError."""
    import httpx

    if not 1 <= num_results <= MAX_RESULTS:
        raise ValueError(f"num_results must be from 1 to {MAX_RESULTS}")
    outside.guard("Exa")
    body: dict[str, Any] = {"query": query, "type": search_type, "numResults": num_results}
    if category:
        body["category"] = category
    if exclude_domains:
        body["excludeDomains"] = list(exclude_domains)
    contents: dict[str, Any] = {}
    if highlight:
        contents["highlights"] = {"query": highlight, "maxCharacters": 500}
    if text_chars:
        contents["text"] = {"maxCharacters": text_chars}
    if contents:
        body["contents"] = contents
    try:
        response = outside.client().post(
            URL,
            json=body,
            headers={"x-api-key": key, "Accept": "application/json"},
            timeout=httpx.Timeout(TIMEOUT_S, connect=CONNECT_TIMEOUT_S),
        )
    except httpx.HTTPError as exc:
        logger.warning("exa search failed error=%s", type(exc).__name__)
        raise ExaError(UNAVAILABLE) from exc
    status = response.status_code
    if status >= 400:
        kind = {401: INVALID, 402: OUT_OF_CREDITS, 403: INVALID, 429: BUSY}.get(status, UNAVAILABLE)
        logger.warning("exa search failed status=%s reason=%s", status, _reason(response))
        raise ExaError(kind)
    try:
        data = storable(response.json())
    except ValueError as exc:
        logger.warning("exa search failed error=not-json")
        raise ExaError(UNAVAILABLE) from exc
    if not isinstance(data, dict):
        raise ExaError(UNAVAILABLE)
    results = [r for r in data.get("results") or [] if isinstance(r, dict)]
    cost = data.get("costDollars")
    total = cost.get("total") if isinstance(cost, dict) else None
    try:
        spent = float(total) if total is not None else 0.0
    except (TypeError, ValueError):
        spent = 0.0
    if category == "people":
        _log_shape(results, spent)
    else:
        with_text = sum(1 for r in results if r.get("text"))
        logger.info(
            "exa %s results=%d text=%d cost=%.4f", category or "web", len(results), with_text, spent
        )
    return SearchResult(results=results, cost_usd=spent)


def _reason(response: "httpx.Response") -> str:
    """Exa's error text, short and with anything key-like blanked out."""
    try:
        body = response.json()
        text = str(body.get("error") or body.get("message") or "") if isinstance(body, dict) else ""
    except ValueError:
        text = ""
    return _UUID.sub("[id]", text)[:200] or "none"


def _shape(value: object) -> str:
    """A date's format, not its value: "2021-06-01" → "9999-99-99"."""
    return re.sub(r"\d", "9", str(value))[:30]


def _log_shape(results: list[dict[str, Any]], cost: float) -> None:
    hosts: set[str] = set()
    with_person = with_work = with_school = with_highlights = 0
    dates: set[str] = set()
    for result in results:
        hosts.add((urlsplit(str(result.get("url") or "")).hostname or "none").removeprefix("www."))
        if result.get("highlights"):
            with_highlights += 1
        for entity in result.get("entities") or []:
            if not isinstance(entity, dict) or entity.get("type") != "person":
                continue
            with_person += 1
            props = entity.get("properties") or {}
            work = props.get("workHistory") if isinstance(props, dict) else None
            school = props.get("educationHistory") if isinstance(props, dict) else None
            with_work += bool(work)
            with_school += bool(school)
            for item in (work or [])[:2]:
                span = item.get("dates") if isinstance(item, dict) else None
                if isinstance(span, dict):
                    dates.update(_shape(span.get(k)) for k in ("from", "to"))
            break
    logger.info(
        "exa people results=%d person=%d work=%d school=%d highlights=%d hosts=%s "
        "dates=%s cost=%.4f",
        len(results),
        with_person,
        with_work,
        with_school,
        with_highlights,
        ",".join(sorted(hosts))[:200],
        ",".join(sorted(dates))[:120],
        cost,
    )
