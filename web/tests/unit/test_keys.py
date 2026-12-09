"""Keys (spec 3.12) without a database: the paste box's light checks, the key never
shown back, and the guides' content."""

from pathlib import Path

import pytest
from PIL import Image  # Pillow comes with fpdf2

from shortlist.common import crypto
from shortlist.keys import guides, services
from shortlist.keys.models import ApiCredential
from shortlist.keys.views import KeyForm

STATIC = Path(__file__).resolve().parents[2] / "static"
KEY = "exa-test-key-not-real-1234abcd"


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
    credential = ApiCredential(provider="exa", ciphertext=crypto.encrypt(KEY), last4=KEY[-4:])
    assert str(credential) == "exa key …abcd"
    assert KEY not in repr(credential) and KEY not in credential.ciphertext
    assert services.reveal(credential) == KEY


def test_only_gemini_and_exa_keys_are_offered() -> None:
    """People Data Labs and Hunter are gone (delta 2026-12-08): no key page, no choice."""
    assert set(guides.GUIDES) == {"gemini", "exa"}
    assert set(ApiCredential.Provider.values) == {"gemini", "exa"}


@pytest.mark.parametrize("provider", ["gemini", "exa"])
def test_each_guide_has_the_specs_four_steps_and_notes(provider: str) -> None:
    guide = guides.GUIDES[provider]
    assert guide.site_url.startswith("https://") and guide.key_page_url.startswith("https://")
    for shot in guide.shots:
        image = STATIC / shot.path
        assert image.is_file(), shot.path
        assert shot.alt and shot.caption
        with Image.open(image) as picture:  # the page reserves this space while it loads
            assert picture.size == (shot.width, shot.height), shot.path
    notes = " ".join(guide.notes)
    for point in ("Free", "card", "What goes where", "delete the key"):
        assert point in notes
    assert len(guide.faq) >= 2
