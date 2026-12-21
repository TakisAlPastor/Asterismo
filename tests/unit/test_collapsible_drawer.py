"""Behavioral Qt unit tests for the reusable CollapsibleDrawer component."""
from __future__ import annotations

import time

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)
import shiboken6

from src.ui.components.collapsible_drawer import CollapsibleDrawer
from src.ui.theme import QWIDGETSIZE_MAX


def _pump_until(predicate, *, timeout_ms: int = 1500) -> bool:
    """Pump Qt events until `predicate()` returns True or `timeout_ms` elapses."""
    deadline = time.monotonic() + (timeout_ms / 1000.0)
    while time.monotonic() < deadline:
        QCoreApplication.processEvents()
        if predicate():
            return True
        time.sleep(0.005)
    QCoreApplication.processEvents()
    return bool(predicate())


def _build_host_with_drawer(
    *,
    expand_duration_ms: int = 35,
    collapse_duration_ms: int = 25,
    animations_enabled: bool = True,
    with_content: bool = True,
) -> tuple[QWidget, CollapsibleDrawer, QCheckBox | None]:
    """Create a top-level host widget containing a CollapsibleDrawer and optional controls."""
    host = QWidget()
    host.resize(640, 320)
    root_layout = QVBoxLayout(host)
    root_layout.setContentsMargins(0, 0, 0, 0)
    root_layout.setSpacing(0)

    drawer = CollapsibleDrawer(
        host,
        expand_duration_ms=expand_duration_ms,
        collapse_duration_ms=collapse_duration_ms,
        animations_enabled=animations_enabled,
    )

    checkbox: QCheckBox | None = None
    if with_content:
        content_layout = QHBoxLayout()
        content_layout.setContentsMargins(16, 10, 16, 10)
        label = QLabel("Option", drawer.content_widget)
        checkbox = QCheckBox("Enable feature", drawer.content_widget)
        content_layout.addWidget(label)
        content_layout.addWidget(checkbox)
        drawer.set_content_layout(content_layout)

    root_layout.addWidget(drawer)
    root_layout.addStretch(1)
    host.show()
    QCoreApplication.processEvents()
    return host, drawer, checkbox


def test_collapsible_drawer_initializes_collapsed_hidden_and_zero_height(
    qapp: QApplication,
) -> None:
    """Drawer starts collapsed, hidden, capped at 0px, with child controls excluded from visibility."""
    host, drawer, checkbox = _build_host_with_drawer()
    assert checkbox is not None

    assert drawer.is_expanded is False
    assert drawer.isHidden() is True
    assert drawer.isVisible() is False
    assert drawer.maximumHeight() == 0
    assert checkbox.isVisible() is False

    host.close()


def test_collapsible_drawer_instant_expand_and_collapse_via_animations_disabled(
    qapp: QApplication,
) -> None:
    """Disabling animations settles expand and collapse synchronously with proper height caps."""
    host, drawer, checkbox = _build_host_with_drawer(animations_enabled=False)
    assert checkbox is not None

    events: list[bool] = []
    drawer.expanded_changed.connect(events.append)

    drawer.set_expanded(True)
    assert drawer.is_expanded is True
    assert events == [True]
    assert drawer.isHidden() is False
    assert drawer.isVisible() is True
    assert drawer.maximumHeight() == QWIDGETSIZE_MAX
    assert checkbox.isVisible() is True

    drawer.set_expanded(False)
    assert drawer.is_expanded is False
    assert events == [True, False]
    assert drawer.isHidden() is True
    assert drawer.isVisible() is False
    assert drawer.maximumHeight() == 0
    assert checkbox.isVisible() is False

    host.close()


def test_collapsible_drawer_instant_toggle_via_animate_false(
    qapp: QApplication,
) -> None:
    """Passing animate=False settles synchronously even when animations_enabled is True."""
    host, drawer, _ = _build_host_with_drawer(animations_enabled=True)
    events: list[bool] = []
    drawer.expanded_changed.connect(events.append)

    drawer.toggle(animate=False)
    assert drawer.is_expanded is True
    assert events == [True]
    assert drawer.isVisible() is True
    assert drawer.maximumHeight() == QWIDGETSIZE_MAX

    drawer.toggle(animate=False)
    assert drawer.is_expanded is False
    assert events == [True, False]
    assert drawer.isHidden() is True
    assert drawer.maximumHeight() == 0

    host.close()


