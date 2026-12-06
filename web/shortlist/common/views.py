from django.http import HttpRequest, HttpResponse
from django.shortcuts import render


def home(request: HttpRequest) -> HttpResponse:
    """Landing page: the pitch and how it works for visitors; a welcome for signed-in users."""
    return render(request, "home.html")
