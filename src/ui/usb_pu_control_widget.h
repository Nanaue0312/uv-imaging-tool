#pragma once

#include "platform/device_control.h"

#include <QGroupBox>

#include <map>
#include <string>

class QCheckBox;
class QDoubleSpinBox;
class QLabel;

namespace uv::ui {

/**
 * Reusable USB camera hardware VideoProcAmp PU control panel.
 * Strictly read-only on device load: only writes hardware when the user explicitly
 * enables a control checkbox or edits its value.
 */
class UsbPuControlWidget : public QGroupBox {
    Q_OBJECT

public:
    explicit UsbPuControlWidget(QWidget* parent = nullptr);

    void set_states(const std::map<std::string, uv::platform::PuControlState>& states);
    void sync_control_value(const std::string& key, bool enabled, double value);

signals:
    void control_applied(const std::string& key, bool enabled, double value);

private:
    struct Row {
        QCheckBox* enable_check = nullptr;
        QDoubleSpinBox* value_spin = nullptr;
        QLabel* range_label = nullptr;
    };

    std::map<std::string, Row> rows_;
    bool updating_ = false;
};

}  // namespace uv::ui
