"""Crisp 1.5px-stroke SVG vector icons rendered natively for PySide6."""

from __future__ import annotations

from functools import lru_cache
from PySide6.QtCore import QByteArray, Qt
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

_SVG_PATHS: dict[str, str] = {
    "brand": (
        '<circle cx="12" cy="12" r="3" />'
        '<path d="M12 2v4M12 18v4M4.93 4.93l2.83 2.83M16.24 16.24l2.83 2.83'
        'M2 12h4M18 12h4M4.93 19.07l2.83-2.83M16.24 7.76l2.83-2.83" />'
    ),
    "scanner": (
        '<path d="M2 12h3l2-6 4 12 3-8 2 2h6" />'
    ),
    "harvester": (
        '<path d="M12 3v12m0 0l-4-4m4 4l4-4" />'
        '<path d="M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2" />'
    ),
    "catalog": (
        '<ellipse cx="12" cy="5" rx="8" ry="3" />'
        '<path d="M4 5v14c0 1.66 3.58 3 8 3s8-1.34 8-3V5" />'
        '<path d="M4 12c0 1.66 3.58 3 8 3s8-1.34 8-3" />'
    ),
    "settings": (
        '<path d="M4 7h10M18 7h2M4 17h4M12 17h8" />'
        '<circle cx="16" cy="7" r="2" />'
        '<circle cx="10" cy="17" r="2" />'
    ),
    "doctor": (
        '<path d="M12 3l7 3v5c0 4.5-3 8.5-7 10-4-1.5-7-5.5-7-10V6l7-3z" />'
        '<path d="M9 12l2 2 4-4" />'
    ),
    "play": '<polygon points="6,4 20,12 6,20" />',
    "stop": '<rect x="5" y="5" width="14" height="14" rx="2" />',
    "refresh": (
        '<path d="M21 12a9 9 0 1 1-2.64-6.36" />'
        '<polyline points="21 3 21 9 15 9" />'
    ),
    "export": (
        '<path d="M12 15V3m0 0l-4 4m4-4l4 4" />'
        '<path d="M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2" />'
    ),
    "folder": (
        '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7z" />'
    ),
    "folder_root": (
        '<rect x="2" y="14" width="20" height="6" rx="2" />'
        '<path d="M5.45 5.11L2 14h20l-3.45-8.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z" />'
        '<line x1="6" y1="17" x2="6.01" y2="17" />'
        '<line x1="10" y1="17" x2="10.01" y2="17" />'
    ),
    "folder_standalone": (
        '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />'
        '<polyline points="14 2 14 8 20 8" />'
        '<line x1="8" y1="13" x2="16" y2="13" />'
        '<line x1="8" y1="17" x2="13" y2="17" />'
    ),
    "database": (
        '<ellipse cx="12" cy="5" rx="8" ry="3" />'
        '<path d="M4 5v14c0 1.66 3.58 3 8 3s8-1.34 8-3V5" />'
        '<path d="M4 12c0 1.66 3.58 3 8 3s8-1.34 8-3" />'
    ),
    "sliders": (
        '<line x1="4" y1="6" x2="20" y2="6" />'
        '<line x1="4" y1="12" x2="20" y2="12" />'
        '<line x1="4" y1="18" x2="20" y2="18" />'
        '<circle cx="9" cy="6" r="2" />'
        '<circle cx="15" cy="12" r="2" />'
        '<circle cx="11" cy="18" r="2" />'
    ),
    "terminal": (
        '<polyline points="4 17 10 11 4 5" />'
        '<line x1="12" y1="19" x2="20" y2="19" />'
    ),
    "trash": (
        '<polyline points="3 6 5 6 21 6" />'
        '<path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6" />'
        '<path d="M10 11v6M14 11v6" />'
    ),
    "copy": (
        '<rect x="9" y="9" width="11" height="11" rx="2" />'
        '<path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" />'
    ),
    "plus": '<line x1="12" y1="5" x2="12" y2="19" /><line x1="5" y1="12" x2="19" y2="12" />',
    "alert": (
        '<path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z" />'
        '<line x1="12" y1="9" x2="12" y2="13" />'
        '<line x1="12" y1="17" x2="12.01" y2="17" />'
    ),
    "chevron_up": '<polyline points="18 15 12 9 6 15" />',
    "chevron_down": '<polyline points="6 9 12 15 18 9" />',
    "chevron_right": '<polyline points="9 18 15 12 9 6" />',
    "file_plus": (
        '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z" />'
        '<polyline points="14 2 14 8 20 8" />'
        '<line x1="12" y1="18" x2="12" y2="12" />'
        '<line x1="9" y1="15" x2="15" y2="15" />'
    ),
    "folder_plus": (
        '<path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7z" />'
        '<line x1="12" y1="11" x2="12" y2="17" />'
        '<line x1="9" y1="14" x2="15" y2="14" />'
    ),
    "upload": (
        '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" />'
        '<polyline points="17 8 12 3 7 8" />'
        '<line x1="12" y1="3" x2="12" y2="15" />'
    ),
    "link": (
        '<path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71" />'
        '<path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71" />'
    ),
    "external_link": (
        '<path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6" />'
        '<polyline points="15 3 21 3 21 9" />'
        '<line x1="10" y1="14" x2="21" y2="3" />'
    ),
    "close": (
        '<line x1="18" y1="6" x2="6" y2="18" />'
        '<line x1="6" y1="6" x2="18" y2="18" />'
    ),
    "eye": (
        '<path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7-10-7-10-7z" />'
        '<circle cx="12" cy="12" r="3" />'
    ),
    "eye_off": (
        '<path d="M17.94 17.94A10.94 10.94 0 0 1 12 19c-6.5 0-10-7-10-7'
        'a20.29 20.29 0 0 1 5.06-5.94" />'
        '<path d="M9.9 4.24A10.94 10.94 0 0 1 12 5c6.5 0 10 7 10 7'
        'a20.36 20.36 0 0 1-2.16 3.19" />'
        '<path d="M14.12 14.12a3 3 0 1 1-4.24-4.24" />'
        '<line x1="1" y1="1" x2="23" y2="23" />'
    ),
}


@lru_cache(maxsize=256)
def get_svg_pixmap(name: str, color: str, size: int = 16) -> QPixmap:
    """Render a named SVG icon into a crisp device-independent QPixmap."""
    inner = _SVG_PATHS.get(name, _SVG_PATHS["brand"])
    svg_xml = (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" '
        f'viewBox="0 0 24 24" fill="none" stroke="{color}" stroke-width="1.75" '
        f'stroke-linecap="round" stroke-linejoin="round">{inner}</svg>'
    )
    renderer = QSvgRenderer(QByteArray(svg_xml.encode("utf-8")))
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    renderer.render(painter)
    painter.end()
    return pixmap


def get_icon(name: str, color: str, size: int = 16) -> QIcon:
    """Return a QIcon for a named vector glyph tinted to the given hex color."""
    return QIcon(get_svg_pixmap(name, color, size))
