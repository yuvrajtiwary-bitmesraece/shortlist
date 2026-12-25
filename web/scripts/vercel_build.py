# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Vercel build hook (pyproject.toml → [tool.vercel.scripts] build).

Runs after Vercel installs dependencies and before it deploys:
1. `check --deploy` catches production misconfiguration before it goes live.
2. `migrate` applies migrations through the session pooler: settings switch to
   DATABASE_URL_MIGRATIONS whenever the command is `migrate`.
3. `build_landing` writes the signed-out landing page as a static file, so the CDN can
   serve it without starting the function.
4. `collectstatic`, so static files are ready whether or not Vercel's own
   automatic run happens alongside a build hook.
"""

import os
import subprocess
import sys


def manage(*args: str) -> None:
    print(f"$ manage.py {' '.join(args)}", flush=True)
    subprocess.run([sys.executable, "manage.py", *args], check=True)  # noqa: S603


def main() -> None:
    if not os.environ.get("DATABASE_URL_MIGRATIONS"):
        sys.exit(
            "DATABASE_URL_MIGRATIONS is not set. Add it in Vercel → Settings → "
            "Environment Variables (Supabase session pooler, port 5432)."
        )
    manage("check", "--deploy", "--fail-level", "ERROR")
    manage("migrate", "--noinput")
    manage("build_landing")
    manage("collectstatic", "--noinput")


if __name__ == "__main__":
    main()
