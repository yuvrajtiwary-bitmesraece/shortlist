# Changelog

Notable changes to Shortlist. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- **Link previews.** Sharing the site on LinkedIn, WhatsApp, X or Slack shows a card with the product picture, title and a one-line description (Open Graph tags).
- **Launch warm-up and uptime check.** A GitHub Actions workflow, run by hand with a number of hours, checks both services every minute so they stay loaded while a busy post brings people in. On its own it checks every 3 hours, and GitHub emails when the site fails 3 checks in a row.
- **More job links work.** Workable links, and Greenhouse jobs shown on a company's own site, are read from their public job data. Career pages drawn by JavaScript are read when they publish their job data for search engines, and so are Zoho Recruit and Oracle career sites.

### Fixed

- "I applied" pressed right after "I sent it" or "Request sent" remembers them. It saved "Applied on their site" alone unless the page had been reloaded, so the people you had written to got no follow-ups. Applications still waiting get their missing channels back.
- Typing in another box while a check runs can't answer its question any more. The keyboard jumped to "Yes, continue", and the next space pressed it.
- The second look at your edits ("Keep them anyway?") stays on the page. A quick one was cleared away as it arrived, leaving nothing to press until a reload.
- What you typed in a message, a note or an answer stays when something else on its card is pressed or a check finishes, with the cursor where it was.
- **Delete this key** asks first, as it was meant to.
- An open page keeps working after you sign in again in another tab. **Approve** was refused, and the reload it asked for lost your edits.
- **Back** no longer brings a form that says "Saving…" for ever, or a list from before your last check.
- A job open in two tabs follows what the other one did, and a check whose first answer got lost is found again.
- A request that never gets an answer ends with a message, and one lost reply no longer stops a running check from showing its progress.
- The number of free checks left is right as soon as a check ends.
- With a keyboard or a screen reader, pressing a button on a card leaves you at that card, not at the top of the page.
- Pressing a button twice, or in two tabs, counts once: one bounce was counted for several people, and "They replied" or an email could show twice in the history. Answers are drafted once however often the button is pressed.
- The Jobs and Applications pages have a next page. Jobs stopped at the newest 100 and Applications at the newest 200, and older ones couldn't be reached.
- A check that fails at its very end always says so. If the database dropped the connection at that moment, the check stayed "running" and blocked new ones for ten minutes. One that was cut off is now closed after six.
- If one AI model hangs, there is time left to ask the next one. It used up the whole wait before.
- A rewrite of your resume that has more problems than the draft before it is thrown away, and a reworded line that lost its link goes back to your own words.
- "Keep them anyway" in the resume review covers only the warnings you were shown, not a new edit made beside them.
- Your one-line intro stops calling a finished job your current one: it says "Ex-" once the job's end date passes, and follows a new resume. An intro you wrote yourself is never changed.
- Saving your resume again while a check waits for you offers **Check again**, because the waiting draft was written from the old lines.
- People you emailed or asked for a referral stay on the job's page. They were cleaned up after 30 days if you had marked them as left, and the follow-up then went to nobody.
- "Review your resume" leaves your to-do list once you've applied, and an email you already sent isn't rewritten under you.
- Reminders come every three days as promised, not sometimes every four, and a problem with one account no longer stops everyone else's reminders or follow-ups.
- Pressing "I applied" just as the job is deleted no longer shows an error page. "Delete everything" asks you to wait while a check is still running, so nothing is left behind.
- Corrections to your resume lines stay when you open them again. Uploading the same PDF to fix one more thing showed the first reading, and saving it undid every fix before it. **Edit these lines** on the Evidence page now opens what you saved, and **Start again from the PDF** is there when you want it.
- "They replied" on an old "Any reply?" reminder is saved, and counted in Stats, after day 21 has closed the application. The page said "Marked “Replied”" and saved nothing.
- Your last fit report stays on the job's page when a newer check stops before its own. It disappeared on a reload, while the list still showed its score.
- Undoing "Left the company" puts a person back as "Request sent" or "Accepted", not as someone you never asked.
- A follow-up goes away when it can't reach anyone: the address bounced since, the first email wasn't sent after all, or the person left the company (an emailed one too).
- Shortlist no longer promises a follow-up after the last one, or on a day that has passed.
- The Jobs and Applications pages no longer ask the database about each waiting application in turn, which made them slower the more you had applied for.
- "Find people" no longer uses one of your free searches when Shortlist's own searches are used up and nothing is searched.
- Pasting a job again with its link adds the link. It was dropped if you had pasted the post without one before.
- The demo's waiting application shows its next step. It said the days for follow-ups had passed, on day 9 of 21.
- Uploading a saved resume again no longer loses the links you had typed in for it, which could leave them out of a tailored resume.
- Uploading a resume, adding a job and drafting answers no longer wait for a sleeping AI service to start (about 4 seconds): touching the form wakes it.
- Tapping "They replied" by mistake can be undone: reopening an application brings its follow-ups back, and Stats no longer counts the reply.
- Several people signing up in the same minute no longer stop each other's fit checks. Google counts every resume line as one of 100 searches a minute, so Shortlist now counts them the same way, waits out a short limit, and matches your lines by their words when the day's free limit is used up.
- A resume with more than 100 lines is indexed for search. When the limit stopped it half-way, the finished half was thrown away on every try.
- A PDF with a very long run of characters ("a.a.a.a…") is read in under a second. It could keep the service busy until it timed out. The same goes for a company's web page full of broken tags, and for cleaning emails out of the logs.
- A username made of your name ("LeetCode: asha_verma") is hidden from the AI, and becomes a working link to that profile on your resume. Your own site ("ashaverma.dev") is hidden wherever it's written.
- Your name is also hidden in a resume with a sidebar, where the PDF's text starts with the contact details and the name comes later. It's found by its size on the page, your links and email, or the name on your account.
- Your name is hidden from the AI however your resume's header is laid out: with accents (José, Łukasz), on two lines, next to your job title or pronouns, spaced out, or as a single word. Such names were missed and had to be typed in.
- Resumes made in LaTeX with icons, or in Word, read cleanly. An icon right against your LinkedIn link used to spoil it ("linkedinlinkedin.com"), and Word's bullets left odd characters in your lines.
- Your phone number and name stay hidden from the AI when the PDF has characters nobody sees between the letters, as Google Docs and Canva can leave. They used to slip through.
- Links, GitHub names and emails with a hyphen are read right from PDFs that name it a "soft hyphen": "asha-verma" was saved as "ashaverma", which can be someone else's profile.
- A resume whose font has an unreadable character no longer fails to upload, and one odd EarlyBird message no longer stops the ones after it.
- The finished resume has no empty boxes where a symbol was (✅, ❌, ✨), "3✕" prints as "3×", and "10⁶" is raised again.
- A profile link on the finished resume leaves nothing behind: "GitHub | https://…" printed as "GitHub |", and "LeetCode: https://… (Knight)" as "LeetCode: (Knight)".
- A resume too long for one page keeps every line. It used to lose 16 of them and still run to two pages.
- A power in a resume line stays one: "10⁶ rows" was read as "106 rows".
- A job read from a career page keeps its title and company, which the page's main text often leaves out.
- A link to a job that was taken down, or to a list of jobs, says so instead of saving that page as the job.
- The Stats page and long file names fit a phone's screen.
- An email address that a company's page writes in codes (`\u003ecareers@`, `careers&#64;`, `mailto:%20careers@`) is read as people see it. Some came out with extra letters in front, others weren't found.
- A short link that leads to LinkedIn or Naukri asks for the post's text, like a direct one.
- An onsite job is no longer called "in another city" when your city is "Delhi NCR" or "Pune & Mumbai", when either side uses an old name (Allahabad, Trichy), or when the post names no city ("Anywhere in India").
- The claim checker no longer takes everyday words for tools: "encrypted data at rest" isn't REST and "react faster" isn't React, so honest lines aren't flagged and such words don't count as proof of the tool.
- Messages leave out a place that isn't one place ("Bengaluru, India; Mumbai, India", "US - Remote", "Multiple Locations"), and write "bangalore" as "Bangalore".
- Application answers follow a limit however the form writes it ("Character limit: 300", "Max words: 60", "0/300"), also when it's on the line under the question.
- A tailored resume is no longer sent back for another AI round over lines such as "Successfully migrated…", "Kept uptime at…" or "Phase I", which are fine as they are.
- The fit check looks for every skill a requirement names: "Go" was skipped when the text had "good" in it, and "Java" when it had "JavaScript".
- The page where you confirm your resume no longer warns about lines whose words the PDF split over two lines ("imple-mentation").
- The GitHub import leaves out your profile page's repo and empty repos.
- A resume link is read as your LinkedIn profile only when it's on linkedin.com or one of its subdomains, not any address that ends in "linkedin.com".

