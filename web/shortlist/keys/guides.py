# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""What each guided key screen says (spec 3.12): the same 4 steps for every provider,
written out as text (delta 2026-12-09: the screenshots read as clutter on a phone).

A label in [brackets] is a button or menu item on the provider's own page; the key page
shows it as a small key-cap so it can be spotted at a glance (`ui_labels`).

Gemini's were checked in Google's AI Studio docs (aistudio.google.com/docs: api-key,
troubleshooting, verification, rate-limits, api-errors, troubleshoot-ai-studio) on
2026-12-09: a new user gets a Google Cloud project and a key once they accept AI Studio's
terms (the API Keys page then lists it under "Default Gemini Project", Billing Tier "Free
tier"); unrestricted keys carry an "Unrestricted" label (hover it, Add restrictions,
Restrict to Gemini API only, Restrict key); dormant unrestricted keys show "Blocked" and
can't be fixed, only replaced; free-tier eligibility is decided per project, and a new key
in the same project doesn't change it; extra projects and ones made outside AI Studio
need a phone check (Projects, Verify project, Verify device, scan the QR code with an
Android phone with Google Play services or an iPhone on iOS 16.4+, as Owner or Editor);
daily limits are per project and reset at midnight Pacific time; 503 means Google is
overloaded; AI Studio needs an adult account, an allowed region (India is one) and, on a
school or work account, an admin who hasn't turned it off. Google's answer to a project
without the free tier is to set up billing: Shortlist never suggests that.

