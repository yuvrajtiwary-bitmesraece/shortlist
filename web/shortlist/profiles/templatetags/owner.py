# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Evidence as its owner reads it (ADR 0004).

Evidence is stored masked, because its lines go to the model in later steps: a link is
`[URL_3]`, the name `[NAME]`. On the owner's own pages the real values go back in, so
nobody reads a placeholder. A link shows as its site ("codechef.com") rather than the
whole address, which keeps a line readable.

    {% load owner %}
    {% owner_links item.text %}           links you can open (evidence page)
    {% owner_text e.text as line %}       plain text, safe to truncate (chips)

Both read `contact` (services.owner_contact) from the page's context. Without it, as on
the demo, a token is simply left out.
"""

import re
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

from django import template
from django.utils.html import escape, format_html
from django.utils.safestring import SafeString, mark_safe

from shortlist.profiles.contact import ContactDetails

register = template.Library()

_TOKEN = re.compile(r"\[(?:URL_\d+|NAME|EMAIL|PHONE)\]")
_SPACES = re.compile(r"[ \t]{2,}")


def site(url: str) -> str:
    """'https://www.codechef.com/users/x' -> 'codechef.com'."""
    host = urlsplit(url).hostname or ""
    return host.removeprefix("www.") or url


def _swap(
    text: str,
    contact: object,
    show: Callable[[str], str],
    link: Callable[[str], str],
) -> str:
    """`text` with each token replaced; `show` treats the plain parts and values, `link`
    a known http(s) link. A token with no known value is dropped: a placeholder means
    nothing to a reader."""
    known = contact if isinstance(contact, ContactDetails) else ContactDetails()
    values = {"[NAME]": known.name, "[EMAIL]": known.email, "[PHONE]": known.phone}
    out: list[str] = []
    last = 0
    for match in _TOKEN.finditer(text):
        out.append(show(text[last : match.start()]))
        token = match.group(0)
        if token in values:
            out.append(show(values[token]))
        else:
            url = known.urls.get(token, "")
            out.append(link(url) if url.startswith(("https://", "http://")) else "")
        last = match.end()
    out.append(show(text[last:]))
    return _SPACES.sub(" ", "".join(out)).strip()


def _anchor(url: str) -> str:
    return format_html(
        '<a class="token-link" href="{}" target="_blank" rel="noopener noreferrer">{}</a>',
        url,
        site(url),
    )


@register.simple_tag(takes_context=True)
def owner_links(context: Any, text: object) -> SafeString:
    """HTML: every plain part is escaped, every link built by format_html."""
    return mark_safe(_swap(str(text or ""), context.get("contact"), escape, _anchor))  # noqa: S308


@register.simple_tag(takes_context=True)
def owner_text(context: Any, text: object) -> str:
    """Plain text with each link as its site, for chips and titles that truncate
    (escaped by the template as usual)."""
    return _swap(str(text or ""), context.get("contact"), str, site)
