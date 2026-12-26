# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""GitHub import (spec 3.4): merged PRs and owned repos as evidence. Only public data,
and only the user's own work (never used to find anyone's email).

With the app's read-only GITHUB_TOKEN, one GraphQL request fetches both lists and
ranks PRs by their repo's stars. GraphQL refuses requests without a token, and
production has none (delta 2026-12-09), so without one the import uses the REST API,
which GitHub answers without a token (60 requests an hour per address, 10 searches a
minute): two requests, the user's own repos and a search for their merged PRs. Those
results carry no repo stars, so PRs to other people's projects come first, then the
projects they contributed to most. Response shapes verified against the live API on
2026-12-06 (GraphQL) and 2026-12-09 (REST); see tests/fixtures/github/.
"""

import logging
import re
from collections import Counter
from dataclasses import dataclass
from typing import Any

from shortlist.common import outside
from shortlist.common.text import storable

logger = logging.getLogger(__name__)

GRAPHQL_URL = "https://api.github.com/graphql"
REST_URL = "https://api.github.com"
REST_HEADERS = {
    "Accept": "application/vnd.github+json",
    "X-GitHub-Api-Version": "2022-11-28",
    "User-Agent": "shortlist-app",
}
TIMEOUT_S = 10.0
TOP_PRS = 30
TOP_REPOS = 10
# GitHub usernames: 1-39 characters, letters, digits and single hyphens inside.
USERNAME_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){0,38}$")

QUERY = """
query($login: String!, $prQuery: String!) {
  user(login: $login) {
    login
    repositories(first: 10, ownerAffiliations: OWNER, isFork: false, privacy: PUBLIC,
                 orderBy: {field: STARGAZERS, direction: DESC}) {
      nodes {
        nameWithOwner
        description
        url
        stargazerCount
        languages(first: 5, orderBy: {field: SIZE, direction: DESC}) { nodes { name } }
      }
    }
  }
  search(query: $prQuery, type: ISSUE, first: 100) {
    issueCount
    nodes {
      ... on PullRequest {
        title
        url
        mergedAt
        repository { nameWithOwner stargazerCount isPrivate }
      }
    }
  }
}
"""

NOT_CONFIGURED = "GitHub import isn't available right now."
UNREACHABLE = "We couldn't reach GitHub. Try again in a minute."
BUSY = "GitHub is limiting imports right now. Try again in an hour."


class GitHubError(Exception):
    """The message is safe to show to the user."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


@dataclass(frozen=True)
class GitHubItem:
    source: str  # "github_pr" | "github_repo"
    text: str
    url: str


def clean_username(value: str) -> str:
    """Accept "octocat", "@octocat" or a profile URL; return "" if it isn't valid."""
    value = value.strip().removeprefix("@")
    match = re.match(r"^(?:https?://)?(?:www\.)?github\.com/([^/?#]+)/?(?:[?#].*)?$", value, re.I)
    if match:
        value = match.group(1)
    return value if USERNAME_RE.match(value) else ""


def fetch(username: str, token: str) -> dict[str, Any]:
    import httpx

    outside.guard("GitHub")
    if not token:
        raise GitHubError(NOT_CONFIGURED)
    try:
        response = outside.client().post(
            GRAPHQL_URL,
            json={
                "query": QUERY,
                "variables": {
                    "login": username,
                    "prQuery": f"is:pr is:merged is:public author:{username}",
                },
            },
            headers={"Authorization": f"Bearer {token}", "User-Agent": "shortlist-app"},
            timeout=TIMEOUT_S,
        )
    except httpx.HTTPError as exc:
        logger.warning("github import failed: %s", type(exc).__name__)
        raise GitHubError(UNREACHABLE) from exc
    if response.status_code in (401, 403):
        logger.error("github token rejected status=%s", response.status_code)
        raise GitHubError(NOT_CONFIGURED)
    if response.status_code != 200:
        logger.warning("github import failed status=%s", response.status_code)
        raise GitHubError(UNREACHABLE)
    body: dict[str, Any] = storable(response.json())
    errors = body.get("errors") or []
    if any(e.get("type") == "NOT_FOUND" for e in errors):
        raise GitHubError(f"We couldn't find the GitHub user “{username}”.")
    if errors or not (body.get("data") or {}).get("user"):
        logger.warning("github import errors: %s", [e.get("type") for e in errors])
        raise GitHubError(UNREACHABLE)
    return body


def _cap(text: str, limit: int = 1000) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _is_profile(owner: str, name: str) -> bool:
    """The repo named after its owner holds their profile page's README ("Config files
    for my GitHub profile"), not a project."""
    return name.casefold() == owner.casefold()