## [1.0.0] - 2026-12-11

The first public release: live at [tryshortlist.vercel.app](https://tryshortlist.vercel.app), with a [30-minute walkthrough](https://youtu.be/1CuMwnNoHAo).

### Added

- **Resume to evidence.** Upload a PDF; names, emails, phone numbers and links are masked before any model call. Confirm what was read, and import your public GitHub work.
- **Jobs.** Paste a job post or a link. Greenhouse, Lever, Ashby, Workday and ADP links are read from their public job data; LinkedIn and Naukri posts are pasted as text.
- **Fit check.** Each requirement is marked proven, partial or missing with the evidence it rests on. The score is computed in code, and deal-breakers pause the run and ask first.
- **Tailored resume.** Only your own lines, reworded and checked: numbers and tools against the cited evidence, then a model check. Review every change, then get a one-page Typst PDF with a private share link.
- **Application answers** to form questions, from the job post and your evidence, inside the form's word limit.
- **People who could refer you.** Your own LinkedIn network first, then up to 20 people found on the public web with Exa, grouped by why they could help.
- **Emails.** The hiring inboxes a company publishes, and likely work addresses from public pages. Address patterns are learned from what bounces and what gets through.
- **Messages.** A LinkedIn note, a referral request and a cold email from your templates. Open in Gmail fills in a draft; you send it.
- **Tracking.** I applied starts a reply check on day 5, follow-ups on days 7 and 14 and a close on day 21. *Waiting on you* lists what's next, reminders come by Web Push or a daily email, and Stats shows callbacks by channel.
- **Free tiers.** 2 free runs on Shortlist's key, then your own free Gemini and Exa keys, encrypted at rest.
- **A read-only demo account** that needs no sign-in.
- **Privacy controls.** Download everything as JSON, or delete everything.

### Engineering

- Two services on Vercel in Mumbai: `web` (Django 6.1 + HTMX) and `ai` (FastAPI + LangGraph with Postgres checkpoints), sharing Supabase Postgres with pgvector.
- CI on every pull request: ruff, mypy, unit and integration tests on Postgres, migration and CSS checks, `pip-audit`, CodeQL, a Docker smoke test, and evals on 30 labelled job posts.

### Known issues

- orjson 3.13.0, which LangGraph's Postgres checkpointer requires, has four advisories published on 2026-12-08 to 12-10 (PYSEC-2026-4403 to 4406) and no fixed release yet. CI's dependency audit skips exactly these four until a fix ships.

### License

- Shortlist is under the PolyForm Noncommercial License 1.0.0. Code published before 2026-12-10 was under MIT, and those earlier versions keep that license.

[Unreleased]: https://github.com/yuvrajtiwary-bitmesraece/shortlist/compare/v1.0.0...HEAD
[1.0.0]: https://github.com/yuvrajtiwary-bitmesraece/shortlist/releases/tag/v1.0.0
