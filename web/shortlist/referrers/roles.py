# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""From a job's role category (EarlyBird's list, spec 3.5) to a job-title role and
sub-roles (spec 3.9), and the words of job titles in each.

ROLES, SUB_ROLES and LEVELS are the names Shortlist sorts people by: a person found by
web search gets a role and levels from the words of their title (people.py), and the
card's headings and reason tags come from them. A test checks every mapped value is
on these lists.
"""

from dataclasses import dataclass, replace

ROLES = frozenset(
    {
        "advisory", "analyst", "creative", "education", "engineering", "finance",
        "fulfillment", "health", "hospitality", "human_resources", "legal", "manufacturing",
        "marketing", "operations", "partnerships", "product", "professional_service",
        "public_service", "research", "sales", "sales_engineering", "support", "trade",
        "unemployed",
    }
)  # fmt: skip

# Sub-roles by parent role, for the roles we map to.
SUB_ROLES = {
    "engineering": frozenset(
        {
            "chemical", "data_engineering", "data_science", "devops", "electrical", "hardware",
            "industrial", "information_technology", "mechanical", "network", "qa_engineering",
            "security", "software", "web",
        }
    ),
    "human_resources": frozenset({"human_resources", "recruiting", "talent_analytics", "training"}),
    "analyst": frozenset({"business_analyst", "data_analyst", "revenue_operations"}),
    "product": frozenset({"product_design", "product_management"}),
}  # fmt: skip

LEVELS = frozenset(
    {"cxo", "director", "entry", "manager", "owner", "partner", "senior", "training",
     "unpaid", "vp"}
)  # fmt: skip

HR_ROLE = "human_resources"
RECRUITING = "recruiting"  # HR, preferring recruiters
ENGINEERING = "engineering"
SENIOR_LEVELS = ("manager", "director", "senior", "vp")  # preferred in "same role"

# Shown as a reason tag, most senior first.
LEVEL_TAGS = (
    ("cxo", "Executive"),
    ("vp", "VP"),
    ("director", "Director"),
    ("manager", "Manager"),
    ("senior", "Senior"),
)


@dataclass(frozen=True)
class RoleTarget:
    role: str
    sub_roles: tuple[str, ...]
    words: str  # for the free LinkedIn search link, "backend engineer"
    people: str  # its label, "engineers"
    titles: str = ""  # a regex for job titles in this role, for people found by web search


# Job titles by role, for people found by web search (Exa).
# Matched case-insensitively as whole words (wrapped in \b where used).
# A plain "Engineer" ("Founding Engineer", "Principal Engineer II") counts, except
# engineers of something else ("Technical Support Engineer", "Sales Engineer").
_NOT_SOFTWARE = "".join(
    rf"(?<!{word} )"
    for word in (
        "support", "sales", "solutions", "solution", "customer", "field", "success",
        "hardware", "mechanical", "electrical", "civil", "network", "test", "qa", "data",
        "security", "devops", "reliability", "implementation", "presales",
    )
)  # fmt: skip
# "Developer" too, except developer relations ("Developer Advocate", "Developer Experience").
_SOFTWARE = (
    r"(software|sde|swe|developer(?! advocate| relations| experience| evangelist| marketing)|"
    r"programmer|back[- ]?end|front[- ]?end|full[- ]?stack|"
    rf"web|mobile|android|ios|member of technical staff|mts|{_NOT_SOFTWARE}engineer)"
)
_TITLES = {
    "data_engineering": r"(data engineer\w*|etl|big data|analytics engineer\w*)",
    "data_science_ml": (
        r"(data scien\w*|machine learning|ml|ai|applied scien\w*|research scien\w*|"
        r"deep learning|nlp|computer vision)"
    ),
    "devops_sre_cloud": r"(devops|sre|site reliability|platform|cloud|infrastructure|infra)",
    "qa_test": r"(qa|quality|test\w*|sdet|automation)",
    "security": r"(security|appsec|infosec|penetration|cyber\w*)",
    "embedded": r"(embedded|firmware|hardware|electronics|vlsi|fpga)",
    "product_management": r"(product manager|product owner|apm|head of product)",
    "data_analysis": r"(analyst|analytics|business intelligence)",
    "engineering_management": (
        r"(engineering manager|manager,? engineering|head of engineering|"
        r"director of engineering|vp,? engineering|tech(nical)? lead|team lead)"
    ),
}


ROLE_MAP: dict[str, RoleTarget] = {
    "backend": RoleTarget(ENGINEERING, ("software", "web"), "backend engineer", "engineers"),
    "frontend": RoleTarget(ENGINEERING, ("software", "web"), "frontend engineer", "engineers"),
    "fullstack": RoleTarget(ENGINEERING, ("software", "web"), "full stack engineer", "engineers"),
    "mobile": RoleTarget(ENGINEERING, ("software",), "mobile engineer", "engineers"),
    "data_engineering": RoleTarget(
        ENGINEERING, ("data_engineering",), "data engineer", "data engineers"
    ),
    "data_science_ml": RoleTarget(
        ENGINEERING, ("data_science",), "data scientist", "data scientists"
    ),
    "devops_sre_cloud": RoleTarget(ENGINEERING, ("devops",), "devops engineer", "engineers"),
    "qa_test": RoleTarget(ENGINEERING, ("qa_engineering",), "qa engineer", "QA engineers"),
    "security": RoleTarget(ENGINEERING, ("security",), "security engineer", "security engineers"),
    "embedded": RoleTarget(
        ENGINEERING, ("hardware", "electrical", "software"), "embedded engineer", "engineers"
    ),
    "product_management": RoleTarget(
        "product", ("product_management",), "product manager", "product managers"
    ),
    "data_analysis": RoleTarget("analyst", ("data_analyst",), "data analyst", "data analysts"),
    # Any engineering sub-role: managers come from every team.
    "engineering_management": RoleTarget(
        ENGINEERING, (), "engineering manager", "engineering managers"
    ),
}


ROLE_MAP = {
    key: replace(target, titles=_TITLES.get(key, _SOFTWARE)) for key, target in ROLE_MAP.items()
}


def for_category(category: str | None) -> RoleTarget | None:
    """None for "other" or an unknown category: the role steps are skipped."""
    return ROLE_MAP.get((category or "").strip().lower())
