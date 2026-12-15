"""Thread-safe real-time collapsible log console widget."""

from __future__ import annotations

from datetime import datetime
from PySide6.QtCore import Qt, Signal, Slot
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from src.ui import strings as ui_strings
from src.ui.theme import (
    LAYOUT_MARGIN_SMALL,
    LAYOUT_SPACING_SMALL,
    LOG_CONSOLE_MAX_BLOCKS,
)


class LogConsole(QFrame):
    """Reusable collapsible console widget for streaming application logs."""

    line_count_changed = Signal(int)
    hide_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("logConsoleFrame")
        self._is_collapsed: bool = False
        self._line_count: int = 0
        self._init_ui()

    def _init_ui(self) -> None:
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(
            LAYOUT_MARGIN_SMALL + 4,
            LAYOUT_MARGIN_SMALL,
            LAYOUT_MARGIN_SMALL + 4,
            LAYOUT_MARGIN_SMALL,
        )
        main_layout.setSpacing(LAYOUT_SPACING_SMALL)

        # Header bar
        header_layout = QHBoxLayout()
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(LAYOUT_SPACING_SMALL)

        self._title_label = QLabel(ui_strings.LOG_TITLE, self)
        self._title_label.setObjectName("log_title")
        header_layout.addWidget(self._title_label)
        header_layout.addStretch()

        self._clear_btn = QPushButton(ui_strings.LOG_BTN_CLEAR, self)
        self._clear_btn.setProperty("class", "ghost")
        self._clear_btn.clicked.connect(self.clear_logs)
        header_layout.addWidget(self._clear_btn)

        self._copy_btn = QPushButton(ui_strings.LOG_BTN_COPY, self)
        self._copy_btn.setProperty("class", "ghost")
        self._copy_btn.clicked.connect(self.copy_logs)
        header_layout.addWidget(self._copy_btn)

        self._toggle_btn = QPushButton(ui_strings.LOG_BTN_COLLAPSE, self)
        self._toggle_btn.setProperty("class", "ghost")
        self._toggle_btn.clicked.connect(self._on_hide_clicked)
        header_layout.addWidget(self._toggle_btn)

        main_layout.addLayout(header_layout)

        # Log Text Box
        self._text_edit = QPlainTextEdit(self)
        self._text_edit.setObjectName("log_console")
        self._text_edit.setReadOnly(True)
        self._text_edit.setMaximumBlockCount(LOG_CONSOLE_MAX_BLOCKS)
        main_layout.addWidget(self._text_edit)

    @Slot(str)
    def append_log(self, message: str) -> None:
        """Thread-safe slot to append a log line with timestamp and auto-scroll."""
        timestamp = datetime.now().strftime("%H:%M:%S")
        formatted = f"[{timestamp}] {message}"
        self._text_edit.appendPlainText(formatted)
        self._line_count = min(self._line_count + 1, LOG_CONSOLE_MAX_BLOCKS)
        self.line_count_changed.emit(self._line_count)

        scrollbar = self._text_edit.verticalScrollBar()
        scrollbar.setValue(scrollbar.maximum())

    @Slot()
    def clear_logs(self) -> None:
        """Clear all messages from the log console."""
        self._text_edit.clear()
        self._line_count = 0
        self.line_count_changed.emit(0)

    @Slot()
    def copy_logs(self) -> None:
        """Copy entire log history to clipboard."""
        clipboard = QApplication.clipboard()
        if clipboard:
            clipboard.setText(self._text_edit.toPlainText())

    @Slot()
    def _on_hide_clicked(self) -> None:
        """Emit hide_requested so MainWindow collapses the drawer cleanly."""
        self.hide_requested.emit()

    @Slot()
    def toggle_collapse(self) -> None:
        """Toggle visibility of the text edit area."""
        self._is_collapsed = not self._is_collapsed
        self._text_edit.setVisible(not self._is_collapsed)
        self._toggle_btn.setText(
            ui_strings.LOG_BTN_EXPAND if self._is_collapsed else ui_strings.LOG_BTN_COLLAPSE
        )

    @property
    def line_count(self) -> int:
        """Return number of buffered log lines."""
        return self._line_count

    def get_text(self) -> str:
        """Helper to inspect console contents (primarily for testing)."""
        return self._text_edit.toPlainText()
