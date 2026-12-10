# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Check that hybrid search finds the right evidence for a user (Block 2 "done when").

    uv run python manage.py search_evidence --email you@example.com "Django REST APIs"

Goes through the real path: web → AI service (/v1/evidence/search) → Postgres.
"""

from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from shortlist.accounts.models import User
from shortlist.runs import ai_client


class Command(BaseCommand):
    help = "Search a user's evidence the way the fit check will (top 3 per query)."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("queries", nargs="+", help="One or more requirement texts.")
        parser.add_argument("--email", required=True, help="Whose evidence to search.")
        parser.add_argument("-k", type=int, default=3, help="Results per query (1-10).")

    def handle(self, *args: Any, **options: Any) -> None:
        user = User.objects.filter(email=options["email"].strip().lower()).first()
        if user is None:
            raise CommandError(f"No user with email {options['email']}.")
        try:
            response = ai_client.search_evidence(user.pk, options["queries"], options["k"])
        except ai_client.AIServiceError as exc:
            raise CommandError(exc.message) from exc
        for query, hits in zip(options["queries"], response["results"], strict=True):
            self.stdout.write(self.style.MIGRATE_HEADING(f"\n{query}"))
            if not hits:
                self.stdout.write("  (no matches)")
            for n, hit in enumerate(hits, start=1):
                ranks = f"vector #{hit['vector_rank'] or '-'}, text #{hit['text_rank'] or '-'}"
                self.stdout.write(f"  {n}. {hit['text']}")
                self.stdout.write(f"     {hit['source_ref']} · score {hit['score']:.4f} ({ranks})")
