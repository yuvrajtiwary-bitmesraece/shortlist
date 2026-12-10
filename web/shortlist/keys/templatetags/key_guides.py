# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The key guide's text (keys/guides.py) on the page.

    {% load key_guides %}
    {{ line|ui_labels }}

A [Label] in a guide's text names a button or menu item on the provider's own page; it
shows as a small key-cap (`.ui-label`) so it stands out from the sentence around it.
Everything else is escaped as usual.
"""

import re

from django import template
from django.utils.html import conditional_escape, format_html
from django.utils.safestring import SafeString

register = template.Library()

_LABEL = re.compile(r"\[([^\[\]]+)\]")


@register.filter
def ui_labels(text: str) -> SafeString:
    html = SafeString("")
    # split() with one group alternates: text, label, text, label, ..., text.
    for i, part in enumerate(_LABEL.split(str(text))):
        if i % 2:
            html += format_html('<span class="ui-label">{}</span>', part)
        else:
            html += conditional_escape(part)
    return html
