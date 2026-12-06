"""What each guided key screen says (spec 3.12): the same 4 steps for every provider.

PDL's details were checked in its docs in December 2026: sign-up at
peopledatalabs.com/signup with a work email (personal addresses aren't accepted), the
key under Account > API Keys, and a free plan of up to 100 people a month. Its sign-up
steps don't mention a card. Gemini and Hunter screens come with their blocks.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Shot:
    path: str  # under static/; placeholders until Yuvraj records real screenshots
    alt: str
    caption: str


@dataclass(frozen=True)
class Guide:
    provider: str
    name: str
    used_for: str
    site_label: str
    site_url: str
    key_page_url: str
    shots: tuple[Shot, ...]
    notes: tuple[str, ...]
    faq: tuple[tuple[str, str], ...]


PDL = Guide(
    provider="pdl",
    name="People Data Labs",
    used_for="Shortlist uses it to find up to 5 people at a company who could refer you, "
    "with a link to each one's LinkedIn profile.",
    site_label="People Data Labs",
    site_url="https://www.peopledatalabs.com/signup",
    key_page_url="https://dashboard.peopledatalabs.com/api-keys",
    shots=(
        Shot(
            "img/keys/pdl-1-sign-up.svg",
            "People Data Labs' sign-up page, with the work email box",
            "Sign up with your work email. Every new account starts on the free plan.",
        ),
        Shot(
            "img/keys/pdl-2-api-keys.svg",
            "The API Keys page in PDL's dashboard, with the Active Key's copy button",
            "Open Account, then API Keys, and copy the Active Key.",
        ),
    ),
    notes=(
        "Free: PDL's free plan covers up to 100 people a month. Its sign-up steps don't "
        "ask for a card.",
        "PDL asks for a work email and doesn't accept personal ones like Gmail. A college "
        "email may work; we haven't been able to check.",
        "What goes where: your key is stored encrypted and is sent only to PDL. PDL gets "
        "the company, role and city of the job you're looking at, and your college's name; "
        "never your resume. We only ever show the key's last 4 characters.",
        "Each search uses at most 5 credits, and we show how many you have before you "
        "spend any. Testing your key here uses none.",
        "You can delete the key here anytime.",
    ),
    faq=(
        (
            "PDL says my email isn't allowed.",
            "PDL accepts work emails only. Try your college email. Without a key, the free "
            "LinkedIn search links on each job still work.",
        ),
        (
            "Shortlist says my key isn't valid.",
            "Copy the Active Key again from Account > API Keys with its copy button and "
            "paste it here. If you rolled (replaced) the key on PDL, paste the new one.",
        ),
        (
            "My credits ran out.",
            "PDL's free credits renew each month. Until then, use the free LinkedIn search "
            "links on each job.",
        ),
    ),
)

GUIDES = {PDL.provider: PDL}
