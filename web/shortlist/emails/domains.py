# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""A job's company website, from what costs nothing (delta 2026-12-09).

Find people and Find work emails both need it: people's profiles often name a company
by its website ("parsewave.ai" is "Parsewave" on LinkedIn), and the email look-up
reads the site. It used to be worked out only by the email look-up, so Find people
matched fewer profiles on a job nobody had looked up emails for.

In order: the job's own (someone found it already), the job post (an address there
first: the one applicants write to), the company's name when it is a web address
("Parsewave.ai"), and what an earlier look-up for the same company found. Exa's company
search, which costs, stays with the email look-up.
"""

from shortlist.jobs.models import Job
from shortlist.referrers.people import company_aliases, company_key, host_name

from . import finder
from .models import CompanyMail


def in_name(company: str) -> str:
    domain = finder.registrable(host_name(company))
    return "" if not domain or finder.not_a_company_site(domain) else domain


def looked_up(company: str) -> str:
    """The domain an earlier look-up found for this company, by any of its names. One
    found by another name ("CodeRabbit" for "CodeRabbit AI") must be named like it.
    Only rows Exa's company search named carry a company (emails/services._look), so
    no user's post decides another user's domain."""
    key = "".join(company_key(company))
    others = ["".join(a) for a in company_aliases(company)]
    if not key and not others:
        return ""
    rows = CompanyMail.objects.filter(company_key__in=[key, *others]).order_by("-checked_at")
    for found_key, domain in rows.values_list("company_key", "domain")[:5]:
        if found_key == key or finder.names_company(domain, company):
            return str(domain)
    return ""


def known(job: Job, company: str) -> str:
    """The company's domain, if anything free says it; "" otherwise."""
    return (
        job.company_domain
        or finder.domain_in_post(job.url, job.description, company)
        or in_name(company)
        or looked_up(company)
    )


def remember(job: Job, domain: str) -> None:
    """Keep it on the job, so nothing works it out twice."""
    if domain and not job.company_domain:
        job.company_domain = domain[:200]
        Job.objects.filter(pk=job.pk).update(company_domain=job.company_domain)
