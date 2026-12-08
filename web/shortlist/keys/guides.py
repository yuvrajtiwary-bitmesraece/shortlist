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

Exa's were checked in its dashboard and docs on 2026-12-08: sign-in with a Google account
works (Shortlist's own account is a personal Gmail one), keys are at
dashboard.exa.ai/api-keys, every team gets $10 of credit a month (it resets on the 1st
and doesn't pile up) plus a one-time $10 for finishing onboarding, no payment method is
needed, and a team whose credit is used up gets "402 Payment Required": nothing is
billed unless someone adds a card and buys credits.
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
    test_note: str = "It uses no credits."  # what step 4's test costs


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
            "img/keys/exa-1-sign-in.svg",
            "Exa's dashboard sign-in page, with Continue with Google",
            "Sign in with your Google account. New accounts get free credit straight away.",
        ),
        Shot(
            "img/keys/exa-2-api-keys.svg",
            "The API Keys page in Exa's dashboard, with a key's copy button",
            "Open API Keys and copy your key. No key yet? Create one.",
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

REOON = Guide(
    provider="reoon",
    name="Reoon",
    used_for="Shortlist asks a company's mail server, through Reoon, whether a likely "
    "address exists before you email it. Each user gets a few free checks a day on "
    "Shortlist's key; with your own key you can keep going after those, on Reoon's free "
    "checks instead.",
    site_label="Reoon Email Verifier",
    site_url="https://emailverifier.reoon.com/",
    key_page_url="https://emailverifier.reoon.com/api-settings/",
    shots=(
        Shot(
            "img/keys/reoon-1-sign-up.svg",
            "Reoon Email Verifier's sign-up page",
            "Sign up for Reoon Email Verifier with your email or Google account.",
        ),
        Shot(
            "img/keys/reoon-2-api-keys.svg",
            "Reoon's API & Integrations page, with Create New API Key",
            "Open API & Integrations, press Create New API Key, name it Shortlist and copy it.",
        ),
    ),
    notes=(
        "Free: Reoon gives every account 20 checks a day, plus 100 one-time credits. It "
        "doesn't ask for a card.",
        "Don't buy credits or add a payment method on Reoon. Then it can never charge you: "
        "when today's checks are used, they come back tomorrow.",
        "Each check is one credit. Checking how a company's addresses look tries up to 3 "
        "forms of one name, so up to 3 credits.",
        "Your own key is used only after today's free checks on Shortlist's key are used, "
        "so those stay free for you.",
        "What goes where: your key is stored encrypted and is sent only to Reoon. Reoon "
        "gets only the address being checked. It asks the company's mail server whether "
        "the address exists; nothing is sent to that person. We only ever show the key's "
        "last 4 characters.",
        "You can delete the key here anytime.",
    ),
    faq=(
        (
            "Shortlist says my key isn't valid.",
            "Open API & Integrations in Reoon, copy the key again and paste all of it here.",
        ),
        (
            "It says my Reoon checks are used up.",
            "Reoon's free checks come back the next day. Until then, a likely address can "
            "still bounce, so LinkedIn is the safer way to reach that person.",
        ),
    ),
    test_note="It only asks Reoon how many checks your key has left, so it uses none.",
)

# Hunter's guide went with Hunter (delta 2026-12-08): work emails need no key now.
GUIDES = {
    GEMINI.provider: GEMINI,
    PDL.provider: PDL,
    EXA.provider: EXA,
    REOON.provider: REOON,
}
