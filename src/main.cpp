#include "benchmark/benchmark_cli.h"
#include "core/config.h"
#include "core/version.h"
#include "ui/main_window.h"
#include "ui/theme.h"

#include <QApplication>
#include <QCommandLineOption>
#include <QCommandLineParser>
#include <QElapsedTimer>

#include <cstring>
#include <iostream>

int main(int argc, char* argv[]) {
    for (int i = 1; i < argc; ++i) {
        if (std::strcmp(argv[i], "--benchmark") == 0) {
            return uv::benchmark::run_benchmark_cli(argc, argv);
        }
    }

    QElapsedTimer startup_timer;
    startup_timer.start();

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
