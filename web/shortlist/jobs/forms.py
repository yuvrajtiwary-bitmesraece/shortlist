# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from typing import Any

from django import forms

from shortlist.common.forms import LongTextField
from shortlist.profiles.forms import AREA, INPUT

from .models import DESCRIPTION_MAX
from .text import MIN_JOB_CHARS


class JobForm(forms.Form):
    text = LongTextField(
        label="Paste the job post",
        required=False,
        max_length=DESCRIPTION_MAX,
        widget=forms.Textarea(attrs={"rows": 12, "class": AREA}),
        help_text="The whole post: role, requirements, location. Up to 12,000 characters.",
        error_messages={
            "max_length": "That's longer than 12,000 characters. Paste the main part: "
            "the role, the requirements and the location."
        },
    )
    url = forms.URLField(
        label="…or a link to it",
        required=False,
        max_length=2000,
        assume_scheme="https",
        widget=forms.URLInput(attrs={"class": INPUT, "placeholder": "https://"}),
        help_text="Greenhouse, Lever, Ashby, Workday, Workable, Zoho Recruit and most company "
        "career pages work. For LinkedIn and Naukri, paste the text.",
    )

    def clean(self) -> dict[str, Any]:
        data = super().clean() or {}
        text, url = data.get("text", ""), data.get("url", "")
        if self.errors:
            return data
        if not text and not url:
            raise forms.ValidationError("Paste the job text, or a link to the post.")
        if text and len(text) < MIN_JOB_CHARS:
            self.add_error("text", "That's too short for a job post. Paste the whole post.")
        return data
