from django.http import HttpRequest, JsonResponse
from django.views.decorators.http import require_POST

from .ai_tokens import USER_TOKEN_TTL, issue_user_token


@require_POST
def ai_token(request: HttpRequest) -> JsonResponse:
    """Give the signed-in browser a 10-minute token for the AI service.

    POST only, so Django's CSRF check applies: another site can't mint a token
    with the user's session cookie.
    """
    if not request.user.is_authenticated:
        return JsonResponse({"error": "Sign in first."}, status=401)
    response = JsonResponse(
        {
            "token": issue_user_token(request.user.pk),
            "expires_in": int(USER_TOKEN_TTL.total_seconds()),
        }
    )
    response["Cache-Control"] = "no-store"
    return response
