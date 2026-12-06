"""Keys (spec 3.12) without a database: the paste box's light checks, the key never
shown back, the guide's content and placeholders, and the credits month."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from shortlist.common import crypto
from shortlist.keys import guides, services
from shortlist.keys.models import ApiCredential
from shortlist.keys.views import KeyForm, connected

STATIC = Path(__file__).resolve().parents[2] / "static"
KEY = "pdl-test-key-not-real-1234abcd"


@pytest.mark.parametrize(
    ("raw", "error"),
    [
        ("", "Paste your key first."),
        ("   \n", "Paste your key first."),
        ("abc def ghi jkl", "space or line break"),
        ("abcdefgh\nijkl", "space or line break"),
        ("abcdéfghijkl", "characters keys don't use"),
        ("short", "too short"),
        ("x" * 257, "too long"),
    ],
)
def test_pasted_keys_get_light_checks_only(raw: str, error: str) -> None:
    with pytest.raises(services.KeyFormatError, match=error):
        services.clean_key(raw)


def test_whitespace_around_a_key_is_trimmed() -> None:
    assert services.clean_key(f"  {KEY}\n") == KEY
    # No provider's exact length is assumed.
    assert services.clean_key("a" * 8) == "a" * 8
    assert services.clean_key("a" * 256) == "a" * 256


def test_the_paste_box_never_shows_the_key_again() -> None:
    form = KeyForm(data={"key": f" {KEY} "})
    assert form.is_valid(), form.errors
    assert form.cleaned_data["key"] == KEY
    html = str(form["key"])
    assert 'type="password"' in html and KEY not in html and 'autocomplete="off"' in html


def test_a_credential_never_prints_its_key() -> None:
    credential = ApiCredential(provider="pdl", ciphertext=crypto.encrypt(KEY), last4=KEY[-4:])
    assert str(credential) == "pdl key …abcd"
    assert KEY not in repr(credential) and KEY not in credential.ciphertext
    assert services.reveal(credential) == KEY


def test_credits_count_by_utc_month() -> None:
    assert services.period(datetime(2026, 12, 31, 20, 0, tzinfo=UTC)) == "2026-12"
    assert services.period(datetime(2027, 1, 1, 0, 0, tzinfo=UTC)) == "2027-01"


def test_credits_left_prefers_what_the_provider_said_this_month() -> None:
    now = datetime(2026, 12, 7, tzinfo=UTC)
    credential = ApiCredential(
        provider="pdl", credits_left=87, credits_checked_at=datetime(2026, 12, 1, tzinfo=UTC)
    )
    assert services.credits_left(credential, monthly=100, now=now) == 87
    credential.credits_left = -3
    assert services.credits_left(credential, monthly=100, now=now) == 0


def test_the_connected_message() -> None:
    assert connected(guides.PDL, 95) == (
        "✓ Connected to People Data Labs. You have 95 credits left this month."
    )
    assert connected(guides.PDL, None) == "✓ Connected to People Data Labs."


def test_the_pdl_guide_has_the_specs_four_steps_and_notes() -> None:
    guide = guides.GUIDES["pdl"]
    assert guide.site_url.startswith("https://") and guide.key_page_url.startswith("https://")
    for shot in guide.shots:
        image = STATIC / shot.path
        assert image.is_file(), shot.path
        assert "PLACEHOLDER" in image.read_text(encoding="utf-8")  # until Yuvraj records them
        assert shot.alt and shot.caption
    notes = " ".join(guide.notes)
    for point in ("Free", "card", "work email", "What goes where", "delete the key"):
        assert point in notes
    assert len(guide.faq) >= 3
