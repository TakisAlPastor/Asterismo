"""Reusable height-animated progressive-disclosure drawer component."""
from __future__ import annotations

from PySide6.QtCore import (
    QAbstractAnimation,
    QEasingCurve,
    QPropertyAnimation,
    Qt,
    Signal,
    Slot,
)
from PySide6.QtWidgets import QFrame, QLayout, QSizePolicy, QVBoxLayout, QWidget
import shiboken6

from src.ui.theme import (
    DRAWER_COLLAPSE_DURATION_MS,
    DRAWER_EXPAND_DURATION_MS,
    QWIDGETSIZE_MAX,
)


class CollapsibleDrawer(QFrame):
    """Interruptible height-animated drawer with hidden collapsed resting state.

    Composes an internal content container so outer ``maximumHeight`` animation
    clips cleanly from the bottom edge without compressing child controls, and
    releases ``maximumHeight`` to ``QWIDGETSIZE_MAX`` once expanded so window
    resizing and High-DPI scaling never clip content.
    """

    expanded_changed = Signal(bool)

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        expand_duration_ms: int = DRAWER_EXPAND_DURATION_MS,
        collapse_duration_ms: int = DRAWER_COLLAPSE_DURATION_MS,
        animations_enabled: bool = True,
    ) -> None:
        super().__init__(parent)
        self._is_expanded: bool = False
        self._animations_enabled: bool = bool(animations_enabled)
        self._expand_duration_ms: int = max(0, int(expand_duration_ms))
        self._collapse_duration_ms: int = max(0, int(collapse_duration_ms))

        self.setProperty("class", "drawer")
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)

        outer_layout = QVBoxLayout(self)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        outer_layout.setSpacing(0)
        outer_layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        self._content = QWidget(self)
        self._content.setAutoFillBackground(False)
        outer_layout.addWidget(self._content)

        # Parenting the animation to self ensures clean Qt disposal on teardown.
        self._animation = QPropertyAnimation(self, b"maximumHeight", self)
        self._animation.finished.connect(self._on_animation_finished)

        # Start hidden and capped at 0px to avoid a doubled 1px border and Tab stops.
        self.setMaximumHeight(0)
        self.setVisible(False)

    @property
    def content_widget(self) -> QWidget:
        """Internal container widget that hosts the drawer's child controls."""
        return self._content

    def set_content_layout(self, layout: QLayout) -> None:
        """Install ``layout`` onto the internal content container."""
        self._content.setLayout(layout)

    @property
    def is_expanded(self) -> bool:
        """Synchronous logical expanded state of the drawer."""
        return self._is_expanded

    @property
    def animations_enabled(self) -> bool:
        """Whether transitions animate or settle synchronously."""
        return self._animations_enabled

    @animations_enabled.setter
    def animations_enabled(self, enabled: bool) -> None:
        self._animations_enabled = bool(enabled)

    @Slot(bool)
    def set_expanded(self, expanded: bool, *, animate: bool = True) -> None:
        """Transition the drawer to ``expanded``, optionally animating height."""
        target_state = bool(expanded)
        if target_state == self._is_expanded:
            return

        self._is_expanded = target_state
        self.expanded_changed.emit(target_state)

        was_running = self._animation.state() == QAbstractAnimation.State.Running
        if was_running:
            self._animation.stop()

        duration_ms = (
            self._expand_duration_ms if target_state else self._collapse_duration_ms
        )
        if not animate or not self._animations_enabled or duration_ms <= 0:
            self._apply_settled_state(target_state)
            return

        if target_state:
            start_h = (
                max(0, self.maximumHeight())
                if was_running and self.maximumHeight() < QWIDGETSIZE_MAX
                else (0 if self.isHidden() else max(0, self.height()))
            )
            self.setMaximumHeight(start_h)
            self.setVisible(True)
            target_h = self._compute_target_height()
            if target_h <= start_h:
                self._apply_settled_state(True)
                return

            self._animation.setDuration(duration_ms)
            self._animation.setEasingCurve(QEasingCurve.Type.OutCubic)
            self._animation.setStartValue(start_h)
            self._animation.setEndValue(target_h)
            self._animation.start()
        else:
            if was_running and self.maximumHeight() < QWIDGETSIZE_MAX:
                start_h = max(0, self.maximumHeight())
            elif self.isHidden():
                start_h = 0
            else:
                start_h = (
                    self.height()
                    if self.height() > 0
                    else self._compute_target_height()
                )
            if start_h <= 0:
                self._apply_settled_state(False)
                return

            self.setMaximumHeight(start_h)
            self._animation.setDuration(duration_ms)
            self._animation.setEasingCurve(QEasingCurve.Type.InOutCubic)
            self._animation.setStartValue(start_h)
            self._animation.setEndValue(0)
            self._animation.start()

    @Slot()
    def toggle(self, *, animate: bool = True) -> None:
        """Flip the drawer between expanded and collapsed states."""
        self.set_expanded(not self._is_expanded, animate=animate)

    def _compute_target_height(self) -> int:
        """Measure the natural height of the internal content container."""
        content_layout = self._content.layout()
        if content_layout is not None:
            content_layout.activate()

        width = self.width()
        if width <= 0 and self.parentWidget() is not None:
            width = self.parentWidget().width()

        if self._content.hasHeightForWidth() and width > 0:
            content_h = self._content.heightForWidth(width)
        else:
            content_h = self._content.sizeHint().height()

        if content_h <= 0:
            return 0

        margins = self.contentsMargins()
        return max(0, content_h + margins.top() + margins.bottom())

    def _apply_settled_state(self, expanded: bool) -> None:
        """Apply final resting visibility and height constraints."""
        if expanded:
            self.setMaximumHeight(QWIDGETSIZE_MAX)
            self.setVisible(True)
        else:
            self.setMaximumHeight(0)
            self.setVisible(False)

    @Slot()
    def _on_animation_finished(self) -> None:
        """Release height cap on expand or hide at 0px on collapse."""
        if not shiboken6.isValid(self):
            return
        self._apply_settled_state(self._is_expanded)
