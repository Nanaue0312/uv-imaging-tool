#include "ui/usb_pu_control_widget.h"

#include "ui/theme.h"

#include <QCheckBox>
#include <QDoubleSpinBox>
#include <QGridLayout>
#include <QLabel>

#include <algorithm>

namespace uv::ui {

namespace {

struct PuUiSpec {
    const char* key;
    const char* label;
    const char* tooltip;
};

constexpr PuUiSpec kPuUiSpecs[] = {
    {"brightness", "亮度", "调整画面整体明暗基准（硬件 PU 控制）"},
    {"contrast", "对比度", "调整画面明暗反差强度（硬件 PU 控制）"},
    {"saturation", "饱和度", "调整色彩鲜艳度（硬件 PU 控制）"},
    {"hue", "色调", "调整画面色相偏移（硬件 PU 控制）"},
    {"sharpness", "锐度", "调整边缘锐化强度（硬件 PU 控制）"},
    {"gamma", "Gamma", "调整硬件 Gamma 亮度响应曲线"},
    {"gain", "增益", "调整传感器信号增益"},
    {"backlight_compensation", "背光补偿", "调整强背光场景亮度补偿"},
    {"white_balance_temperature", "白平衡色温", "手动设定白平衡色温"},
};

}  // namespace

UsbPuControlWidget::UsbPuControlWidget(QWidget* parent)
    : QGroupBox(QStringLiteral("影像效果"), parent) {
    auto* grid = new QGridLayout(this);
    grid->setContentsMargins(8, 8, 8, 8);
    grid->setHorizontalSpacing(6);
    grid->setVerticalSpacing(4);

    for (size_t i = 0; i < std::size(kPuUiSpecs); ++i) {
        const auto& spec = kPuUiSpecs[i];
        auto* chk = new QCheckBox(QString::fromUtf8(spec.label), this);
        chk->setToolTip(QString::fromUtf8(spec.tooltip));
        chk->setEnabled(false);

        auto* spin = new QDoubleSpinBox(this);
        spin->setDecimals(0);
        spin->setRange(-10000, 10000);
        spin->setMinimumWidth(86);
        spin->setEnabled(false);

        auto* rng = new QLabel(QStringLiteral("--"), this);
        set_label_role(rng, "muted");

        const std::string key = spec.key;
        connect(chk, &QCheckBox::toggled, this, [this, key, spin](bool checked) {
            if (updating_) return;
            spin->setEnabled(checked);
            emit control_applied(key, checked, spin->value());
        });
        connect(spin, QOverload<double>::of(&QDoubleSpinBox::valueChanged),
                this, [this, key, chk](double val) {
                    if (updating_) return;
                    if (chk->isChecked()) {
                        emit control_applied(key, true, val);
                    }
                });

        const int row = static_cast<int>(i);
        grid->addWidget(chk, row, 0);
        grid->addWidget(spin, row, 1);
        grid->addWidget(rng, row, 2);
        rows_[key] = Row{chk, spin, rng};
    }
    grid->setColumnStretch(1, 1);
}

void UsbPuControlWidget::set_states(
    const std::map<std::string, uv::platform::PuControlState>& states) {
    updating_ = true;
    for (auto& [key, row] : rows_) {
        row.enable_check->setChecked(false);
        row.enable_check->setEnabled(false);
        row.value_spin->setEnabled(false);
        row.range_label->setText(QStringLiteral("--"));
    }

    for (const auto& [key, state] : states) {
        auto it = rows_.find(key);
        if (it == rows_.end() || !state.range.supports_manual) {
            continue;
        }
        auto& row = it->second;
        row.enable_check->setEnabled(true);
        row.value_spin->setRange(state.range.minimum, state.range.maximum);
        row.value_spin->setSingleStep(std::max(1, state.range.step));
        if (state.current_value.has_value()) {
            row.value_spin->setValue(*state.current_value);
        }
        row.range_label->setText(
            QStringLiteral("[%1, %2]").arg(state.range.minimum).arg(state.range.maximum));
    }
    updating_ = false;
}

void UsbPuControlWidget::sync_control_value(const std::string& key, bool enabled, double value) {
    auto it = rows_.find(key);
    if (it == rows_.end()) return;
    updating_ = true;
    auto& row = it->second;
    if (row.enable_check->isEnabled()) {
        row.enable_check->setChecked(enabled);
        row.value_spin->setEnabled(enabled);
        row.value_spin->setValue(value);
    }
    updating_ = false;
}

}  // namespace uv::ui
