from django.conf import settings
from django.contrib import messages
from django.shortcuts import redirect
from django.urls import reverse

from pharmacy.models import get_profile


class ForcePasswordChangeMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated and get_profile(user).must_change_password:
            exempt_paths = {
                reverse("password-change"),
                reverse("logout"),
            }
            static_url = settings.STATIC_URL
            if (
                request.path not in exempt_paths
                and request.path != "/admin"
                and not request.path.startswith("/admin/")
                and not (static_url and request.path.startswith(static_url))
            ):
                messages.warning(
                    request,
                    "Change your password before using the pharmacy application.",
                )
                return redirect("password-change")
        return self.get_response(request)
