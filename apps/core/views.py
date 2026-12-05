from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from . import status


@require_GET
@never_cache
def health(request):
    """Технический health check: только состояние, без версий и секретов."""
    db = status.database_status()
    code = 200 if db["ok"] else 503
    return JsonResponse({"status": "ok" if db["ok"] else "error", "database": db["ok"]}, status=code)
