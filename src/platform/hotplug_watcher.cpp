#include "platform/hotplug_watcher.h"

#include <QMediaDevices>
#include <QTimer>

#ifdef _WIN32
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#include <windows.h>
#include <dbt.h>
#include <ks.h>
#include <ksmedia.h>
#endif

namespace uv::platform {

struct DeviceHotplugWatcher::Impl {
    QMediaDevices* media_devices = nullptr;
    QTimer* debounce_timer = nullptr;
#ifdef _WIN32
    HDEVNOTIFY dev_notify = nullptr;
#endif
};

DeviceHotplugWatcher::DeviceHotplugWatcher(QWidget* host_window, QObject* parent)
    : QObject(parent), impl_(std::make_unique<Impl>()) {
    impl_->debounce_timer = new QTimer(this);
    impl_->debounce_timer->setSingleShot(true);
    impl_->debounce_timer->setInterval(250);
    connect(impl_->debounce_timer, &QTimer::timeout, this, &DeviceHotplugWatcher::devices_changed);

    impl_->media_devices = new QMediaDevices(this);
    connect(impl_->media_devices, &QMediaDevices::videoInputsChanged,
            this, &DeviceHotplugWatcher::schedule_emit);

#ifdef _WIN32
    if (host_window) {
        static const GUID kKsCategoryVideo = {
            0x6994AD05, 0x93EF, 0x11D0,
            {0xA3, 0xCC, 0x00, 0xA0, 0xC9, 0x22, 0x31, 0x96}
        };
        DEV_BROADCAST_DEVICEINTERFACE_W filter{};
        filter.dbcc_size = sizeof(filter);
        filter.dbcc_devicetype = DBT_DEVTYP_DEVICEINTERFACE;
        filter.dbcc_classguid = kKsCategoryVideo;
        impl_->dev_notify = RegisterDeviceNotificationW(
            reinterpret_cast<HWND>(host_window->winId()),
            &filter,
            DEVICE_NOTIFY_WINDOW_HANDLE);
    }
#else
    (void)host_window;
#endif
}

DeviceHotplugWatcher::~DeviceHotplugWatcher() {
#ifdef _WIN32
    if (impl_->dev_notify) {
        UnregisterDeviceNotification(impl_->dev_notify);
        impl_->dev_notify = nullptr;
    }
#endif
}

bool DeviceHotplugWatcher::handle_native_event(const QByteArray& event_type, void* message) {
#ifdef _WIN32
    if (event_type == "windows_generic_MSG" && message) {
        const auto* msg = static_cast<const MSG*>(message);
        if (msg->message == WM_DEVICECHANGE &&
            (msg->wParam == DBT_DEVICEARRIVAL ||
             msg->wParam == DBT_DEVICEREMOVECOMPLETE ||
             msg->wParam == DBT_DEVNODES_CHANGED)) {
            schedule_emit();
        }
    }
#else
    (void)event_type;
    (void)message;
#endif
    return false;
}

void DeviceHotplugWatcher::schedule_emit() {
    impl_->debounce_timer->start();
}

}  // namespace uv::platform
