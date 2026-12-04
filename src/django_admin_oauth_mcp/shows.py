"""Which of a model's fields an admin's read-only display shows.

A display drawn by a method -- a table of what was sent, "when, by whom" --
shows fields its admin's fieldsets do not name, so whatever reads a row as
the admin shows it (``django_admin_oauth_mcp.rules``) would not know they are on the
page. ``@shows`` says so, beside the method that shows them::

    from django_admin_oauth_mcp import shows


    @shows("data", "before")
    @admin.display(description="what changed")
    def the_change(self, submission): ...
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeVar

F = TypeVar("F", bound=Callable[..., Any])

ATTRIBUTE = "shows_fields"


def shows(*fields: str) -> Callable[[F], F]:
    """Marks a display method as showing [fields] of its row."""

    def mark(method: F) -> F:
        setattr(method, ATTRIBUTE, tuple(fields))
        return method

    return mark


def shown_by(display: Any) -> tuple[str, ...]:
    """The fields [display] shows, as ``@shows`` marked it; none if unmarked."""
    return tuple(getattr(display, ATTRIBUTE, ()))