def parse(body: dict[str, Any]) -> list[GitHubItem]:
    """Top 30 merged PRs by repo stars, then top 10 owned non-fork repos by stars."""
    data = body["data"]
    prs = [
        n
        for n in data["search"]["nodes"]
        if n and n.get("repository") and not n["repository"].get("isPrivate")
    ]
    # Stable sort: equal-star PRs keep GitHub's order (most recent first).
    prs.sort(key=lambda n: -int(n["repository"]["stargazerCount"]))
    items = [
        GitHubItem(
            source="github_pr",
            text=_cap(f"Merged PR in {n['repository']['nameWithOwner']}: {n['title']}"),
            url=n["url"],
        )
        for n in prs[:TOP_PRS]
    ]
    for repo in data["user"]["repositories"]["nodes"][:TOP_REPOS]:
        owner, _, name = repo["nameWithOwner"].partition("/")
        if _is_profile(owner, name):
            continue
        languages = ", ".join(lang["name"] for lang in repo["languages"]["nodes"])
        text = f"{name}: {repo['description']}" if repo.get("description") else name
        if languages:
            text += f" ({languages})"
        items.append(GitHubItem(source="github_repo", text=_cap(text), url=repo["url"]))
    return items


def _not_found(username: str) -> GitHubError:
    return GitHubError(f"We couldn't find the GitHub user “{username}”.")


def _get(url: str, params: dict[str, Any], username: str) -> Any:
    """One REST request without a token; GitHubError with a message for the user."""
    import httpx

    try:
        response = outside.client().get(url, params=params, headers=REST_HEADERS, timeout=TIMEOUT_S)
    except httpx.HTTPError as exc:
        logger.warning("github public import failed: %s", type(exc).__name__)
        raise GitHubError(UNREACHABLE) from exc
    if response.status_code == 404:
        raise _not_found(username)
    if response.status_code in (403, 429):
        # GitHub's limit for requests without a token (per address) is used up.
        logger.warning(
            "github public import limited status=%s remaining=%s",
            response.status_code,
            response.headers.get("x-ratelimit-remaining", ""),
        )
        raise GitHubError(BUSY)
    if response.status_code == 422:  # a search for a user GitHub can't search
        raise _not_found(username)
    if response.status_code != 200:
        logger.warning("github public import failed status=%s", response.status_code)
        raise GitHubError(UNREACHABLE)
    return storable(response.json())


def fetch_public(username: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The user's public repos and merged public PRs, through the REST API, no token."""
    outside.guard("GitHub")
    repos = _get(
        f"{REST_URL}/users/{username}/repos",
        {"type": "owner", "sort": "pushed", "per_page": 100},
        username,
    )
    search = _get(
        f"{REST_URL}/search/issues",
        {
            "q": f"is:pr is:merged is:public author:{username}",
            "sort": "updated",
            "order": "desc",
            "per_page": 100,
        },
        username,
    )
    if not isinstance(repos, list) or not isinstance(search, dict):
        raise GitHubError(UNREACHABLE)
    return repos, list(search.get("items") or [])


def parse_public(
    username: str, repos: list[dict[str, Any]], prs: list[dict[str, Any]]
) -> list[GitHubItem]:
    """The REST results as the same evidence `parse` makes: top 30 merged PRs (others'
    projects first, then the projects with most of the user's PRs, then the newest),
    then the top 10 owned non-fork repos by stars."""
    merged = [
        n
        for n in prs
        if n
        and (n.get("pull_request") or {}).get("merged_at")
        and str(n.get("repository_url") or "").startswith(f"{REST_URL}/repos/")
    ]

    def repo_of(node: dict[str, Any]) -> str:
        return str(node["repository_url"]).removeprefix(f"{REST_URL}/repos/")

    counts = Counter(repo_of(n) for n in merged)
    me = username.casefold()
    # Stable sort: equal ranks keep GitHub's order (most recently updated first).
    merged.sort(key=lambda n: (repo_of(n).split("/")[0].casefold() == me, -counts[repo_of(n)]))
    items = [
        GitHubItem(
            source="github_pr",
            text=_cap(f"Merged PR in {repo_of(n)}: {n.get('title') or ''}".rstrip(": ")),
            url=str(n.get("html_url") or ""),
        )
        for n in merged[:TOP_PRS]
        if n.get("html_url")
    ]
    own = [
        r
        for r in repos
        if r
        and not r.get("fork")
        and not r.get("private")
        # Nothing pushed yet. A tiny repo is size 0 too, but its code has a language.
        and (r.get("size") != 0 or r.get("language"))
        and not _is_profile(username, str(r.get("name") or ""))
    ]
    own.sort(key=lambda r: -int(r.get("stargazers_count") or 0))
    for repo in own[:TOP_REPOS]:
        name = str(repo.get("name") or "")
        text = f"{name}: {repo['description']}" if repo.get("description") else name
        if repo.get("language"):
            text += f" ({repo['language']})"
        items.append(GitHubItem(source="github_repo", text=_cap(text), url=str(repo["html_url"])))
    return items


def fetch_items(username: str, token: str) -> list[GitHubItem]:
    if not token:
        return parse_public(username, *fetch_public(username))
    return parse(fetch(username, token))
