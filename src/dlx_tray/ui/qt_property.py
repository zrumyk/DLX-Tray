"""Expose a typed Python property to QML."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import Property

if TYPE_CHECKING:

    def qt_property(kind: object, notify: object = None) -> type[property]:
        """Type checkers read the result as an ordinary property."""
        ...

else:

    def qt_property(kind, notify=None):
        if notify is None:
            return Property(kind, constant=True)
        return Property(kind, notify=notify)
