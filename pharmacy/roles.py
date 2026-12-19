from functools import wraps

from django.contrib.auth.decorators import login_required
from django.shortcuts import render

OWNER = "Owner"
PHARMACIST = "Pharmacist"
CASHIER = "Cashier"
STOCK_CLERK = "Stock clerk"
ROLES = (OWNER, PHARMACIST, CASHIER, STOCK_CLERK)
CAPABILITIES = {
    "billing": {OWNER, PHARMACIST, CASHIER},
    "sell_scheduled": {OWNER, PHARMACIST},
    "invoices": {OWNER, PHARMACIST, CASHIER},
    "invoice_cancel": {OWNER},
    "purchases": {OWNER, PHARMACIST, STOCK_CLERK},
    "masters": {OWNER, PHARMACIST, STOCK_CLERK},
    "customers": {OWNER, PHARMACIST, CASHIER},
    "reports": {OWNER, PHARMACIST},
    "settings": {OWNER},
    "backup": {OWNER},
    "users": {OWNER},
    "audit": {OWNER},
}


def user_role(user):
    if not getattr(user, "is_authenticated", False):
        return None
    if user.is_superuser:
        return OWNER
    role_names = set(user.groups.filter(name__in=ROLES).values_list("name", flat=True))
    return next((role for role in ROLES if role in role_names), None)


def has_capability(user, capability):
    return user_role(user) in CAPABILITIES.get(capability, set())


def capability_required(*capabilities):
    def decorator(view):
        @login_required
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            if not any(has_capability(request.user, capability) for capability in capabilities):
                return render(request, "pharmacy/forbidden.html", status=403)
            return view(request, *args, **kwargs)

        return wrapped

    return decorator