def test_collapsible_drawer_animated_expand_and_collapse_complete_cleanly(
    qapp: QApplication,
) -> None:
    """Animated expand releases maximumHeight to QWIDGETSIZE_MAX; collapse hides at 0."""
    host, drawer, checkbox = _build_host_with_drawer(
        expand_duration_ms=35,
        collapse_duration_ms=25,
        animations_enabled=True,
    )
    assert checkbox is not None

    events: list[bool] = []
    drawer.expanded_changed.connect(events.append)

    drawer.set_expanded(True)
    assert drawer.is_expanded is True
    assert events == [True]
    assert drawer.isHidden() is False

    assert _pump_until(lambda: drawer.maximumHeight() == QWIDGETSIZE_MAX)
    assert drawer.isVisible() is True
    assert checkbox.isVisible() is True

    drawer.set_expanded(False)
    assert drawer.is_expanded is False
    assert events == [True, False]

    assert _pump_until(lambda: drawer.isHidden() and drawer.maximumHeight() == 0)
    assert drawer.isVisible() is False
    assert checkbox.isVisible() is False

    host.close()


def test_collapsible_drawer_interrupt_expand_to_collapse_mid_flight(
    qapp: QApplication,
) -> None:
    """Reversing from expand to collapse mid-flight settles hidden at 0 without locking height."""
    host, drawer, _ = _build_host_with_drawer(
        expand_duration_ms=140,
        collapse_duration_ms=30,
        animations_enabled=True,
    )
    events: list[bool] = []
    drawer.expanded_changed.connect(events.append)

    drawer.set_expanded(True)
    assert _pump_until(lambda: 0 < drawer.maximumHeight() < QWIDGETSIZE_MAX, timeout_ms=500)

    drawer.set_expanded(False)
    assert drawer.is_expanded is False
    assert events == [True, False]

    assert _pump_until(lambda: drawer.isHidden() and drawer.maximumHeight() == 0)
    assert drawer.isVisible() is False

    host.close()


def test_collapsible_drawer_interrupt_collapse_to_expand_mid_flight(
    qapp: QApplication,
) -> None:
    """Reversing from collapse to expand mid-flight settles visible and unconstrained."""
    host, drawer, _ = _build_host_with_drawer(
        expand_duration_ms=30,
        collapse_duration_ms=140,
        animations_enabled=True,
    )
    drawer.set_expanded(True, animate=False)
    QCoreApplication.processEvents()

    events: list[bool] = []
    drawer.expanded_changed.connect(events.append)

    drawer.set_expanded(False)
    assert _pump_until(lambda: 0 < drawer.maximumHeight() < QWIDGETSIZE_MAX, timeout_ms=500)

    drawer.set_expanded(True)
    assert drawer.is_expanded is True
    assert events == [False, True]

    assert _pump_until(lambda: drawer.maximumHeight() == QWIDGETSIZE_MAX)
    assert drawer.isVisible() is True

    host.close()


def test_collapsible_drawer_set_expanded_is_idempotent(
    qapp: QApplication,
) -> None:
    """Repeated set_expanded calls with the current state emit no duplicate signals."""
    host, drawer, _ = _build_host_with_drawer(animations_enabled=False)
    events: list[bool] = []
    drawer.expanded_changed.connect(events.append)

    drawer.set_expanded(False)
    drawer.set_expanded(False, animate=False)
    assert events == []

    drawer.set_expanded(True)
    drawer.set_expanded(True)
    drawer.set_expanded(True, animate=False)
    assert events == [True]

    drawer.set_expanded(False)
    drawer.set_expanded(False)
    assert events == [True, False]

    host.close()


def test_collapsible_drawer_empty_content_settles_safely(
    qapp: QApplication,
) -> None:
    """Empty/zero-height content expands and collapses cleanly without invalid heights."""
    host, drawer, _ = _build_host_with_drawer(
        expand_duration_ms=25,
        collapse_duration_ms=20,
        animations_enabled=True,
        with_content=False,
    )

    drawer.set_expanded(True)
    assert drawer.is_expanded is True
    assert _pump_until(lambda: drawer.maximumHeight() == QWIDGETSIZE_MAX)
    assert drawer.isHidden() is False

    drawer.set_expanded(False)
    assert drawer.is_expanded is False
    assert _pump_until(lambda: drawer.isHidden() and drawer.maximumHeight() == 0)

    host.close()


def test_collapsible_drawer_teardown_mid_animation_is_safe(
    qapp: QApplication,
) -> None:
    """Destroying the host window mid-animation disposes cleanly without dangling callbacks."""
    host, drawer, _ = _build_host_with_drawer(
        expand_duration_ms=120,
        collapse_duration_ms=120,
        animations_enabled=True,
    )

    drawer.set_expanded(True)
    QCoreApplication.processEvents()

    host.close()
    host.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    QCoreApplication.processEvents()
    time.sleep(0.05)
    QCoreApplication.processEvents()

    assert not shiboken6.isValid(host)
    assert not shiboken6.isValid(drawer)
