#pragma once

#include <QObject>
#include <QWidget>

#include <memory>

namespace uv::platform {

/**
 * Cross-platform USB camera hotplug notifier with 250ms debounce.
 * - Windows: registers RegisterDeviceNotificationW for KSCATEGORY_VIDEO
 *   plus QMediaDevices::videoInputsChanged.
 * - macOS: QMediaDevices::videoInputsChanged (CoreMediaIO / IOKit notifications).
 */
class DeviceHotplugWatcher : public QObject {
    Q_OBJECT

public:
    explicit DeviceHotplugWatcher(QWidget* host_window, QObject* parent = nullptr);
    ~DeviceHotplugWatcher() override;

    /**
     * Call from host QMainWindow::nativeEvent so WM_DEVICECHANGE is forwarded on Windows.
     */
    bool handle_native_event(const QByteArray& event_type, void* message);

signals:
    void devices_changed();

private:
    void schedule_emit();

    struct Impl;
    std::unique_ptr<Impl> impl_;
};

}  // namespace uv::platform
