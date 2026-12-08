# 10. Nothing is sent on the user's behalf

- **Status:** accepted, Blocks 5–8

## Context

Shortlist writes connection notes, referral requests, cold emails and follow-ups. Sending them automatically would need Gmail permissions or LinkedIn automation. LinkedIn automation breaks its terms, and broad Gmail permissions are a large trust ask for a job seeker.

## Decision

- **Email:** "Open in Gmail" opens a compose window with the address, subject and body filled in. The user presses Send. Shortlist never asks for Gmail permissions and never reads mail.
- **LinkedIn:** Shortlist shows the person's public profile link and the message; the user opens LinkedIn and sends it. No scraping and no automation. People come from People Data Labs on the user's own key, which returns public LinkedIn URLs. *(Update 2026-12-08: they now come from Exa's search of public profiles; PDL is gone.)*
- **Applications:** no auto-apply. The user marks what they did ("I applied", "Request sent", "I sent it"), and the tracker plans follow-ups from that.

## Consequences

- A few more clicks per application, and the tracker knows only what the user tells it.
- No account bans, and no tokens that could send email if leaked.

## Alternatives considered

- **The Gmail API with send scope:** not a basic sign-in scope, so it needs Google's verification (spec section 2), and it's a permission most users shouldn't grant.
- **Browser automation for LinkedIn:** against LinkedIn's terms, and fragile.
