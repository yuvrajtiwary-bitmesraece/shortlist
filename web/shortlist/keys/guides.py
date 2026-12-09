"""What each guided key screen says (spec 3.12): the same 4 steps for every provider.

Gemini's were checked in Google's API key, pricing and rate-limit docs in December
2026: AI Studio makes a Google Cloud project and a key for a new user once they accept
its terms; the free tier is free of charge and its content is used to improve Google's
products; daily limits reset at midnight Pacific time, per project; and unrestricted
old-style keys are refused ("Restrict to Gemini API only" fixes them).

Exa's were checked in its dashboard and docs on 2026-12-08: sign-in with a Google account
works (Shortlist's own account is a personal Gmail one), keys are at
dashboard.exa.ai/api-keys, every team gets $10 of credit a month (it resets on the 1st
and doesn't pile up) plus a one-time $10 for finishing onboarding, no payment method is
needed, and a team whose credit is used up gets "402 Payment Required": nothing is
billed unless someone adds a card and buys credits.

The screenshots were taken on 2026-12-09: the sign-in pages in a fresh browser profile,
the API Keys pages in a signed-in account with the name, email, avatar, other projects,
project IDs and every character of the keys replaced on the page before the capture.
The purple rings mark what to click.

Free tier unavailable (Google's AI Studio docs, troubleshooting#free-tier-unavailable and
verification, read 2026-12-09): Google decides eligibility per Google Cloud project and
doesn't say why; a new key in the same project doesn't help; projects made outside AI
Studio, and extra projects, need a phone check before the free tier works.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Shot:
    path: str  # under static/
    alt: str
    caption: str
    width: int  # the image's own size, so the page doesn't jump while it loads
    height: int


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
    test_note: str = "It uses no credits."  # what step 4's test costs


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
            "img/keys/gemini-1-sign-in.webp",
            "Google's sign-in page, continuing to Google AI Studio",
            "Sign in with your Google account and accept AI Studio's terms. It makes a "
            "project and a key for you.",
            474,
            548,
        ),
        Shot(
            "img/keys/gemini-2-api-keys.webp",
            "Google AI Studio's API Keys page, with the Create API key button and the "
            "key's copy button circled",
            "On the API Keys page, copy your key with its copy button. No key yet? Click "
            "Create API key. Its Billing Tier should say Free tier.",
            1120,
            305,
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
            "AI Studio says the free tier isn't available for my project.",
            "Google decides which projects get the Gemini API's free tier, and doesn't say "
            "why one doesn't. Shortlist can't change that, and a new key in the same project "
            "won't help. Instead, open Projects in AI Studio, click Create a new project and "
            "make a key there. If AI Studio asks you to verify the project with your phone, "
            'do that: projects made in Google Cloud console (named like "My Project 12345") '
            "always need it. If the new project says Free tier unavailable too, only Google "
            "can change it. Don't set up billing for Shortlist.",
        ),
        (
            "AI Studio isn't available for my account.",
            "A school or work Google account may have it turned off. Try a personal Google "
            "account.",
        ),
    ),
)

EXA = Guide(
    provider="exa",
    name="Exa",
    used_for="Shortlist searches the web with Exa to find people at a company and their "
    "work emails. Each user gets a few free searches a day on Shortlist's key; with your "
    "own key you can keep going after those, on Exa's free credit instead.",
    site_label="Exa",
    site_url="https://dashboard.exa.ai/",
    key_page_url="https://dashboard.exa.ai/api-keys",
    shots=(
        Shot(
            "img/keys/exa-1-sign-in.webp",
            "Exa's sign-in page, with Continue with Google circled",
            "Sign in with your Google account. New accounts get free credit straight away.",
            440,
            416,
        ),
        Shot(
            "img/keys/exa-2-api-keys.webp",
            "The API Keys page in Exa's dashboard, with API Keys in the menu and the "
            "secret key circled",
            "Open API Keys and click your key to copy it. No key yet? Click Create Key.",
            1495,
            645,
        ),
    ),
    notes=(
        "Free: Exa gives every account $10 of credit a month, plus a one-time $10 for "
        "finishing its short onboarding. It doesn't ask for a card.",
        "Don't add a payment method on Exa. Then it can never charge you: when the credit "
        "is used up, searches just stop until it comes back on the 1st.",
        "What it costs: finding people is about 4 cents, a company's emails about 3 cents, "
        "one person's email about 1 cent. So $10 lasts a few hundred searches.",
        "Your own key is used only after today's free searches on Shortlist's key are used, "
        "so those stay free for you.",
        "What goes where: your key is stored encrypted and is sent only to Exa. Exa gets "
        "the company, role and city of the job, your college's name, and, when you search "
        "for someone's email, their name. We only ever show the key's last 4 characters.",
        "You can delete the key here anytime.",
    ),
    faq=(
        (
            "Shortlist says my key isn't valid.",
            "Open API Keys in Exa's dashboard, copy the key with its copy button and paste "
            "all of it here.",
        ),
        (
            "It says my Exa credit is used up.",
            "Exa's free credit comes back on the 1st of the month. Until then, the free "
            "LinkedIn search links on each job still work.",
        ),
    ),
    test_note="It runs one small search, about $0.004 of your free Exa credit.",
)

GUIDES = {GEMINI.provider: GEMINI, EXA.provider: EXA}
