# SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Build the site's CSS with Tailwind's standalone CLI (no Node.js needed).

    uv run python scripts/tailwind.py build   # writes static/css/app.css (minified)
    uv run python scripts/tailwind.py watch   # rebuilds on template changes
    uv run python scripts/tailwind.py check   # CI: fails if app.css is out of date

The pinned CLI is downloaded once into tailwind/ (gitignored) and checked against
the release's sha256sums.txt. The compiled app.css is committed, so Vercel needs no
build step for CSS; CI rebuilds it to prove the committed file is current.
"""

import hashlib
import platform
import stat
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

VERSION = "v4.3.5"
WEB = Path(__file__).resolve().parent.parent
INPUT = WEB / "tailwind" / "input.css"
OUTPUT = WEB / "static" / "css" / "app.css"
RELEASES = f"https://github.com/tailwindlabs/tailwindcss/releases/download/{VERSION}"

ASSETS = {
    ("Windows", "AMD64"): "tailwindcss-windows-x64.exe",
    ("Linux", "x86_64"): "tailwindcss-linux-x64",
    ("Linux", "aarch64"): "tailwindcss-linux-arm64",
    ("Darwin", "arm64"): "tailwindcss-macos-arm64",
    ("Darwin", "x86_64"): "tailwindcss-macos-x64",
}


def _download(url: str) -> bytes:
    if not url.startswith("https://"):
        raise ValueError(url)
    with urllib.request.urlopen(url, timeout=60) as response:  # noqa: S310 (https only, checked above)
        data: bytes = response.read()
        return data


def cli_path() -> Path:
    asset = ASSETS.get((platform.system(), platform.machine()))
    if asset is None:
        sys.exit(f"No Tailwind CLI build for {platform.system()} {platform.machine()}.")
    path = WEB / "tailwind" / f"{asset.replace('tailwindcss', f'tailwindcss-{VERSION}')}"
    if path.exists():
        return path

    print(f"Downloading Tailwind CLI {VERSION} ({asset})…")
    sums = _download(f"{RELEASES}/sha256sums.txt").decode()
    expected = next(
        (line.split()[0] for line in sums.splitlines() if line.strip().endswith(asset)), None
    )
    binary = _download(f"{RELEASES}/{asset}")
    actual = hashlib.sha256(binary).hexdigest()
    if expected != actual:
        sys.exit(f"Checksum mismatch for {asset}: expected {expected}, got {actual}.")
    path.write_bytes(binary)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


def build(output: Path, watch: bool = False) -> None:
    command = [str(cli_path()), "-i", str(INPUT), "-o", str(output), "--minify"]
    if watch:
        command.append("--watch")
    subprocess.run(command, check=True, cwd=WEB)  # noqa: S603 (fixed, checksummed binary)


def main() -> None:
    mode = sys.argv[1] if len(sys.argv) > 1 else "build"
    if mode == "build":
        build(OUTPUT)
    elif mode == "watch":
        build(OUTPUT, watch=True)
    elif mode == "check":
        with tempfile.TemporaryDirectory() as tmp:
            fresh = Path(tmp) / "app.css"
            build(fresh)
            if fresh.read_bytes() != OUTPUT.read_bytes():
                sys.exit(
                    "static/css/app.css is out of date. "
                    "Run `uv run python scripts/tailwind.py build` and commit it."
                )
        print("static/css/app.css is up to date.")
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
