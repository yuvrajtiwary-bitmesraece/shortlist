"""GitHub import against real responses saved on 2026-12-06 (tests/fixtures/github/)."""

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from shortlist.profiles import github

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures" / "github"


def fixture(name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((FIXTURES / name).read_text(encoding="utf-8"))
    return data


@respx.mock
def test_repos_become_evidence_with_languages() -> None:
    route = respx.post(github.GRAPHQL_URL).respond(json=fixture("graphql_octocat.json"))
    items = github.fetch_items("octocat", "token-x")

    repos = [i for i in items if i.source == "github_repo"]
    assert repos[0].text == "Spoon-Knife: This repo is for demonstration purposes only. (HTML, CSS)"
    assert repos[0].url == "https://github.com/octocat/Spoon-Knife"
    assert repos[1].text == "Hello-World: My first repository on GitHub!"  # no languages
    assert not [i for i in items if i.source == "github_pr"]  # octocat has no merged PRs

    sent = json.loads(route.calls.last.request.content)
    assert sent["variables"] == {
        "login": "octocat",
        "prQuery": "is:pr is:merged is:public author:octocat",
    }
    assert route.calls.last.request.headers["Authorization"] == "Bearer token-x"


@respx.mock
def test_merged_prs_become_evidence() -> None:
    respx.post(github.GRAPHQL_URL).respond(json=fixture("graphql_dependabot_flask_prs.json"))
    prs = [i for i in github.fetch_items("someone", "t") if i.source == "github_pr"]
    assert len(prs) == 3
    assert prs[0].text.startswith("Merged PR in pallets/flask: Bump the github-actions group")
    assert prs[0].url.startswith("https://github.com/pallets/flask/pull/")


def _pr(repo: str, stars: int, n: int, private: bool = False) -> dict[str, Any]:
    return {
        "title": f"PR {n}",
        "url": f"https://github.com/{repo}/pull/{n}",
        "mergedAt": "2026-01-01T00:00:00Z",
        "repository": {"nameWithOwner": repo, "stargazerCount": stars, "isPrivate": private},
    }


def test_prs_are_ranked_by_repo_stars_and_capped_at_30() -> None:
    nodes = [_pr("small/repo", 3, n) for n in range(40)] + [_pr("big/repo", 9000, 99)]
    nodes += [_pr("secret/repo", 10**6, 7, private=True), {}]  # private and non-PR nodes
    body = {"data": {"user": {"repositories": {"nodes": []}}, "search": {"nodes": nodes}}}
    prs = github.parse(body)
    assert len(prs) == 30
    assert prs[0].text == "Merged PR in big/repo: PR 99"
    assert all("secret" not in p.url for p in prs)
    assert prs[1].text == "Merged PR in small/repo: PR 0"  # ties keep GitHub's order


@respx.mock
def test_unknown_user() -> None:
    respx.post(github.GRAPHQL_URL).respond(json=fixture("graphql_not_found.json"))
    with pytest.raises(github.GitHubError, match="couldn't find the GitHub user"):
        github.fetch_items("no-such-user-xyz", "t")


@respx.mock
@pytest.mark.parametrize("status", [401, 403])
def test_a_rejected_token_hides_the_details(status: int) -> None:
    respx.post(github.GRAPHQL_URL).respond(status_code=status, json={"message": "Bad credentials"})
    with pytest.raises(github.GitHubError) as info:
        github.fetch_items("octocat", "t")
    assert info.value.message == github.NOT_CONFIGURED


@respx.mock
def test_network_errors() -> None:
    respx.post(github.GRAPHQL_URL).mock(side_effect=httpx.ConnectTimeout("slow"))
    with pytest.raises(github.GitHubError) as info:
        github.fetch_items("octocat", "t")
    assert info.value.message == github.UNREACHABLE


def test_no_token_means_not_configured() -> None:
    with pytest.raises(github.GitHubError) as info:
        github.fetch_items("octocat", "")
    assert info.value.message == github.NOT_CONFIGURED


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("octocat", "octocat"),
        ("@octocat", "octocat"),
        (" https://github.com/octo-cat/ ", "octo-cat"),
        ("github.com/octocat", "octocat"),
        ("octo--cat", ""),
        ("-octocat", ""),
        ("a" * 40, ""),
        ("octocat/repo", ""),
        ("octo cat", ""),
    ],
)
def test_clean_username(raw: str, expected: str) -> None:
    assert github.clean_username(raw) == expected
