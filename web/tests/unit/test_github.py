# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""GitHub import against real responses saved on 2026-12-06 (GraphQL) and 2026-12-09 (REST,
without a token), in tests/fixtures/github/."""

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


# Without a token: the REST API (real responses saved on 2026-12-09) -----------------


def _rest(repos: Any, prs: Any, user: str = "octocat") -> tuple[respx.Route, respx.Route]:
    repos_route = respx.get(host="api.github.com", path=f"/users/{user}/repos").respond(json=repos)
    search_route = respx.get(host="api.github.com", path="/search/issues").respond(json=prs)
    return repos_route, search_route


NO_PRS = {"total_count": 0, "incomplete_results": False, "items": []}


@respx.mock
def test_without_a_token_repos_come_from_the_rest_api() -> None:
    repos_route, search_route = _rest(fixture("rest_octocat_repos.json"), NO_PRS)
    items = github.fetch_items("octocat", "")
    assert [i.text for i in items][:3] == [
        "Spoon-Knife: This repo is for demonstration purposes only. (HTML)",
        "Hello-World: My first repository on GitHub!",
        "octocat.github.io (CSS)",
    ]
    assert items[0].url == "https://github.com/octocat/Spoon-Knife"
    assert not [i for i in items if "linguist" in i.url or "boysenberry" in i.url]  # forks
    assert all(i.source == "github_repo" for i in items)
    for route in (repos_route, search_route):
        assert "Authorization" not in route.calls.last.request.headers
    assert repos_route.calls.last.request.url.params["type"] == "owner"
    query = search_route.calls.last.request.url.params["q"]
    assert query == "is:pr is:merged is:public author:octocat"


def _repo(name: str, **more: Any) -> dict[str, Any]:
    url = f"https://github.com/asha/{name}"
    return {"name": name, "html_url": url, "fork": False, "private": False, "size": 40, **more}


def test_the_profile_page_and_empty_repos_are_not_projects() -> None:
    repos = [
        _repo("Asha", description="Config files for my GitHub profile."),
        _repo("ledger", language="Python"),
        _repo("tiny", language="C", size=0),
        _repo("someday", size=0),
    ]
    items = github.parse_public("asha", repos, [])
    assert [i.text for i in items] == ["ledger (Python)", "tiny (C)"]

    body = fixture("graphql_octocat.json")
    body["data"]["user"]["repositories"]["nodes"][0]["nameWithOwner"] = "octocat/octocat"
    assert github.parse(body)[0].text.startswith("Hello-World")


@respx.mock
def test_without_a_token_merged_prs_come_from_search() -> None:
    _rest([], fixture("rest_dependabot_flask_prs.json"), user="someone")
    prs = github.fetch_items("someone", "")
    assert [p.text for p in prs] == [
        "Merged PR in pallets/flask: Bump the github-actions group with 3 updates",
        "Merged PR in pallets/flask: Bump the github-actions group with 2 updates",
        "Merged PR in pallets/flask: Bump the python-requirements group in /requirements "
        "with 5 updates",
    ]
    assert prs[0].url == "https://github.com/pallets/flask/pull/5539"


def _item(repo: str, n: int, merged: bool = True) -> dict[str, Any]:
    return {
        "title": f"PR {n}",
        "html_url": f"https://github.com/{repo}/pull/{n}",
        "repository_url": f"https://api.github.com/repos/{repo}",
        "pull_request": {"merged_at": "2026-01-01T00:00:00Z" if merged else None},
    }


def test_public_prs_put_other_projects_first_then_the_deepest_and_cap_at_30() -> None:
    prs = [_item("asha/own", n) for n in range(5)]  # their own repo: last
    prs += [_item("small/lib", 50)]  # one PR
    prs += [_item("big/project", n) for n in range(60, 63)]  # three PRs: first
    prs += [_item("big/project", 99, merged=False), {}]  # unmerged and empty results
    prs += [_item("more/lib", n) for n in range(100, 130)]  # 30 PRs
    items = github.parse_public("Asha", [], prs)
    assert len(items) == 30
    assert [i.text for i in items[:2]] == [
        "Merged PR in more/lib: PR 100",
        "Merged PR in more/lib: PR 101",
    ]
    assert "Merged PR in big/project: PR 99" not in [i.text for i in items]
    assert not [i for i in items if "asha/own" in i.url]  # pushed past the cap
    ranked = github.parse_public("asha", [], prs[:9])
    assert [i.text for i in ranked] == [
        "Merged PR in big/project: PR 60",
        "Merged PR in big/project: PR 61",
        "Merged PR in big/project: PR 62",
        "Merged PR in small/lib: PR 50",
        *[f"Merged PR in asha/own: PR {n}" for n in range(5)],
    ]


@respx.mock
def test_without_a_token_an_unknown_user_is_named() -> None:
    respx.get(host="api.github.com", path="/users/no-such-user-xyz/repos").respond(
        404, json={"message": "Not Found", "status": "404"}
    )
    with pytest.raises(github.GitHubError, match="couldn't find the GitHub user"):
        github.fetch_items("no-such-user-xyz", "")


@respx.mock
@pytest.mark.parametrize("status", [403, 429])
def test_without_a_token_githubs_limit_says_try_later(status: int) -> None:
    respx.get(host="api.github.com", path="/users/octocat/repos").respond(
        status,
        json={"message": "API rate limit exceeded"},
        headers={"x-ratelimit-remaining": "0"},
    )
    with pytest.raises(github.GitHubError) as info:
        github.fetch_items("octocat", "")
    assert info.value.message == github.BUSY


@respx.mock
def test_without_a_token_network_errors() -> None:
    respx.get(host="api.github.com", path="/users/octocat/repos").mock(
        side_effect=httpx.ConnectTimeout("slow")
    )
    with pytest.raises(github.GitHubError) as info:
        github.fetch_items("octocat", "")
    assert info.value.message == github.UNREACHABLE


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("octocat", "octocat"),
        ("@octocat", "octocat"),
        (" https://github.com/octo-cat/ ", "octo-cat"),
        ("github.com/octocat", "octocat"),
        ("https://github.com/octocat?tab=repositories", "octocat"),
        ("https://github.com/octocat/#readme", "octocat"),
        ("https://github.com/octocat/repo", ""),
        ("octo--cat", ""),
        ("-octocat", ""),
        ("a" * 40, ""),
        ("octocat/repo", ""),
        ("octo cat", ""),
    ],
)
def test_clean_username(raw: str, expected: str) -> None:
    assert github.clean_username(raw) == expected