Exa's were checked in its dashboard and docs (exa.ai/docs/admin: billing, error-codes)
on 2026-12-08 and 2026-12-09: sign-in with a Google account works, keys are at
dashboard.exa.ai/api-keys (Secret Key column, Create Key), every team gets $10 of credit
a month (it resets on the 1st and doesn't pile up) plus a one-time $10 for finishing
onboarding, no payment method is needed, a used-up team gets 402 NO_MORE_CREDITS, a bad
key 401 INVALID_API_KEY, too many requests 429 and an overloaded Exa 503.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Step:
    title: str
    lines: tuple[str, ...]


@dataclass(frozen=True)
class Fix:
    """A known snag: what the user sees, what to do, and the provider's own page on it."""

    anchor: str  # the row's id, so a message can point at it
    problem: str
    answer: str
    docs: tuple[tuple[str, str], ...]  # (label, url)


@dataclass(frozen=True)
class Guide:
    provider: str
    name: str
    used_for: str
    site_label: str
    site_url: str
    key_page_url: str
    sign_in: Step  # step 1, under the Open button
    find_key: Step  # step 2
    notes: tuple[tuple[str, str], ...]  # (title, text)
    fixes: tuple[Fix, ...]
    more_help: tuple[tuple[str, str], ...]  # (label, url) under the fixes
    test_note: str = "It uses no credits."  # what step 4's test costs


GOOGLE_DOCS = "https://aistudio.google.com/docs"

GEMINI = Guide(
    provider="gemini",
    name="Gemini",
    used_for="With your own key, every run (fit check, tailored resume, messages) uses "
    "Google's free daily limit on your key instead of Shortlist's free runs, so you can "
    "keep going after your 2 free runs.",
    site_label="Google AI Studio",
    site_url="https://aistudio.google.com/apikey",
    key_page_url="https://aistudio.google.com/apikey",
    sign_in=Step(
        "Sign in to Google AI Studio",
        (
            "Use a personal Google account: school and work accounts often have AI Studio "
            "switched off.",
            "First time there? Accept AI Studio's terms, and it sets up a project and a key "
            "for you.",
        ),
    ),
    find_key=Step(
        "Copy your key",
        (
            "The link opens [API Keys], with your key in the list.",
            "No key yet? Click [Create API key] and choose [Default Gemini Project].",
            "Under Billing Tier it should say [Free tier]. Leave [Set up billing] alone: "
            "Shortlist never needs it.",
            "Click the copy button at the end of the key's row. It copies the whole key.",
        ),
    ),
    notes=(
        ("Free", "AI Studio's free tier costs nothing and needs no card."),
        (
            "Never billed",
            "Don't turn on billing for this project, and it can never charge you. When the "
            "free daily limit is used, requests just pause until it resets at midnight "
            "Pacific time (12:30 or 1:30 pm IST).",
        ),
        (
            "What goes where",
            "Your key is stored encrypted, and only Shortlist's AI service uses it, to call "
            "Gemini for your runs. Gemini gets your resume with your name, email, phone and "
            "links removed, and the job post; never your key or your contact details. We "
            "only ever show the key's last 4 characters.",
        ),
        (
            "Google's side",
            "On the free tier, Google may use what's sent to Gemini to improve its products.",
        ),
        ("Yours to remove", "You can delete the key here anytime."),
    ),
    fixes=(
        Fix(
            "key-refused",
            "Shortlist says Google didn't accept my key.",
            "Copy it again with the copy button and paste all of it. If AI Studio shows "
            "[Unrestricted] next to the key, hover over that label, click [Add "
            "restrictions], choose [Restrict to Gemini API only], then [Restrict key]. "
            "Google no longer accepts unrestricted keys.",
            (
                (
                    "Google: restrict your key",
                    f"{GOOGLE_DOCS}/api-key#method-a-restrict-the-key-"
                    "to-the-gemini-api-only-ai-studio",
                ),
            ),
        ),
        Fix(
            "key-blocked",
            "My key shows Blocked, or it stopped working.",
            "Google blocks unrestricted keys that sat unused for a long time, and a blocked "
            "key can't be unblocked. Click [Create API key] to make a new one, paste it here, "
            "then delete the old one in AI Studio.",
            (("Google: blocked keys", f"{GOOGLE_DOCS}/api-key#blocked-keys"),),
        ),
        Fix(
            "free-tier",
            "AI Studio says the free tier isn't available for my project.",
            "Google decides which projects get the free tier, and doesn't say why. A new key "
            "in the same project won't change it. Open [Projects] in AI Studio, create a new "
            "project, verify it if asked (see the next answer), and make a key there. If "
            "that project has no free tier either, only Google can change it. Don't set up "
            "billing for Shortlist.",
            (
                (
                    "Google: free tier unavailable",
                    f"{GOOGLE_DOCS}/troubleshooting#free-tier-unavailable",
                ),
            ),
        ),
        Fix(
            "verify",
            "AI Studio asks me to verify my project.",
            "Google wants a quick phone check for extra projects, and for projects made "
            'outside AI Studio (named like "My Project 12345"). Open [Projects], click '
            "[Verify project], then [Verify device], and scan the QR code with your phone. "
            "It needs an Android phone with Google Play services, or an iPhone on iOS 16.4 "
            "or later; a computer can't do it.",
            (
                ("Google: verify a project", f"{GOOGLE_DOCS}/verification#verify-project"),
                ("Phones that work", f"{GOOGLE_DOCS}/verification#device-requirements"),
            ),
        ),
        Fix(
            "daily-limit",
            "It says my free daily limit is used.",
            "The free tier allows a set number of requests a day for each project. The count "
            "resets at midnight Pacific time (12:30 or 1:30 pm IST), and your runs carry on "
            "after that. There's no need to turn on billing.",
            (("Google: how limits work", f"{GOOGLE_DOCS}/rate-limits#how-rate-limits-work"),),
        ),
        Fix(
            "busy",
            "It says Google is busy, or couldn't be reached.",
            "That's Google's servers being overloaded for a moment, not your key or your "
            "limit. Wait a minute and try again.",
            (("Google: error codes", f"{GOOGLE_DOCS}/api-errors#api-error-codes"),),
        ),
        Fix(
            "account",
            "AI Studio won't open for my account.",
            "A school or work account may have it switched off by its admin: use a personal "
            "Google account. AI Studio also needs you to be 18 or older and in a country it "
            "serves (India is one). If you're on a VPN, turn it off and reload.",
            (
                (
                    "Google: school and work accounts",
                    f"{GOOGLE_DOCS}/troubleshoot-ai-studio#workspace-and-verification",
                ),
                ("Age check", f"{GOOGLE_DOCS}/troubleshoot-ai-studio#age-requirements"),
                ("Countries", f"{GOOGLE_DOCS}/available-regions"),
            ),
        ),
    ),
    more_help=(("Google AI Studio troubleshooting", f"{GOOGLE_DOCS}/troubleshooting"),),
)

EXA_DOCS = "https://exa.ai/docs/admin"

EXA = Guide(
    provider="exa",
    name="Exa",
    used_for="Shortlist searches the web with Exa to find people at a company and their "
    "work emails. Each user gets a few free searches a day on Shortlist's key; with your "
    "own key you can keep going after those, on Exa's free credit instead.",
    site_label="Exa",
    site_url="https://dashboard.exa.ai/",
    key_page_url="https://dashboard.exa.ai/api-keys",
    sign_in=Step(
        "Sign in to Exa",
        (
            "Click [Continue with Google] and pick your Google account.",
            "New accounts get free credit straight away, and Exa doesn't ask for a card. "
            "Finish its short onboarding for a one-time $10 extra.",
        ),
    ),
    find_key=Step(
        "Copy your key",
        (
            "In the menu on the left, under Management, click [API Keys].",
            "Your key is in the Secret Key column. Click it to copy it.",
            "No key yet? Click [Create Key], then copy the new one.",
            "Skip [Upgrade to Growth] and [Add credits]: the free credit is all Shortlist needs.",
        ),
    ),
    notes=(
        (
            "Free",
            "Exa gives every account $10 of credit a month, plus a one-time $10 for "
            "finishing its short onboarding. It doesn't ask for a card.",
        ),
        (
            "Never billed",
            "Don't add a payment method on Exa. Then it can never charge you: when the "
            "credit is used up, searches just stop until it comes back on the 1st.",
        ),
        (
            "What it costs",
            "Finding people is about 4 cents, a company's emails about 3 cents, one "
            "person's email about 1 cent. So $10 lasts a few hundred searches.",
        ),
        (
            "Ours first",
            "Your key is used only after today's free searches on Shortlist's key are used, "
            "so those stay free for you.",
        ),
        (
            "What goes where",
            "Your key is stored encrypted and is sent only to Exa. Exa gets the company, "
            "role and city of the job, your college's name, and, when you search for "
            "someone's email, their name. We only ever show the key's last 4 characters.",
        ),
        ("Yours to remove", "You can delete the key here anytime."),
    ),
    fixes=(
        Fix(
            "key-refused",
            "Shortlist says Exa didn't accept my key.",
            "Open [API Keys] in Exa, click the key in the Secret Key column to copy it, and "
            "paste all of it. If that key was deleted, click [Create Key] and use the new "
            "one.",
            (("Exa: error codes", f"{EXA_DOCS}/error-codes"),),
        ),
        Fix(
            "credit",
            "It says my Exa credit is used up.",
            "Exa's free $10 comes back on the 1st of each month; unused credit doesn't carry "
            "over. Until then, the free LinkedIn search links on each job still work. "
            "There's no need to add a card.",
            (("Exa: free credits", f"{EXA_DOCS}/billing#starter-plan-credits"),),
        ),
        Fix(
            "busy",
            "It says Exa didn't answer.",
            "Exa is busy or briefly down. Wait a minute and try again; Exa's status page "
            "shows when something's wrong on its side.",
            (
                ("Exa: error codes", f"{EXA_DOCS}/error-codes"),
                ("Exa status", f"{EXA_DOCS}/status"),
            ),
        ),
    ),
    more_help=(("Email Exa support", "mailto:support@exa.ai"),),
    test_note="It runs one small search, about $0.004 of your free Exa credit.",
)

GUIDES = {GEMINI.provider: GEMINI, EXA.provider: EXA}
