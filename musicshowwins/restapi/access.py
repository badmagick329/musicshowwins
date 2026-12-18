from django.conf import settings
from django.http import HttpResponseNotFound, JsonResponse
from django.utils.crypto import constant_time_compare
from django.utils.deprecation import MiddlewareMixin


class CatalogueAccess(MiddlewareMixin):
    """Check resolved routes before DRF negotiation, including Swagger and schema."""

    def process_view(self, request, view, args, kwargs):
        route = request.resolver_match
        if route.namespace not in {"main", "restapi"}:
            return None

        # Local operators connect directly. Forwarded client IPs cannot grant access.
        local = (
            settings.DEBUG
            and request.META.get("REMOTE_ADDR") in {"127.0.0.1", "::1"}
            and "X-Forwarded-For" not in request.headers
            and "Forwarded" not in request.headers
        )
        if route.namespace == "main":
            # The temporary Django HTML archive exposes the same data as the API.
            return None if local else HttpResponseNotFound()
        if route.url_name == "corrections":
            return None
        if request.method != "GET":
            return JsonResponse(
                {"detail": "Method not allowed."}, status=405, headers={"Allow": "GET"}
            )
        key = settings.INTERNAL_API_SECRET
        supplied = request.headers.get("X-KpopWins-Internal-Key", "")
        if key and constant_time_compare(key, supplied):
            return None
        if local and "X-KpopWins-Internal-Key" not in request.headers:
            return None
        return JsonResponse({"detail": "Forbidden."}, status=403)

    def process_response(self, request, response):
        # A shared cache must never replay a private response or a denial.
        if request.resolver_match and request.resolver_match.namespace == "restapi":
            response["Cache-Control"] = "private, no-store"
        return response
