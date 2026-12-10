# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The docker-compose smoke test (spec 9), run by .github/workflows/docker.yml after
`docker compose up --wait`. Standard library only, so the runner needs nothing installed.

1. Health: web /healthz and ai /health.
2. The demo, signed out: "Try the demo" → the jobs list, a job, its review screen, the
   stats page; a write is refused; the PDF link gives the static sample.
3. One fake application as a made-up user (web/scripts/smoke_seed.py): a token from
   /ai/token, a run to the review screen, approve, and the PDF is in S3Mock.
4. Warm server times: each demo page 10 times, from the Server-Timing header (spec 3.17).
   They go to the job summary too.
"""

import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, NoReturn

WEB = "http://localhost:8000"
AI = "http://localhost:8001"
S3 = "http://localhost:9090"
UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"


def say(message: str) -> None:
    print(f"✓ {message}", flush=True)


def fail(message: str) -> NoReturn:
    sys.exit(f"✗ {message}")


class _Stay(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None  # redirects come back as responses


_OPENER = urllib.request.build_opener(_Stay)


class Reply:
    def __init__(self, status: int, headers: Any, body: bytes) -> None:
        self.status, self.headers, self.body = status, headers, body

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", "replace")


def fetch(url: str, *, method: str = "GET", body: bytes | None = None,
          headers: dict[str, str] | None = None, timeout: float = 30) -> Reply:  # fmt: skip
    request = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    try:
        with _OPENER.open(request, timeout=timeout) as response:
            return Reply(response.status, response.headers, response.read())
    except urllib.error.HTTPError as error:  # 3xx (not followed), 4xx, 5xx
        return Reply(error.code, error.headers, error.read())


class Browser:
    """Cookies by hand, redirects followed for GETs only when asked."""

    def __init__(self) -> None:
        self.cookies: dict[str, str] = {}

    def _send(self, method: str, path: str, body: bytes | None, headers: dict[str, str]) -> Reply:
        if self.cookies:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        reply = fetch(WEB + path, method=method, body=body, headers=headers)
        for raw in reply.headers.get_all("Set-Cookie") or []:
            name, _, rest = raw.partition("=")
            value = rest.split(";", 1)[0]
            if "max-age=0" in raw.lower():
                self.cookies.pop(name.strip(), None)
            else:
                self.cookies[name.strip()] = value
        return reply

    def get(self, path: str, *, htmx: bool = False, follow: bool = True) -> Reply:
        headers = {"HX-Request": "true"} if htmx else {}
        reply = self._send("GET", path, None, dict(headers))
        hops = 0
        while follow and reply.status in (301, 302, 303) and hops < 5:
            path = urllib.parse.urlsplit(reply.headers["Location"]).path
            reply = self._send("GET", path, None, dict(headers))
            hops += 1
        return reply

    def post_form(self, path: str, fields: dict[str, str]) -> Reply:
        fields = {**fields, "csrfmiddlewaretoken": self.cookies.get("csrftoken", "")}
        body = urllib.parse.urlencode(fields).encode()
        headers = {"Content-Type": "application/x-www-form-urlencoded"}
        return self._send("POST", path, body, headers)

    def post_json(self, path: str) -> Reply:
        headers = {"X-CSRFToken": self.cookies.get("csrftoken", ""), "Accept": "application/json"}
        return self._send("POST", path, b"", headers)


def expect(reply: Reply, status: int, what: str) -> Reply:
    if reply.status != status:
        fail(f"{what}: expected {status}, got {reply.status}\n{reply.text[:2000]}")
    return reply


def stream(path: str, token: str, payload: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """POST to the AI service and read its Server-Sent Events to the end."""
    reply = fetch(
        AI + path,
        method="POST",
        body=json.dumps(payload).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json",
                 "Accept": "text/event-stream"},
        timeout=180,
    )  # fmt: skip
    expect(reply, 200, f"AI service {path}")
    events = []
    for block in reply.text.replace("\r\n", "\n").split("\n\n"):
        event, data = "message", ""
        for line in block.split("\n"):
            if line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("data:"):
                data += line[5:].strip()
        if data:
            events.append((event, json.loads(data)))
    for event, data in events:
        if data.get("message"):
            print(f"    {event}: {data['message']}")
    return events


def wait_until_healthy() -> None:
    deadline = time.monotonic() + 120
    for url in (f"{WEB}/healthz", f"{AI}/health"):
        while True:
            try:
                if fetch(url, timeout=5).status == 200:
                    break
            except OSError:
                pass
            if time.monotonic() > deadline:
                fail(f"{url} isn't healthy after 2 minutes")
            time.sleep(2)
    say("web /healthz and ai /health answer")


def demo() -> Browser:
    visitor = Browser()
    home = expect(visitor.get("/"), 200, "home page")
    if "Try the demo" not in home.text:
        fail("the home page has no 'Try the demo'")
    expect(visitor.get("/demo"), 200, "GET /demo")
    signed_in = expect(visitor.post_form("/demo", {}), 302, "POST /demo")
    if not signed_in.headers["Location"].endswith("/jobs/"):
        fail(f"POST /demo went to {signed_in.headers['Location']}")
    jobs = expect(visitor.get("/jobs/"), 200, "the demo's jobs")
    if "Leave the demo" not in jobs.text or "Woodgrove Bank" not in jobs.text:
        fail("the demo's jobs page is missing its banner or sample jobs")
    say("signed in to the demo")

    run_id = version_id = ""
    for job_id in dict.fromkeys(re.findall(rf'href="/jobs/({UUID})"', jobs.text)):
        page = expect(visitor.get(f"/jobs/{job_id}"), 200, f"demo job {job_id}")
        found = re.search(rf'data-run-id="({UUID})"', page.text)
        if found and not run_id:
            run_id = found.group(1)
            card = expect(visitor.get(f"/jobs/{job_id}/resume", htmx=True), 200, "resume card")
            version = re.search(rf"/resumes/({UUID})/pdf", card.text)
            version_id = version.group(1) if version else ""
    if not run_id or not version_id:
        fail("no demo job has a run and a resume")
    say("opened every demo job")
    expect(visitor.get(f"/runs/{run_id}/review", htmx=True), 200, "the review screen")
    say("opened the review screen")
    expect(visitor.get("/stats"), 200, "stats")
    say("opened the stats page")

    refused = visitor.post_form("/jobs/new", {"text": "Backend developer, Python.", "url": ""})
    after = visitor.get(urllib.parse.urlsplit(refused.headers.get("Location", "/jobs/")).path)
    if refused.status != 302 or "read-only demo" not in after.text:
        fail("a demo write wasn't refused with the note")
    say("a write in the demo is refused")

    pdf = expect(visitor.get(f"/resumes/{version_id}/pdf", follow=False), 302, "demo PDF")
    sample = expect(visitor.get(urllib.parse.urlsplit(pdf.headers["Location"]).path), 200, "PDF")
    if not sample.body.startswith(b"%PDF-"):
        fail("the demo's sample PDF isn't a PDF")
    say("the demo's PDF link gives the static sample")
    return visitor


def server_times(visitor: Browser) -> None:
    """Warm page server time (the app's own Server-Timing total), p50 and p95 of 10."""
    jobs = visitor.get("/jobs/").text
    job = re.search(rf'href="(/jobs/{UUID})"', jobs)
    pages = ["/jobs/", job.group(1) if job else "/jobs/", "/applications", "/stats",
             "/notifications", "/settings"]  # fmt: skip
    rows = []
    for path in pages:
        totals, queries = [], ""
        for _ in range(10):
            reply = expect(visitor.get(path, follow=False), 200, path)
            header = reply.headers.get("Server-Timing", "")
            total = re.search(r"total;dur=([0-9.]+)", header)
            count = re.search(r'desc="(\d+) queries"', header)
            if total:
                totals.append(float(total.group(1)))
            queries = count.group(1) if count else queries
        if not totals:
            fail(f"{path} has no Server-Timing header")
        totals.sort()
        p50 = totals[len(totals) // 2]
        p95 = totals[min(len(totals) - 1, round(0.95 * len(totals)) - 1)]
        label = "/jobs/<id>" if re.fullmatch(rf"/jobs/{UUID}", path) else path
        rows.append((label, p50, p95, queries))
    lines = ["| Page | p50 ms | p95 ms | Queries |", "|---|---|---|---|"]
    lines += [f"| `{p}` | {a:.1f} | {b:.1f} | {q} |" for p, a, b, q in rows]
    table = "\n".join(lines)
    print(table)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as out:
            out.write(f"### Warm server time, demo pages (Docker on the CI runner)\n\n{table}\n\n")
    slow = [p for p, _, b, _ in rows if b > 300]
    if slow:
        fail(f"over the 300 ms p95 target: {slow}")
    say("every demo page's warm p95 is under 300 ms")


def seed() -> dict[str, str]:
    result = subprocess.run(
        ["docker", "compose", "exec", "-T", "web", "python", "scripts/smoke_seed.py"],
        capture_output=True, text=True, timeout=300, check=False,
    )  # fmt: skip
    if result.returncode != 0:
        fail(f"smoke_seed.py failed:\n{result.stdout}\n{result.stderr}")
    seeded: dict[str, str] = json.loads(result.stdout.strip().splitlines()[-1])
    say(f"made the smoke user ({seeded['embedded']} evidence items embedded)")
    return seeded


def application(seeded: dict[str, str]) -> None:
    user = Browser()
    user.cookies[seeded["session_cookie"]] = seeded["session"]
    job_id = seeded["job_id"]
    expect(user.get(f"/jobs/{job_id}"), 200, "the smoke user's job")
    minted = expect(user.post_json("/ai/token"), 200, "POST /ai/token")
    token = json.loads(minted.body)["token"]
    say("got a token from /ai/token")

    first = stream("/v1/runs", token, {"job_id": job_id})
    run_id = next((d["run_id"] for e, d in first if e == "run"), "")
    asked = [d for e, d in first if e == "awaiting_input"]
    if not run_id or not asked or (asked[-1].get("data") or {}).get("kind") != "review":
        fail("the run didn't stop at the review screen")
    say("the fake run stopped at the review screen")
    review = expect(user.get(f"/runs/{run_id}/review", htmx=True), 200, "the review screen")
    if "review-form" not in review.text:
        fail("the review screen has no form")

    answer = {"review": {"decisions": {}, "confirm_unproven": True}}
    second = stream(f"/v1/runs/{run_id}/resume", token, answer)
    if not second or second[-1][1].get("status") != "completed":
        fail(f"the run didn't complete: {second[-1:] if second else 'no events'}")
    say("approved: the run completed")

    card = expect(user.get(f"/jobs/{job_id}/resume", htmx=True), 200, "resume card")
    version = re.search(rf"/resumes/({UUID})/pdf", card.text)
    if not version:
        fail("the job has no resume card after the run")
    link = expect(user.get(f"/resumes/{version.group(1)}/pdf", follow=False), 302, "PDF link")
    key_path = urllib.parse.urlsplit(link.headers["Location"]).path  # /pdfs/<user>/<id>/<file>
    stored = expect(fetch(S3 + key_path), 200, "the PDF in storage")
    if not stored.body.startswith(b"%PDF-"):
        fail("the stored object isn't a PDF")
    say(f"the PDF exists in storage ({len(stored.body)} bytes, {key_path.rsplit('/', 1)[-1]})")


def main() -> None:
    wait_until_healthy()
    visitor = demo()
    application(seed())
    server_times(visitor)
    print("Smoke test passed.")


if __name__ == "__main__":
    main()
