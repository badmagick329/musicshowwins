from django.db import connection
from django.http import HttpResponse, JsonResponse
from django.views.decorators.http import require_safe


@require_safe
def robots(_request):
    # Usage preferences apply independently of the API's blanket crawl exclusion.
    return HttpResponse(
        "User-agent: Applebot-Extended\nDisallow: /\n\n"
        "User-agent: __usage_ai-training\nDisallow: /\n\n"
        "User-agent: *\nDisallow: /\n",
        content_type="text/plain",
    )


def health(_request):
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    except Exception:
        return JsonResponse({"ok": False}, status=503)
    return JsonResponse({"ok": True})
