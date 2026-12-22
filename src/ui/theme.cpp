#include "ui/theme.h"

#include <QGuiApplication>
#include <QStyle>
#include <QStyleHints>
#include <QVariant>

namespace uv::ui {

QString app_stylesheet() {
    return QStringLiteral(R"QSS(
QMainWindow, QDialog {
    background-color: #f1f5f9;
    color: #0f172a;
}

QWidget {
    font-family: "Microsoft YaHei UI", "PingFang SC", "Hiragino Sans GB", "Noto Sans CJK SC", sans-serif;
    font-size: 13px;
    color: #0f172a;
}

QScrollArea,
QScrollArea > QWidget > QWidget,
QStackedWidget,
QSplitter,
QSplitter::handle {
    background-color: transparent;
}

QListWidget {
    background-color: #ffffff;
    color: #0f172a;
    border: 1px solid #dbe2ea;
    border-radius: 6px;
    outline: none;
    selection-background-color: #dbeafe;
    selection-color: #1e3a8a;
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

QPushButton[buttonRole="success"]:disabled,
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
    padding: 3px 28px 3px 10px;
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
    background-color: #f8fafc;
}

QComboBox::drop-down:hover:!disabled {
    background-color: #e2e8f0;
}

QComboBox::drop-down:on {
    background-color: #eff6ff;
}

QComboBox::down-arrow {
    image: url(:/ndtheme/chevron-down.svg);
    width: 12px;
    height: 12px;
}

QComboBox::down-arrow:disabled {
    image: url(:/ndtheme/chevron-down-disabled.svg);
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
    padding: 0px 26px 0px 8px;
    min-height: 26px;
    max-height: 26px;
}

QSpinBox::up-button, QDoubleSpinBox::up-button {
    subcontrol-origin: border;
    subcontrol-position: top right;
    width: 22px;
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
    width: 22px;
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
    image: url(:/ndtheme/chevron-up-sm.svg);
    width: 9px;
    height: 9px;
}

QSpinBox::up-arrow:disabled, QDoubleSpinBox::up-arrow:disabled {
    image: url(:/ndtheme/chevron-up-sm-disabled.svg);
}

QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {
    image: url(:/ndtheme/chevron-down-sm.svg);
    width: 9px;
    height: 9px;
}

QSpinBox::down-arrow:disabled, QDoubleSpinBox::down-arrow:disabled {
    image: url(:/ndtheme/chevron-down-sm-disabled.svg);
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
    min-height: 24px;
    max-height: 24px;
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

QCheckBox {
    spacing: 6px;
    padding-right: 4px;
    color: #1e293b;
}

QCheckBox::indicator {
    width: 16px;
    height: 16px;
    border-radius: 4px;
    border: 1px solid #cbd5e1;
    background-color: #ffffff;
}

QCheckBox::indicator:checked {
    background-color: #2563eb;
    border-color: #2563eb;
    image: url(:/ndtheme/check-white.svg);
}

QCheckBox::indicator:checked:disabled {
    background-color: #e2e8f0;
    border-color: #cbd5e1;
    image: url(:/ndtheme/check-muted.svg);
}

QStatusBar {
    background-color: #e2e8f0;
    color: #334155;
    border-top: 1px solid #cbd5e1;
}

QLabel[role="sectionTitle"] {
    color: #334155;
    font-size: 12px;
    font-weight: 700;
}

QLabel[role="muted"] {
    color: #475569;
    font-size: 12px;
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

QLabel[role="infoBanner"] {
    background-color: #eff6ff;
    color: #1e3a8a;
    border: 1px solid #bfdbfe;
    border-radius: 6px;
    padding: 4px 10px;
    font-weight: 500;
}

QFrame[role="panelCard"] {
    background-color: #ffffff;
    border: 1px solid #dbe2ea;
    border-radius: 8px;
}

QFrame[role="infoCard"] {
    background-color: #f8fafc;
    border: 1px solid #dbe2ea;
    border-radius: 6px;
}

QFrame[role="actionStepCard"] {
    background-color: #f8fafc;
    border: 1px solid #cbd5e1;
    border-radius: 8px;
}

QFrame[role="actionStepCard"][stepState="ready"] {
    background-color: #eff6ff;
    border: 1px solid #60a5fa;
}

QFrame[role="actionStepCard"][stepState="done"] {
    background-color: #ecfdf5;
    border: 1px solid #34d399;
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

QLabel[role="warningBanner"] {
    background-color: #fffbeb;
    color: #92400e;
    border: 1px solid #fcd34d;
    border-radius: 6px;
    padding: 4px 10px;
    font-weight: 500;
}

QLabel[role="errorBanner"] {
    background-color: #fef2f2;
    color: #991b1b;
    border: 1px solid #fca5a5;
    border-radius: 6px;
    padding: 4px 10px;
    font-weight: 500;
}

QLabel[role="pathBadge"] {
    background-color: #f1f5f9;
    color: #1e293b;
    border: 1px solid #cbd5e1;
    border-radius: 5px;
    padding: 3px 8px;
    font-family: "Consolas", "Cascadia Mono", "SF Mono", monospace;
    font-size: 12px;
}

QToolButton[stepTab="true"] {
    background-color: #f1f5f9;
    color: #475569;
    border: 1px solid #cbd5e1;
    border-radius: 6px;
    padding: 4px 10px;
    font-weight: 600;
}

QToolButton[stepTab="true"]:hover:!checked {
    background-color: #eff6ff;
    color: #1d4ed8;
    border-color: #93c5fd;
}

QToolButton[stepTab="true"]:checked {
    background-color: #2563eb;
    color: #ffffff;
    border-color: #2563eb;
}

QToolButton[buttonRole="chipClose"] {
    background-color: transparent;
    color: #64748b;
    border: none;
    border-radius: 9px;
    padding: 0px;
    font-size: 14px;
    font-weight: 500;
    outline: none;
}

QToolButton[buttonRole="chipClose"]:hover:!disabled {
    background-color: #fee2e2;
    color: #dc2626;
}

QToolButton[buttonRole="chipClose"]:pressed:!disabled {
    background-color: #fecaca;
    color: #b91c1c;
}

QToolButton[buttonRole="chipClose"]:disabled {
    background-color: transparent;
    color: #cbd5e1;
}
)QSS");
}

void apply_theme(QApplication& app) {
    if (QStyleHints* hints = QGuiApplication::styleHints()) {
        hints->setColorScheme(Qt::ColorScheme::Light);
    }
    app.setStyleSheet(app_stylesheet());
}

void apply_theme(QWidget* widget) {
    if (widget) {
        widget->setStyleSheet(app_stylesheet());
    }
}

void set_widget_property(QWidget* widget, const char* name, const QVariant& value) {
    if (!widget) {
        return;
    }
    widget->setProperty(name, value);
    if (QStyle* style = widget->style()) {
        style->unpolish(widget);
        style->polish(widget);
    }
    widget->update();
}

void set_label_role(QWidget* label, const char* role) {
    set_widget_property(label, "role", QString::fromUtf8(role));
}

void set_button_role(QWidget* button, const char* role) {
    set_widget_property(button, "buttonRole", QString::fromUtf8(role));
}

}  // namespace uv::ui
