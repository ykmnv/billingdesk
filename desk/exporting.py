"""Spreadsheet-safe export helpers."""

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r", "\n", "|", "％", "＝", "＋", "－", "＠")


def safe_cell(value) -> str:
    """Neutralize text that a spreadsheet would evaluate as a formula.

    Untrusted text that begins with a formula trigger is prefixed with a
    single quote so Excel/Sheets show it literally (OWASP CSV injection).
    """
    text = "" if value is None else str(value)
    text = text.replace("\x00", "")
    if text.lstrip(" ").startswith(_FORMULA_PREFIXES):
        return "'" + text
    return text
