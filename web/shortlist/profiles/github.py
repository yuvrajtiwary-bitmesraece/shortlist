"""GitHub import (spec 3.4): merged PRs and owned repos as evidence.

One GraphQL request fetches both lists (the REST API would need a search call plus a
languages call per repo). Uses the app's read-only GITHUB_TOKEN; only public data.
Response shape verified against the live API on 2026-12-06 (tests/fixtures/github/).
"""

import logging
import re
from dataclasses import dataclass
from typing import Any

import httpx

from shortlist.common import outside

logger = logging.getLogger(__name__)

GRAPHQL_URL = "https://api.github.com/graphql"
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
    match = re.match(r"^(?:https?://)?(?:www\.)?github\.com/([^/?#]+)/?$", value, re.I)
    if match:
        value = match.group(1)
    return value if USERNAME_RE.match(value) else ""


def fetch(username: str, token: str) -> dict[str, Any]:
    outside.guard("GitHub")
    if not token:
        raise GitHubError(NOT_CONFIGURED)
    try:
        response = httpx.post(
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
    body: dict[str, Any] = response.json()
    errors = body.get("errors") or []
    if any(e.get("type") == "NOT_FOUND" for e in errors):
        raise GitHubError(f"We couldn't find the GitHub user “{username}”.")
    if errors or not (body.get("data") or {}).get("user"):
        logger.warning("github import errors: %s", [e.get("type") for e in errors])
        raise GitHubError(UNREACHABLE)
    return body


def _cap(text: str, limit: int = 1000) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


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
        name = repo["nameWithOwner"].split("/", 1)[-1]
        languages = ", ".join(lang["name"] for lang in repo["languages"]["nodes"])
        text = f"{name}: {repo['description']}" if repo.get("description") else name
        if languages:
            text += f" ({languages})"
        items.append(GitHubItem(source="github_repo", text=_cap(text), url=repo["url"]))
    return items


def fetch_items(username: str, token: str) -> list[GitHubItem]:
    return parse(fetch(username, token))
