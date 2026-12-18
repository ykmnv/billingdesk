from . import permissions as perms


def workspace(request):
    user = getattr(request, "user", None)
    if not user or not user.is_authenticated:
        return {}
    member = getattr(user, "membership", None)
    if member is None or not member.is_active:
        return {"member": None}
    return {"member": member, "switcher_clients": list(perms.clients_for(member).only("id", "name"))}
