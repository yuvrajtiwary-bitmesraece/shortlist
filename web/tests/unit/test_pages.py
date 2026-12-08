"""Pages anonymous visitors see. None of these touch the database."""

from django.test import Client, RequestFactory
from django.urls import resolve

from shortlist.accounts.context import nav


def test_home_offers_google_sign_in(client: Client) -> None:
    response = client.get("/")
    assert response.status_code == 200
    body = response.content.decode()
    assert "Sign in with Google" in body
    assert 'action="/accounts/google/login/"' in body
    assert 'method="post"' in body


def test_home_serves_the_sample_run_as_a_still_frame_with_its_player(client: Client) -> None:
    """Readable without JavaScript; home.js plays it. No inline styles (the CSP)."""
    body = client.get("/").content.decode()
    assert 'src="/static/js/home.js"' in body
    demo = body.split("data-demo ", 1)[1].split("</section>", 1)[0]
    assert demo.count("data-demo-step") == 5 and demo.count("data-demo-req") == 4
    assert 'data-active="Reading the job post…"' in demo
    assert "12 requirements, 4 must-haves." in demo  # the still frame's lines are there
    assert "style=" not in demo
    # The still frame is the film's "tailoring" moment, which home.js carries on from.
    assert 'data-state="active" data-demo-step data-active="Checking each line' in demo
    assert "Tailoring your resume" in demo and ">3 of 5<" in demo
    assert "Fit score 82 out of 100" in body  # what screen readers get instead
    # Blurs redraw on every scroll frame (fast scrolling stuttered on a laptop).
    assert "blur-" not in body and 'class="window float"' not in body


def test_login_page_has_no_password_field(client: Client) -> None:
    response = client.get("/accounts/login/")
    assert response.status_code == 200
    body = response.content.decode()
    assert 'type="password"' not in body
    assert "Sign in with Google" in body


def test_sign_up_and_password_pages_do_not_exist(client: Client) -> None:
    for url in ("/accounts/signup/", "/accounts/password/reset/", "/accounts/password/change/"):
        assert client.get(url).status_code == 404, url


def test_security_headers(client: Client) -> None:
    response = client.get("/")
    csp = response["Content-Security-Policy"]
    assert "default-src 'self'" in csp
    assert "frame-ancestors 'none'" in csp
    assert "form-action 'self' https://accounts.google.com" in csp
    assert "connect-src 'self' http://localhost:8001" in csp
    assert response["X-Frame-Options"] == "DENY"
    assert response["Referrer-Policy"] == "strict-origin-when-cross-origin"
    assert response["X-Content-Type-Options"] == "nosniff"


def test_pages_use_no_inline_scripts(client: Client) -> None:
    body = client.get("/").content.decode()
    # Every <script> tag must load a file from our own origin.
    for chunk in body.split("<script")[1:]:
        assert 'src="/static/' in chunk.split(">")[0]


def test_server_timing_header(client: Client) -> None:
    header = client.get("/")["Server-Timing"]
    assert header.startswith("db;dur=")
    assert "total;dur=" in header


def test_ai_token_needs_sign_in(client: Client) -> None:
    response = client.post("/ai/token")
    assert response.status_code == 401
    assert response.json() == {"error": "Sign in first."}


def test_ai_token_is_post_only(client: Client) -> None:
    assert client.get("/ai/token").status_code == 405


def test_friendly_404(client: Client) -> None:
    response = client.get("/no-such-page")
    assert response.status_code == 404
    assert "Page not found" in response.content.decode()


def test_the_header_marks_the_section_a_page_belongs_to() -> None:
    def section(path: str) -> str:
        request = RequestFactory().get(path)
        request.resolver_match = resolve(path)
        return nav(request)["nav_section"]

    assert section("/jobs/") == "jobs"
    assert section("/jobs/new") == "jobs"
    assert section("/applications") == "applications"
    assert section("/settings") == "settings"
    assert section("/keys/gemini") == "settings"
    assert section("/privacy") == ""
    assert nav(RequestFactory().get("/"))["nav_section"] == ""  # no match resolved
