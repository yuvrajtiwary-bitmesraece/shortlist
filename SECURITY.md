# Security policy

Shortlist holds resumes, job searches and API keys, so security reports are welcome and taken seriously.

## Reporting a vulnerability

**Please don't open a public issue.** Report it privately through GitHub instead:

1. Open the repository's [**Security** tab → **Report a vulnerability**](https://github.com/yuvrajtiwary-bitmesraece/shortlist/security/advisories/new).
2. Describe what you found, where (a URL or a file and line), the steps to reproduce it, and what an attacker could do with it.

Only the maintainer sees the report. You'll get a reply as soon as possible, a fix will be worked on in private, and you'll be credited in the release notes if you'd like to be.

## Scope

In scope:

- The live site, [tryshortlist.vercel.app](https://tryshortlist.vercel.app), and its AI service.
- The code in this repository.

Out of scope:

- The services Shortlist runs on (Vercel, Supabase, Google, Exa, GitHub). Report those to their owners.
- Denial-of-service or load testing, spam, and social engineering.
- Findings that need a rooted device, a compromised browser or physical access.

## Testing safely

- Use the read-only [demo account](https://tryshortlist.vercel.app/demo) or your own account. Never access, change or delete another user's data.
- Don't run automated scanners against the live site. It runs on free tiers, and heavy traffic takes it down for everyone.
- If you come across someone else's personal data, stop, don't keep a copy, and say so in your report.

## Supported versions

Only the latest release and `main` get security fixes. The live site always runs `main`.

## What's already in place

Contact details are masked before any model call, user keys are encrypted at rest, tokens between the services are short-lived and signed, fetched job links go through an address guard, and pages use a strict content security policy. CodeQL, Dependabot and `pip-audit` run on every change. Details: [docs/how-it-works.md](docs/how-it-works.md) and [docs/privacy.md](docs/privacy.md).
