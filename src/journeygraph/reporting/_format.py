"""Formatting shared by the static HTML reports: escaped cells, tables, and percents."""

from __future__ import annotations

from collections.abc import Sequence
from html import escape


def format_value(value: object) -> str:
    """Render a table value as text: a dash for a missing value, six significant digits."""

    if value is None:
        return "—"
    if isinstance(value, float):
        return f"{value:,.6g}"
    return str(value)


def format_cell(value: object) -> str:
    """Render a table value as escaped HTML text."""

    return escape(format_value(value), quote=True)


def render_table(headers: Sequence[str], rows: Sequence[Sequence[object]], empty: str) -> str:
    """Render an escaped HTML table, or the ``empty`` note when there are no rows."""

    if not rows:
        return f'<p class="empty">{escape(empty)}</p>'
    head = "".join(f'<th scope="col">{escape(header)}</th>' for header in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{format_cell(cell)}</td>" for cell in row) + "</tr>" for row in rows
    )
    return (
        f'<div class="table-wrap"><table><thead><tr>{head}</tr></thead>'
        f"<tbody>{body}</tbody></table></div>"
    )


def format_percent(value: object) -> str:
    """Format a rate as a whole percent that never rounds a partial rate to 0% or 100%."""

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "—"
    if 0 < value < 0.01:
        return "<1%"
    if 0.99 < value < 1:
        return ">99%"
    return f"{value:.0%}"
