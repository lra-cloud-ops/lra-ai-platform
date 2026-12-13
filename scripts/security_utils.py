"""Security helpers for user-controlled content rendered in audit emails."""

from html import escape


def escape_html(value: object) -> str:
    """Escape untrusted values for safe insertion into HTML text/attribute contexts."""
    return escape(str(value), quote=True)
