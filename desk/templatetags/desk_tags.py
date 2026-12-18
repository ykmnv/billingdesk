from decimal import Decimal, InvalidOperation

from django import template
from django.utils.http import urlencode

from recon.values import human_date, money

register = template.Library()


def _dec(value):
    if value is None or value == "":
        return None
    if isinstance(value, Decimal):
        return value
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


@register.filter
def usd(value):
    return money(_dec(value))


@register.filter
def longdate(value):
    if not value:
        return "—"
    if isinstance(value, str):
        import datetime as dt
        try:
            value = dt.date.fromisoformat(value)
        except ValueError:
            return value
    return human_date(value)


@register.simple_tag(takes_context=True)
def qs(context, **changes):
    """Rebuild the current query string with changes (empty value removes)."""
    params = context["request"].GET.copy()
    params.pop("partial", None)
    for k, v in changes.items():
        if v in (None, ""):
            params.pop(k, None)
        else:
            params[k] = v
    encoded = params.urlencode()
    return f"?{encoded}" if encoded else "?"


@register.inclusion_tag("partials/field.html")
def field(bound, help=None):
    return {"f": bound, "help": help or bound.help_text}


@register.filter
def get(mapping, key):
    try:
        return mapping.get(key)
    except AttributeError:
        return None
