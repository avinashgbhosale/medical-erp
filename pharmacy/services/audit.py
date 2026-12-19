from datetime import date, datetime
from decimal import Decimal

from pharmacy.models import AuditLog


def _json_safe(value):
    if isinstance(value, (Decimal, date, datetime)):
        return str(value)
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def record(request, action, summary, obj=None, details=None, user=None, username=None):
    request_user = getattr(request, "user", None) if request is not None else None
    if user is None and request_user is not None and request_user.is_authenticated:
        user = request_user
    if username is None:
        username = getattr(user, "username", "") if user else ""
    remote_addr = request.META.get("REMOTE_ADDR") if request is not None else None
    return AuditLog.objects.create(
        user=user,
        username=(username or "")[:150],
        action=action,
        object_type=obj._meta.object_name if obj is not None else "",
        object_id=str(obj.pk) if obj is not None and obj.pk is not None else "",
        summary=summary[:255],
        details=_json_safe(details or {}),
        ip_address=remote_addr,
    )
