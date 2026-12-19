from pharmacy.roles import CAPABILITIES, has_capability, user_role


def permissions(request):
    user = request.user
    return {
        "can": {
            capability: has_capability(user, capability)
            for capability in CAPABILITIES
        },
        "user_role": user_role(user),
    }
