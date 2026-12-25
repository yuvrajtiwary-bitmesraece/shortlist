# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""The Settings page's message settings (spec 3.8, 3.16) and the answers form."""

import re
from typing import Any

from django import forms

from shortlist.common.forms import LongTextField
from shortlist.profiles.forms import AREA, INPUT

from . import templates
from .brief import MAX_CHARS as BRIEF_MAX_CHARS

MAX_QUESTIONS = 5
MAX_QUESTION_CHARS = 500


class MessageSettingsForm(forms.Form):
    brief_line = forms.CharField(
        label="Your one-line brief",
        max_length=BRIEF_MAX_CHARS,
        required=False,
        help_text="Goes into every message as {brief}. Leave it empty and we'll write it "
        "from your profile again.",
        widget=forms.TextInput(attrs={"class": INPUT, "data-counter": "", "maxlength": "200"}),
    )
    linkedin_premium = forms.BooleanField(
        label="I have LinkedIn Premium (connection notes up to 300 characters)",
        required=False,
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        for field in templates.FIELDS:
            widget: forms.Widget
            attrs = {"class": AREA, "data-counter": "", "maxlength": str(field.max_chars)}
            if field.rows == 1:
                widget = forms.TextInput(attrs=attrs)
            else:
                widget = forms.Textarea(attrs={**attrs, "rows": str(field.rows)})
            self.fields[field.kind] = LongTextField(
                label=field.label,
                max_length=field.max_chars,
                required=False,
                strip=False,
                help_text=field.help,
                widget=widget,
            )

    def template_fields(self) -> list[forms.BoundField]:
        return [self[field.kind] for field in templates.FIELDS]

    def templates_have_errors(self) -> bool:
        """The templates fold opens when one of them needs fixing."""
        return any(self.errors.get(field.kind) for field in templates.FIELDS)

    def clean(self) -> dict[str, Any]:
        cleaned = super().clean() or {}
        for kind in templates.KINDS:
            value = (cleaned.get(kind) or "").strip()
            if not value:
                cleaned[kind] = templates.defaults()[kind]  # empty: back to the default
                continue
            for error in templates.placeholder_errors(kind, value):
                self.add_error(kind, error)
            cleaned[kind] = value
        return cleaned


# A line that only states a limit: "0/300", "(max 150 words)", "Character limit: 500 *".
# Copied off a form, it comes on its own line under the question it belongs to.
_ONLY_A_LIMIT = re.compile(
    r"[\W\d]*(?:(?:allowed|and|answer|at|char(?:acter)?s?|count|exceed|in|including|is|least|left"
    r"|length|less|limit|max(?:imum)?|min(?:imum)?|more|most|not|of|optional|or|remaining"
    r"|required|spaces|than|to|under|up|words?)\b[\W\d]*)*",
    re.IGNORECASE,
)


class AnswersForm(forms.Form):
    questions = LongTextField(
        label="Questions from the application",
        help_text=(
            f"One question per line, up to {MAX_QUESTIONS}. If the form sets a limit, add it: "
            "Why do you want to join us? (150 words)"
        ),
        max_length=MAX_QUESTIONS * (MAX_QUESTION_CHARS + 1),
        widget=forms.Textarea(attrs={"class": AREA, "rows": "4"}),
    )

    def clean_questions(self) -> list[str]:
        lines = [" ".join(q.split()) for q in self.cleaned_data["questions"].splitlines()]
        questions: list[str] = []
        for line in filter(None, lines):
            if not _ONLY_A_LIMIT.fullmatch(line):
                questions.append(line)
            elif questions:
                questions[-1] += f" {line}"
        if not questions:
            raise forms.ValidationError("Paste at least one question.")
        if len(questions) > MAX_QUESTIONS:
            raise forms.ValidationError(f"Paste at most {MAX_QUESTIONS} questions at a time.")
        if any(len(q) > MAX_QUESTION_CHARS for q in questions):
            raise forms.ValidationError(
                f"Each question can be at most {MAX_QUESTION_CHARS} characters."
            )
        return questions
