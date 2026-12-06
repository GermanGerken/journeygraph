"""Errors shared by the format importers."""

from __future__ import annotations

from journeygraph.exceptions import FormatError


def format_error(code: str, location: str, message: str, hint: str) -> FormatError:
    """Return a format error with a stable code, a location, and a fix hint."""

    return FormatError(f"[{code}] {location}: {message}. Fix: {hint}")
