# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Sample cards for when no people search is available: Shortlist has no Exa key and
the user hasn't saved one (spec 3.9). Made-up people at a made-up company, always shown
under a "Sample people" banner, with their buttons turned off."""

from dataclasses import dataclass

COMPANY = "Example Corp"


@dataclass(frozen=True)
class SamplePerson:
    full_name: str
    job_title: str
    reasons: tuple[str, ...]


PEOPLE = (
    SamplePerson(
        "Meera Iyer",
        "Senior Software Engineer",
        ("From your college", f"4 yrs at {COMPANY}", "Same role", "Senior"),
    ),
    SamplePerson("Rohan Das", "Engineering Manager", (f"6 yrs at {COMPANY}", "Manager")),
    SamplePerson("Kavya Rao", "Software Engineer", (f"2 yrs at {COMPANY}", "Same role")),
    SamplePerson("Arjun Mehta", "Technical Recruiter", ("Recruiter · Bengaluru",)),
    SamplePerson("Sana Khan", "Principal Engineer", (f"8 yrs at {COMPANY}", "Senior")),
)
