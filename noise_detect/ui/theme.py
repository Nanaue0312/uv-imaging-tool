"""Shared visual theme, semantic widget helpers, and chart font utilities."""
from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path

from matplotlib import font_manager  # type: ignore[import-not-found]
from matplotlib.font_manager import FontProperties  # type: ignore[import-not-found]
from PySide6.QtCore import QDir, Qt  # type: ignore[import-not-found]
from PySide6.QtWidgets import (  # type: ignore[import-not-found]
    QGroupBox,
    QPushButton,
    QSizePolicy,
    QWidget,
)


CONTROL_HEIGHT = 28

_SVG_ICONS: dict[str, str] = {
    "chevron-down.svg": (
        '<svg xmlns="http://www.w3.org/2000/svg" width="12" height="12" viewBox="0 0 12 12">'
        '<path d="M2.5 4.25L6 7.75L9.5 4.25" fill="none" stroke="#475569" '
        'stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>'
    ),
    "chevron-down-disabled.svg": (
        '<svg xmlns="http://www.w3.org/2000/svg" width="12" height="12" viewBox="0 0 12 12">'
        '<path d="M2.5 4.25L6 7.75L9.5 4.25" fill="none" stroke="#94a3b8" '
        'stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>'
    ),
    "chevron-up-sm.svg": (
        '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10" viewBox="0 0 10 10">'
        '<path d="M2.2 6.5L5 3.5L7.8 6.5" fill="none" stroke="#475569" '
        'stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>'
    ),
    "chevron-down-sm.svg": (
        '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10" viewBox="0 0 10 10">'
        '<path d="M2.2 3.5L5 6.5L7.8 3.5" fill="none" stroke="#475569" '
        'stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>'
    ),
    "chevron-up-sm-disabled.svg": (
        '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10" viewBox="0 0 10 10">'
        '<path d="M2.2 6.5L5 3.5L7.8 6.5" fill="none" stroke="#94a3b8" '
        'stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>'
    ),
    "chevron-down-sm-disabled.svg": (
        '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10" viewBox="0 0 10 10">'
        '<path d="M2.2 3.5L5 6.5L7.8 3.5" fill="none" stroke="#94a3b8" '
        'stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>'
    ),
    "check-white.svg": (
        '<svg xmlns="http://www.w3.org/2000/svg" width="12" height="12" viewBox="0 0 12 12">'
        '<path d="M2.4 6.2L4.9 8.7L9.6 3.5" fill="none" stroke="#ffffff" '
        'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>'
    ),
    "check-muted.svg": (
        '<svg xmlns="http://www.w3.org/2000/svg" width="12" height="12" viewBox="0 0 12 12">'
        '<path d="M2.4 6.2L4.9 8.7L9.6 3.5" fill="none" stroke="#94a3b8" '
        'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>'
    ),
}


