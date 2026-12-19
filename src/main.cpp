#include "benchmark/benchmark_cli.h"
#include "core/config.h"
#include "core/version.h"
#include "ui/main_window.h"
#include "ui/theme.h"

#include <QApplication>
#include <QCommandLineOption>
#include <QCommandLineParser>
#include <QCoreApplication>
#include <QElapsedTimer>
#include <QStringList>

#include <cstring>
#include <filesystem>
#include <iostream>
#include <string>

#ifdef __APPLE__
#include <mach-o/dyld.h>
#endif

namespace {

#ifdef __APPLE__
void configure_macos_bundled_plugin_path() {
    uint32_t size = 0;
    _NSGetExecutablePath(nullptr, &size);
    if (size == 0) {
        return;
    }
    std::string buf(size, '\0');
    if (_NSGetExecutablePath(buf.data(), &size) != 0) {
        return;
    }
    std::error_code ec;
    const std::filesystem::path exe_path =
        std::filesystem::weakly_canonical(std::filesystem::path(buf.c_str()), ec);
    if (ec) {
        return;
    }
    const std::filesystem::path plugins_dir = (exe_path.parent_path() / ".." / "PlugIns").lexically_normal();
    if (std::filesystem::is_regular_file(plugins_dir / "platforms" / "libqcocoa.dylib", ec) && !ec) {
        QCoreApplication::setLibraryPaths({QString::fromUtf8(plugins_dir.string().c_str())});
    }
}
#endif

}  // namespace

int main(int argc, char* argv[]) {
    for (int i = 1; i < argc; ++i) {
        if (std::strcmp(argv[i], "--benchmark") == 0) {
            return uv::benchmark::run_benchmark_cli(argc, argv);
        }
    }

    QElapsedTimer startup_timer;
    startup_timer.start();

#ifdef __APPLE__
    configure_macos_bundled_plugin_path();
#endif

    QApplication app(argc, argv);
    QApplication::setApplicationName(QStringLiteral("UV Imaging Tool"));
    QApplication::setApplicationVersion(
        QString::fromUtf8(uv::core::kAppVersion.data(), static_cast<qsizetype>(uv::core::kAppVersion.size())));

    QCommandLineParser parser;
    parser.setApplicationDescription(QStringLiteral("UV Imaging Tool (C++ Qt6 Widgets + QRhi)"));
    parser.addHelpOption();
    parser.addVersionOption();
    QCommandLineOption smoke_option(
        QStringLiteral("smoke-test"),
        QStringLiteral("Initialize the main window, report startup latency, and exit immediately."));
    parser.addOption(smoke_option);
    parser.process(app);

    uv::ui::apply_theme(app);

    const uv::core::AppConfig config = uv::core::AppConfig::load();
    uv::ui::MainWindow window(config);

    if (parser.isSet(smoke_option)) {
        window.show();
        QApplication::processEvents();
        std::cout << "smoke-test ok, startup_ms=" << startup_timer.elapsed() << std::endl;
        return 0;
    }

    window.show();
    return app.exec();
}
