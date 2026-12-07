from typing import Any

from django.http import HttpRequest

from . import demo


def demo_flags(request: HttpRequest) -> dict[str, Any]:
    """`in_demo` for the read-only banner, `demo_enabled` for "Try the demo"."""
    return {"in_demo": demo.is_demo(getattr(request, "user", None)), "demo_enabled": demo.enabled()}
