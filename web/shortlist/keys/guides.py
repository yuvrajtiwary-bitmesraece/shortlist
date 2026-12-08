"""What each guided key screen says (spec 3.12): the same 4 steps for every provider.

PDL's details were checked in its docs in December 2026: sign-up at
peopledatalabs.com/signup with a work email (personal addresses aren't accepted), the
key under Account > API Keys, and a free plan of up to 100 people a month. Its sign-up
steps don't mention a card.

Gemini's were checked in Google's API key, pricing and rate-limit docs in December
2026: AI Studio makes a Google Cloud project and a key for a new user once they accept
its terms; the free tier is free of charge and its content is used to improve Google's
products; daily limits reset at midnight Pacific time, per project; and unrestricted
old-style keys are refused ("Restrict to Gemini API only" fixes them).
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

GEMINI = Guide(
    provider="gemini",
    name="Gemini",
    used_for="With your own key, every run (fit check, tailored resume, messages) uses "
    "Google's free daily limit on your key instead of Shortlist's free runs, so you can "
    "keep going after your 2 free runs.",
    site_label="Google AI Studio",
    site_url="https://aistudio.google.com/apikey",
    key_page_url="https://aistudio.google.com/apikey",
    shots=(
        Shot(
            "img/keys/gemini-1-ai-studio.svg",
            "Google AI Studio's API Keys page after signing in with Google",
            "Sign in with your Google account and accept AI Studio's terms. It makes a "
            "project and a key for you.",
        ),
        Shot(
            "img/keys/gemini-2-api-keys.svg",
            "The API Keys page in Google AI Studio, with the key's copy button",
            "On the API Keys page, copy your key. No key yet? Click Create API key.",
        ),
    ),
    notes=(
        "Free: AI Studio's free tier costs nothing and needs no card.",
        "Don't turn on billing in Google Cloud for this project. Then it can never "
        "charge you: when the free daily limit is used, requests just stop until it "
        "resets (midnight Pacific time, 12:30 or 1:30 pm IST).",
        "What goes where: your key is stored encrypted, and only Shortlist's AI service "
        "uses it, to call Gemini for your runs. Gemini gets your resume lines with your "
        "name, email, phone and links removed, and the job post; never your key or your "
        "contact details. We only ever show the key's last 4 characters.",
        "On the free tier, Google may use what's sent to Gemini to improve its products.",
        "You can delete the key here anytime.",
    ),
    faq=(
        (
            "Shortlist says my key isn't valid.",
            "Open API Keys in AI Studio, copy the key with its copy button and paste all "
            "of it. If the key shows as Unrestricted, click Add restrictions, choose "
            "Restrict to Gemini API only, then Restrict key: Google refuses unrestricted "
            "older keys.",
        ),
        (
            "It says my free daily limit is used.",
            "Google's free tier has a daily limit per project. It resets at midnight "
            "Pacific time (12:30 or 1:30 pm IST). Don't turn on billing to get past it.",
        ),
        (
            "AI Studio isn't available for my account.",
            "A school or work Google account may have it turned off. Try a personal Google "
            "account.",
        ),
    ),
)

# Hunter's guide went with Hunter (delta 2026-12-08): work emails need no key now.
GUIDES = {GEMINI.provider: GEMINI, PDL.provider: PDL}
