"""Unit tests for the LogConsole widget."""
from __future__ import annotations

from PySide6.QtWidgets import QApplication

from src.ui.components.log_console import LogConsole


def test_log_console_append_copy_clear_and_collapse(qapp: QApplication) -> None:
    """Verify LogConsole appends timestamped entries, copies to clipboard, clears, and toggles collapse."""
    console = LogConsole()
    console.show()

    assert console.get_text() == ""
    assert console._text_edit.isVisible() is True
    assert console._toggle_btn.text() == "Collapse"

    console.append_log("Worker initialized")
    console.append_log("Batch compiled")

    text = console.get_text()
    assert "Worker initialized" in text
    assert "Batch compiled" in text

    # Copy All transfers contents to system clipboard
    console._copy_btn.click()
    clipboard = QApplication.clipboard()
    assert clipboard is not None
    assert "Batch compiled" in clipboard.text()

    # Collapse/Expand toggles text edit visibility and button label
    console._toggle_btn.click()
    assert console._text_edit.isVisible() is False
    assert console._toggle_btn.text() == "Expand"

    console._toggle_btn.click()
    assert console._text_edit.isVisible() is True
    assert console._toggle_btn.text() == "Collapse"

    # Clear removes all messages
    console._clear_btn.click()
    assert console.get_text() == ""

    console.close()