def _ensure_theme_icons() -> Path:
    """Materialize crisp SVG subcontrol icons in temp storage and register search path."""
    digest = hashlib.sha256(
        "\n".join(f"{name}:{svg}" for name, svg in sorted(_SVG_ICONS.items())).encode("utf-8")
    ).hexdigest()[:12]
    icon_dir = Path(tempfile.gettempdir()) / f"noise_detect_theme_{digest}"
    icon_dir.mkdir(parents=True, exist_ok=True)
    for name, content in _SVG_ICONS.items():
        target = icon_dir / name
        if not target.exists():
            fd, tmp_name = tempfile.mkstemp(dir=icon_dir, prefix=f".{name}.", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(content)
                os.replace(tmp_name, target)
            except BaseException:
                if os.path.exists(tmp_name):
                    os.unlink(tmp_name)
                raise
    icon_dir_str = str(icon_dir)
    if icon_dir_str not in QDir.searchPaths("ndtheme"):
        QDir.addSearchPath("ndtheme", icon_dir_str)
    return icon_dir


_ensure_theme_icons()


APP_STYLESHEET = """
QMainWindow, QDialog {
    background-color: #f1f5f9;
    color: #0f172a;
}

QWidget {
    font-family: "Microsoft YaHei UI", "PingFang SC", "Hiragino Sans GB", "Noto Sans CJK SC", sans-serif;
    font-size: 13px;
    color: #0f172a;
}

QGroupBox {
    background-color: #ffffff;
    border: 1px solid #dbe2ea;
    border-radius: 8px;
    margin-top: 20px;
    padding-top: 6px;
    font-weight: 700;
    font-size: 12px;
}

QGroupBox::title {
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 2px;
    top: 0px;
    padding: 0 2px;
    color: #334155;
    background-color: transparent;
}

QTabWidget::pane {
    background-color: transparent;
    border: none;
    border-top: 1px solid #cbd5e1;
    margin-top: -1px;
}

QTabBar::tab {
    background-color: #e2e8f0;
    color: #475569;
    border: 1px solid #cbd5e1;
    border-bottom: none;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    padding: 6px 18px;
    margin-right: 4px;
    font-weight: 600;
    outline: none;
}

QTabBar::tab:hover:!selected:!disabled {
    background-color: #eff6ff;
    color: #1d4ed8;
}

QTabBar::tab:selected {
    background-color: #ffffff;
    color: #1d4ed8;
    border-bottom: 2px solid #2563eb;
}

QTabBar::tab:disabled {
    color: #94a3b8;
    background-color: #f1f5f9;
}

QPushButton {
    background-color: #ffffff;
    color: #1e293b;
    border: 1px solid #cbd5e1;
    border-radius: 6px;
    padding: 3px 12px;
    min-height: 20px;
    font-weight: 500;
    outline: none;
}

QPushButton:hover:!disabled {
    background-color: #f8fafc;
    border-color: #94a3b8;
    color: #0f172a;
}

QPushButton:pressed:!disabled {
    background-color: #f1f5f9;
    border-color: #64748b;
}

QPushButton:focus:!disabled {
    border-color: #60a5fa;
}

QPushButton:disabled {
    background-color: #f8fafc;
    color: #94a3b8;
    border-color: #e2e8f0;
}

QPushButton[buttonRole="subtle"] {
    background-color: #f8fafc;
    color: #334155;
    border-color: #e2e8f0;
    font-weight: 500;
}

QPushButton[buttonRole="subtle"]:hover:!disabled {
    background-color: #f1f5f9;
    color: #0f172a;
    border-color: #cbd5e1;
}

QPushButton[buttonRole="subtle"]:pressed:!disabled {
    background-color: #e2e8f0;
    border-color: #94a3b8;
}

QPushButton[buttonRole="subtle"]:disabled {
    background-color: #f8fafc;
    color: #94a3b8;
    border-color: #e2e8f0;
}

QPushButton[compact="true"] {
    padding: 3px 6px;
}

QPushButton[buttonRole="primary"] {
    background-color: #2563eb;
    color: #ffffff;
    border-color: #2563eb;
    font-weight: 600;
}

QPushButton[buttonRole="primary"]:hover:!disabled {
    background-color: #1d4ed8;
    border-color: #1d4ed8;
    color: #ffffff;
}

QPushButton[buttonRole="primary"]:pressed:!disabled {
    background-color: #1e40af;
    border-color: #1e40af;
}

QPushButton[buttonRole="primary"]:focus:!disabled {
    border-color: #1e3a8a;
}

QPushButton[buttonRole="primary"]:disabled {
    background-color: #f8fafc;
    color: #94a3b8;
    border-color: #e2e8f0;
}

QPushButton[buttonRole="success"] {
    background-color: #059669;
    color: #ffffff;
    border-color: #059669;
    font-weight: 600;
}

QPushButton[buttonRole="success"]:hover:!disabled {
    background-color: #047857;
    border-color: #047857;
    color: #ffffff;
}

QPushButton[buttonRole="success"]:pressed:!disabled {
    background-color: #065f46;
    border-color: #065f46;
}

QPushButton[buttonRole="success"]:focus:!disabled {
    border-color: #064e3b;
}

QPushButton[buttonRole="success"]:disabled {
    background-color: #f8fafc;
    color: #94a3b8;
    border-color: #e2e8f0;
}

QPushButton[buttonRole="danger"] {
    background-color: #dc2626;
    color: #ffffff;
    border-color: #dc2626;
    font-weight: 600;
}

QPushButton[buttonRole="danger"]:hover:!disabled {
    background-color: #b91c1c;
    border-color: #b91c1c;
    color: #ffffff;
}

QPushButton[buttonRole="danger"]:pressed:!disabled {
    background-color: #991b1b;
    border-color: #991b1b;
}

QPushButton[buttonRole="danger"]:focus:!disabled {
    border-color: #7f1d1d;
}

QPushButton[buttonRole="danger"]:disabled {
    background-color: #f8fafc;
    color: #94a3b8;
    border-color: #e2e8f0;
}

QComboBox, QSpinBox, QDoubleSpinBox, QLineEdit, QPlainTextEdit {
    background-color: #ffffff;
    color: #0f172a;
    border: 1px solid #cbd5e1;
    border-radius: 6px;
    padding: 3px 8px;
    min-height: 20px;
    selection-background-color: #dbeafe;
    selection-color: #1e3a8a;
}

QComboBox:hover:!disabled,
QSpinBox:hover:!disabled,
QDoubleSpinBox:hover:!disabled,
QLineEdit:hover:!disabled {
    border-color: #94a3b8;
}

QComboBox:focus,
QComboBox:on,
QSpinBox:focus,
QDoubleSpinBox:focus,
QLineEdit:focus {
    border-color: #2563eb;
}

QComboBox:disabled,
QSpinBox:disabled,
QDoubleSpinBox:disabled,
QLineEdit:disabled {
    background-color: #f8fafc;
    color: #94a3b8;
    border-color: #e2e8f0;
}

QComboBox {
    padding: 3px 28px 3px 8px;
}

QComboBox::drop-down {
    subcontrol-origin: border;
    subcontrol-position: top right;
    width: 24px;
    margin: 1px 1px 1px 0px;
    border: none;
    border-left: 1px solid #e2e8f0;
    border-top-right-radius: 5px;
    border-bottom-right-radius: 5px;
    background-color: transparent;
}

QComboBox::drop-down:hover:!disabled {
    background-color: #f8fafc;
}

QComboBox::drop-down:on {
    background-color: #eff6ff;
}

QComboBox::down-arrow {
    image: url(ndtheme:chevron-down.svg);
    width: 12px;
    height: 12px;
}

QComboBox::down-arrow:disabled {
    image: url(ndtheme:chevron-down-disabled.svg);
}

QListWidget#datasetList, QListWidget#datasetFindings, QTableWidget#datasetList {
    background-color: #ffffff;
    color: #0f172a;
    border: 1px solid #cbd5e1;
    border-radius: 6px;
    selection-background-color: #dbeafe;
    selection-color: #0f172a;
}

QTabWidget#calibrationWorkflowTabs::pane {
    border-top: 1px solid #cbd5e1;
    background-color: transparent;
}

QTabWidget#calibrationWorkflowTabs > QTabBar::tab {
    padding: 4px 14px;
    font-size: 12px;
}

QComboBox QAbstractItemView {
    background-color: #ffffff;
    color: #0f172a;
    border: 1px solid #cbd5e1;
    border-radius: 6px;
    padding: 4px;
    outline: none;
    selection-background-color: #eff6ff;
    selection-color: #1d4ed8;
}

QComboBox QAbstractItemView::item {
    min-height: 24px;
    padding: 3px 8px;
    border-radius: 4px;
}

QComboBox QAbstractItemView::item:selected,
QComboBox QAbstractItemView::item:hover {
    background-color: #eff6ff;
    color: #1d4ed8;
}

QSpinBox, QDoubleSpinBox {
    padding: 0px 24px 0px 8px;
    min-height: 26px;
    max-height: 26px;
}

QSpinBox::up-button, QDoubleSpinBox::up-button {
    subcontrol-origin: border;
    subcontrol-position: top right;
    width: 20px;
    height: 13px;
    margin: 1px 1px 0px 0px;
    border: none;
    border-left: 1px solid #e2e8f0;
    border-bottom: 1px solid #e2e8f0;
    border-top-right-radius: 5px;
    background-color: #f8fafc;
}

QSpinBox::down-button, QDoubleSpinBox::down-button {
    subcontrol-origin: border;
    subcontrol-position: bottom right;
    width: 20px;
    height: 13px;
    margin: 0px 1px 1px 0px;
    border: none;
    border-left: 1px solid #e2e8f0;
    border-bottom-right-radius: 5px;
    background-color: #f8fafc;
}

QSpinBox::up-button:hover:!disabled,
QDoubleSpinBox::up-button:hover:!disabled,
QSpinBox::down-button:hover:!disabled,
QDoubleSpinBox::down-button:hover:!disabled {
    background-color: #e2e8f0;
}

QSpinBox::up-button:pressed:!disabled,
QDoubleSpinBox::up-button:pressed:!disabled,
QSpinBox::down-button:pressed:!disabled,
QDoubleSpinBox::down-button:pressed:!disabled {
    background-color: #cbd5e1;
}

QSpinBox::up-button:disabled,
QDoubleSpinBox::up-button:disabled,
QSpinBox::down-button:disabled,
QDoubleSpinBox::down-button:disabled {
    background-color: #f8fafc;
    border-color: #e2e8f0;
}

QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {
    image: url(ndtheme:chevron-up-sm.svg);
    width: 9px;
    height: 9px;
}

QSpinBox::up-arrow:disabled, QDoubleSpinBox::up-arrow:disabled {
    image: url(ndtheme:chevron-up-sm-disabled.svg);
}

QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {
    image: url(ndtheme:chevron-down-sm.svg);
    width: 9px;
    height: 9px;
}

QSpinBox::down-arrow:disabled, QDoubleSpinBox::down-arrow:disabled {
    image: url(ndtheme:chevron-down-sm-disabled.svg);
}

QCheckBox {
    spacing: 6px;
    color: #1e293b;
    outline: none;
}

QCheckBox:disabled {
    color: #94a3b8;
}

QCheckBox::indicator {
    width: 16px;
    height: 16px;
    border-radius: 4px;
    border: 1px solid #cbd5e1;
    background-color: #ffffff;
}

QCheckBox::indicator:hover:!disabled {
    border-color: #94a3b8;
    background-color: #f8fafc;
}

QCheckBox::indicator:checked {
    background-color: #2563eb;
    border-color: #2563eb;
    image: url(ndtheme:check-white.svg);
}

QCheckBox::indicator:checked:hover:!disabled {
    background-color: #1d4ed8;
    border-color: #1d4ed8;
}

QCheckBox::indicator:disabled {
    background-color: #f8fafc;
    border-color: #e2e8f0;
}

QCheckBox::indicator:checked:disabled {
    background-color: #e2e8f0;
    border-color: #cbd5e1;
    image: url(ndtheme:check-muted.svg);
}

QSlider {
    min-height: 24px;
}

QSlider::groove:horizontal {
    height: 6px;
    background-color: #e2e8f0;
    border-radius: 3px;
}

QSlider::groove:horizontal:disabled {
    background-color: #f1f5f9;
}

QSlider::sub-page:horizontal {
    background-color: #2563eb;
    border-radius: 3px;
}

QSlider::sub-page:horizontal:disabled {
    background-color: #cbd5e1;
}

QSlider::handle:horizontal {
    background-color: #ffffff;
    border: 2px solid #2563eb;
    width: 14px;
    height: 14px;
    margin: -5px 0;
    border-radius: 8px;
}

QSlider::handle:horizontal:hover:!disabled {
    background-color: #eff6ff;
    border-color: #1d4ed8;
}

QSlider::handle:horizontal:pressed:!disabled {
    background-color: #dbeafe;
    border-color: #1e40af;
}

QSlider::handle:horizontal:disabled {
    background-color: #f8fafc;
    border-color: #cbd5e1;
}

QProgressBar {
    background-color: #f1f5f9;
    border: 1px solid #cbd5e1;
    border-radius: 6px;
    text-align: center;
    color: #0f172a;
    font-weight: 600;
    min-height: 26px;
    max-height: 26px;
}

QProgressBar::chunk {
    background-color: #93c5fd;
    border-radius: 5px;
}

QTableWidget {
    background-color: #ffffff;
    alternate-background-color: #f8fafc;
    border: 1px solid #dbe2ea;
    border-radius: 6px;
    gridline-color: #e2e8f0;
    selection-background-color: #dbeafe;
    selection-color: #1e3a8a;
    outline: none;
}

QHeaderView::section {
    background-color: #f8fafc;
    color: #334155;
    border: none;
    border-bottom: 1px solid #dbe2ea;
    border-right: 1px solid #e2e8f0;
    padding: 5px 6px;
    font-weight: 600;
}

QScrollBar:vertical {
    background: transparent;
    width: 8px;
    margin: 2px 0;
}

QScrollBar::handle:vertical {
    background: #cbd5e1;
    border-radius: 4px;
    min-height: 24px;
}

QScrollBar::handle:vertical:hover {
    background: #94a3b8;
}

QScrollBar::add-line:vertical,
QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical,
QScrollBar::sub-page:vertical {
    background: none;
    height: 0px;
}

QScrollBar:horizontal {
    background: transparent;
    height: 8px;
    margin: 0 2px;
}

QScrollBar::handle:horizontal {
    background: #cbd5e1;
    border-radius: 4px;
    min-width: 24px;
}

QScrollBar::handle:horizontal:hover {
    background: #94a3b8;
}

QScrollBar::add-line:horizontal,
QScrollBar::sub-line:horizontal,
QScrollBar::add-page:horizontal,
QScrollBar::sub-page:horizontal {
    background: none;
    width: 0px;
}

QStatusBar {
    background-color: #e2e8f0;
    color: #334155;
    border-top: 1px solid #cbd5e1;
}

QStatusBar::item {
    border: none;
}

QToolTip {
    background-color: #0f172a;
    color: #f8fafc;
    border: 1px solid #334155;
    border-radius: 5px;
    padding: 6px 8px;
}

QLabel[role="sectionTitle"] {
    color: #334155;
    font-size: 12px;
    font-weight: 700;
}

QLabel[role="muted"] {
    color: #475569;
    font-size: 12px;
    font-weight: 400;
}

QLabel[role="pathBadge"] {
    background-color: #f8fafc;
    color: #334155;
    border: 1px solid #cbd5e1;
    border-radius: 6px;
    padding: 3px 8px;
    min-height: 20px;
}

QLabel[role="metricValue"] {
    font-family: "Consolas", "Cascadia Mono", "SF Mono", monospace;
    font-weight: 700;
    color: #0f172a;
}

QLabel[role="metricHighlight"] {
    font-family: "Consolas", "Cascadia Mono", "SF Mono", monospace;
    font-size: 15px;
    font-weight: 700;
    color: #1d4ed8;
}

QLabel[role="statusNeutral"] {
    color: #334155;
    font-weight: 600;
}

QLabel[role="statusSuccess"] {
    color: #047857;
    font-weight: 600;
}

QLabel[role="statusWarning"] {
    color: #b45309;
    font-weight: 600;
}

QLabel[role="statusError"] {
    color: #b91c1c;
    font-weight: 600;
}

QLabel[role="infoBanner"] {
    background-color: #eff6ff;
    color: #1e3a8a;
    border: 1px solid #bfdbfe;
    border-radius: 6px;
    padding: 4px 10px;
    font-weight: 500;
}

QLabel[role="warningBanner"] {
    background-color: #fffbeb;
    color: #92400e;
    border: 1px solid #fcd34d;
    border-radius: 6px;
    padding: 5px 10px;
    font-weight: 500;
}

QLabel[role="errorBanner"] {
    background-color: #fef2f2;
    color: #991b1b;
    border: 1px solid #fca5a5;
    border-radius: 6px;
    padding: 5px 10px;
    font-weight: 500;
}

QLabel[role="successBanner"] {
    background-color: #ecfdf5;
    color: #065f46;
    border: 1px solid #6ee7b7;
    border-radius: 6px;
    padding: 5px 10px;
    font-weight: 500;
}

QLabel[role="videoCanvas"] {
    background-color: #0f172a;
    color: #cbd5e1;
    border: 1px solid #334155;
    border-radius: 8px;
    font-size: 13px;
}

QFrame[role="panelCard"] {
    background-color: #ffffff;
    border: 1px solid #dbe2ea;
    border-radius: 8px;
}

QFrame[role="stepperBar"] {
    background-color: #ffffff;
    border: 1px solid #dbe2ea;
    border-radius: 8px;
}

QPushButton[buttonRole="stepTab"] {
    background-color: transparent;
    color: #475569;
    border: 1px solid transparent;
    border-radius: 6px;
    padding: 6px 12px;
    font-weight: 600;
    text-align: left;
}

QPushButton[buttonRole="stepTab"]:hover:!disabled {
    background-color: #f8fafc;
    border-color: #cbd5e1;
    color: #0f172a;
}

QPushButton[buttonRole="stepTab"][stepActive="true"] {
    background-color: #eff6ff;
    border: 1px solid #93c5fd;
    color: #1d4ed8;
}

QPushButton[buttonRole="stepTab"][stepDone="true"][stepActive="false"] {
    background-color: #f0fdf4;
    border: 1px solid #bbf7d0;
    color: #047857;
}

QPushButton[buttonRole="segment"] {
    background-color: #f8fafc;
    color: #334155;
    border: 1px solid #cbd5e1;
    border-radius: 6px;
    padding: 3px 10px;
    font-size: 12px;
    font-weight: 500;
}

QPushButton[buttonRole="segment"]:hover:!disabled:!checked {
    background-color: #f1f5f9;
    border-color: #94a3b8;
    color: #0f172a;
}

QPushButton[buttonRole="segment"]:checked {
    background-color: #2563eb;
    color: #ffffff;
    border-color: #2563eb;
    font-weight: 600;
}

QPushButton[buttonRole="segment"]:disabled {
    background-color: #f8fafc;
    color: #94a3b8;
    border-color: #e2e8f0;
}

QPushButton[buttonRole="chip"] {
    background-color: #f1f5f9;
    color: #334155;
    border: 1px solid #cbd5e1;
    border-radius: 11px;
    padding: 2px 9px;
    min-height: 18px;
    font-size: 12px;
    font-weight: 500;
}

QPushButton[buttonRole="chip"]:hover:!disabled {
    background-color: #eff6ff;
    border-color: #93c5fd;
    color: #1d4ed8;
}

QPushButton[buttonRole="chip"]:disabled {
    background-color: #f8fafc;
    color: #94a3b8;
    border-color: #e2e8f0;
}

QFrame[role="actionStepCard"] {
    background-color: #f8fafc;
    border: 1px solid #dbe2ea;
    border-radius: 8px;
}

QFrame[role="actionStepCard"][stepState="ready"] {
    background-color: #eff6ff;
    border: 1px solid #93c5fd;
}

QFrame[role="actionStepCard"][stepState="done"] {
    background-color: #ecfdf5;
    border: 1px solid #6ee7b7;
}

QFrame[role="infoCard"] {
    background-color: #f8fafc;
    border: 1px solid #cbd5e1;
    border-radius: 6px;
}

QFrame[role="metricCard"] {
    background-color: #ffffff;
    border: 1px solid #dbe2ea;
    border-radius: 7px;
}

QFrame[role="metricCard"]:hover {
    border-color: #60a5fa;
    background-color: #eff6ff;
}
"""


def apply_theme(widget: QWidget) -> None:
    """Ensure SVG theme assets are registered and apply the shared stylesheet."""
    _ensure_theme_icons()
    widget.setStyleSheet(APP_STYLESHEET)


def set_widget_property(widget: QWidget, name: str, value: str) -> None:
    """Set a dynamic Qt property and polish the widget so QSS updates immediately."""
    widget.setProperty(name, value)
    style = widget.style()
    if style is not None:
        style.unpolish(widget)
        style.polish(widget)


def set_button_role(button: QPushButton, role: str) -> None:
    """Apply a semantic visual role ('primary', 'success', 'danger', 'subtle', or '') to a button."""
    set_widget_property(button, "buttonRole", role)


def set_label_role(widget: QWidget, role: str) -> None:
    """Apply a semantic visual role to a label or status banner."""
    set_widget_property(widget, "role", role)


def configure_group_box(group: QGroupBox) -> None:
    """Keep a section group box compact vertically with unified padding."""
    group.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
    layout = group.layout()
    if layout is not None:
        layout.setContentsMargins(10, 6, 10, 8)
        layout.setSpacing(6)
    group.adjustSize()


def style_video_placeholder(label: QWidget) -> None:
    """Style a video/image preview box consistently."""
    set_label_role(label, "videoCanvas")
    label.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)


def chinese_font_properties() -> FontProperties:
    """Select an installed CJK font so Matplotlib can render Chinese text."""
    preferred_families = (
        "PingFang SC",
        "Hiragino Sans GB",
        "Heiti SC",
        "Arial Unicode MS",
        "Microsoft YaHei",
        "SimHei",
        "Noto Sans CJK SC",
    )
    installed = {font.name: font.fname for font in font_manager.fontManager.ttflist}
    for family in preferred_families:
        path = installed.get(family)
        if path:
            return FontProperties(fname=path)
    return FontProperties(family="sans-serif")
