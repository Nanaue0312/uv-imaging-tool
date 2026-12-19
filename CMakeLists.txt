cmake_minimum_required(VERSION 3.24)

# Allow older FetchContent subprojects (e.g. miniz 3.0.2) to configure under CMake 4.x
set(CMAKE_POLICY_VERSION_MINIMUM 3.5 CACHE STRING "Minimum policy version for FetchContent subprojects")

# Allow FetchContent_Populate for prebuilt archive extraction (FFmpeg) without deprecation warnings
if(POLICY CMP0169)
    cmake_policy(SET CMP0169 OLD)
endif()

set(UV_VERSION_OVERRIDE "" CACHE STRING "Optional version override (e.g. from CI release tag)")
if(UV_VERSION_OVERRIDE)
    set(_uv_proj_version "${UV_VERSION_OVERRIDE}")
else()
    set(_uv_proj_version "0.2.0")
endif()

project(uv_imaging_tool
    VERSION ${_uv_proj_version}
    DESCRIPTION "UV Imaging Tool - C++ Qt 6 Widgets & QRhi rewrite"
    LANGUAGES CXX C
)

if(APPLE)
    enable_language(OBJCXX)
endif()

# Single source of truth for application version & short git SHA
set(UV_GIT_SHA "unknown" CACHE STRING "Short Git commit SHA embedded in version metadata")
if(UV_GIT_SHA STREQUAL "unknown")
    find_package(Git QUIET)
    if(GIT_FOUND)
        execute_process(
            COMMAND "${GIT_EXECUTABLE}" rev-parse --short=7 HEAD
            WORKING_DIRECTORY "${CMAKE_SOURCE_DIR}"
            OUTPUT_VARIABLE _uv_git_sha
            OUTPUT_STRIP_TRAILING_WHITESPACE
            ERROR_QUIET
        )
        if(_uv_git_sha)
            set(UV_GIT_SHA "${_uv_git_sha}")
        endif()
    endif()
endif()
add_compile_definitions(
    UV_APP_VERSION_STR="${PROJECT_VERSION}"
    UV_APP_GIT_SHA_STR="${UV_GIT_SHA}"
)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

# Auto-detect MSYS2 CLANG64 prefix when compiling with MinGW/Clang on Windows,
# or read locally installed Qt prefix created by scripts/setup_qt.{ps1,sh}
if(WIN32 AND MINGW AND NOT DEFINED CMAKE_PREFIX_PATH)
    get_filename_component(_compiler_bin_dir "${CMAKE_CXX_COMPILER}" DIRECTORY)
    get_filename_component(_clang64_root "${_compiler_bin_dir}" DIRECTORY)
    if(EXISTS "${_clang64_root}/lib/cmake/Qt6/Qt6Config.cmake")
        list(PREPEND CMAKE_PREFIX_PATH "${_clang64_root}")
        message(STATUS "Using MSYS2 CLANG64 prefix: ${_clang64_root}")
    endif()
elseif(NOT DEFINED CMAKE_PREFIX_PATH AND EXISTS "${CMAKE_SOURCE_DIR}/.cmake-qt-path")
    file(READ "${CMAKE_SOURCE_DIR}/.cmake-qt-path" _uv_qt_prefix)
    string(STRIP "${_uv_qt_prefix}" _uv_qt_prefix)
    if(EXISTS "${_uv_qt_prefix}")
        list(PREPEND CMAKE_PREFIX_PATH "${_uv_qt_prefix}")
        message(STATUS "Using Qt prefix from .cmake-qt-path: ${_uv_qt_prefix}")
    endif()
endif()

option(UV_BUILD_TESTS "Build C++ Catch2 unit tests" ON)
option(UV_ENABLE_OPENCV "Build and link trimmed OpenCV (core, imgproc, imgcodecs, photo)" ON)
option(UV_ENABLE_FFMPEG "Link in-process FFmpeg C libraries" ON)
set(UV_FFMPEG_ROOT "" CACHE PATH "Optional explicit path to FFmpeg development root")

find_package(Qt6 6.8 REQUIRED COMPONENTS
    Core
    Gui
    Widgets
    Multimedia
    PrintSupport
    ShaderTools
    Svg
)
if(NOT TARGET Qt6::GuiPrivate)
    find_package(Qt6 REQUIRED COMPONENTS GuiPrivate)
endif()

# Configure third-party FetchContent dependencies BEFORE qt_standard_project_setup()
# enables global CMAKE_AUTOMOC/AUTOUIC, which would otherwise attach *_autogen targets
# to OpenCV and fail on generated opencl_kernels_*.hpp headers.
include(cmake/Dependencies.cmake)
include(cmake/Packaging.cmake)

qt_standard_project_setup(REQUIRES 6.8)
set(CMAKE_AUTOMOC ON)
set(CMAKE_AUTORCC ON)
set(CMAKE_AUTOUIC OFF)

# ---------------------------------------------------------------------------
# Core non-UI library (domain models, config, metrics, algorithms, recording)
# ---------------------------------------------------------------------------
add_library(uv_core STATIC
    src/core/models.h
    src/core/config.h
    src/core/config.cpp
    src/core/file_naming.h
    src/core/file_naming.cpp
    src/core/frame_marker.h
    src/core/frame_marker.cpp
    src/core/metrics.h
    src/core/metrics.cpp
    src/core/dac_calibration.h
    src/core/dac_calibration.cpp
    src/core/region_table.h
    src/core/region_table.cpp
    src/core/npz_io.h
    src/core/npz_io.cpp
    src/core/spot_detector.h
    src/core/spot_detector.cpp
    src/calibration/frame_capture.h
    src/calibration/frame_capture.cpp
    src/calibration/flatfield.h
    src/calibration/flatfield.cpp
    src/calibration/adb_deploy.h
    src/calibration/adb_deploy.cpp
    src/dac/dac_session.h
    src/dac/dac_session.cpp
    src/dac/dac_auto_calibrator.h
    src/dac/dac_auto_calibrator.cpp
    src/platform/device_control.h
    src/media/recording_types.h
    src/media/result_loader.cpp
    src/media/video_encoder.h
    src/media/video_encoder.cpp
    src/media/ffmpeg_decoder.h
    src/media/ffmpeg_decoder.cpp
    src/media/session_recorder.h
    src/media/session_recorder.cpp
    src/benchmark/benchmark_cli.h
    src/benchmark/benchmark_cli.cpp
)
target_include_directories(uv_core PUBLIC
    "${CMAKE_SOURCE_DIR}/src"
)
target_link_libraries(uv_core PUBLIC
    nlohmann_json::nlohmann_json
    miniz
    Qt6::Core
)
if(UV_ENABLE_OPENCV)
    target_link_libraries(uv_core PUBLIC opencv_core opencv_imgproc opencv_imgcodecs opencv_photo)
    target_compile_definitions(uv_core PUBLIC UV_HAS_OPENCV=1)
endif()
if(UV_ENABLE_FFMPEG)
    target_link_libraries(uv_core PUBLIC UV::FFmpeg)
    target_compile_definitions(uv_core PUBLIC UV_HAS_FFMPEG=1)
endif()
if(WIN32)
    target_sources(uv_core PRIVATE src/platform/win/win_ks_control.cpp)
    target_link_libraries(uv_core PUBLIC psapi setupapi cfgmgr32)
elseif(APPLE)
    target_sources(uv_core PRIVATE src/platform/macos/mac_iokit_control.mm)
    target_link_libraries(uv_core PUBLIC "-framework IOKit" "-framework CoreFoundation")
endif()

if(MSVC)
    target_compile_options(uv_core PRIVATE /utf-8 /W4)
else()
    target_compile_options(uv_core PRIVATE -Wall -Wextra)
endif()

# ---------------------------------------------------------------------------
# GUI Application
# ---------------------------------------------------------------------------
set(UV_APP_SOURCES
    src/main.cpp
    src/platform/hotplug_watcher.h
    src/platform/hotplug_watcher.cpp
    src/media/capture_pipeline.h
    src/media/capture_pipeline.cpp
    src/media/video_analysis_worker.h
    src/media/video_analysis_worker.cpp
    src/dac/dac_preview.h
    src/dac/dac_preview.cpp
    src/ui/theme.h
    src/ui/theme.cpp
    src/ui/rhi_video_widget.h
    src/ui/rhi_video_widget.cpp
    src/ui/rhi_defect_canvas.h
    src/ui/rhi_defect_canvas.cpp
    src/ui/flatfield_replay_dialog.h
    src/ui/flatfield_replay_dialog.cpp
    src/ui/dataset_analysis.h
    src/ui/dataset_analysis.cpp
    src/ui/calibration_deploy.h
    src/ui/calibration_deploy.cpp
    src/ui/dataset_panel.h
    src/ui/dataset_panel.cpp
    src/ui/usb_pu_control_widget.h
    src/ui/usb_pu_control_widget.cpp
    src/ui/dac_panel.h
    src/ui/dac_panel.cpp
    src/ui/results_dialog.h
    src/ui/results_dialog.cpp
    src/ui/main_window.h
    src/ui/main_window.cpp
    resources/theme.qrc
)

if(WIN32)
    configure_file(
        "${CMAKE_SOURCE_DIR}/cmake/app_version.rc.in"
        "${CMAKE_BINARY_DIR}/app_version.rc"
        @ONLY
    )
    list(APPEND UV_APP_SOURCES "${CMAKE_BINARY_DIR}/app_version.rc")
endif()

qt_add_executable(uv-imaging-tool
    WIN32
    MACOSX_BUNDLE
    ${UV_APP_SOURCES}
)

target_include_directories(uv-imaging-tool PRIVATE
    "${CMAKE_SOURCE_DIR}/src"
)

target_link_libraries(uv-imaging-tool PRIVATE
    uv_core
    qcustomplot
    Qt6::Core
    Qt6::Gui
    Qt6::GuiPrivate
    Qt6::Widgets
    Qt6::Multimedia
    Qt6::PrintSupport
    Qt6::Svg
)

if(WIN32)
    target_link_libraries(uv-imaging-tool PRIVATE setupapi cfgmgr32)
elseif(APPLE)
    target_link_libraries(uv-imaging-tool PRIVATE
        "-framework IOKit"
        "-framework CoreFoundation"
    )
endif()

if(MSVC)
    target_compile_options(uv-imaging-tool PRIVATE /utf-8 /W4)
else()
    target_compile_options(uv-imaging-tool PRIVATE -Wall -Wextra)
endif()

if(APPLE)
    set_target_properties(uv-imaging-tool PROPERTIES
        MACOSX_BUNDLE_BUNDLE_NAME "UV Imaging Tool"
        MACOSX_BUNDLE_GUI_IDENTIFIER "com.uvimaging.tool"
        MACOSX_BUNDLE_SHORT_VERSION_STRING "${PROJECT_VERSION}"
        MACOSX_BUNDLE_BUNDLE_VERSION "${PROJECT_VERSION}"
        MACOSX_BUNDLE_INFO_PLIST "${CMAKE_SOURCE_DIR}/cmake/Info.plist.in"
    )
endif()

# Compile GLSL 440 shaders offline to .qsb (SPIR-V + HLSL SM50 + MSL 1.2 + GLSL)
qt_add_shaders(uv-imaging-tool "uv_shaders"
    PREFIX "/shaders"
    BASE "shaders"
    GLSL "300es,330"
    HLSL "50"
    MSL "12"
    FILES
        shaders/video_preview.vert
        shaders/video_preview.frag
        shaders/defect_overlay.frag
)

uv_configure_packaging(uv-imaging-tool)

# ---------------------------------------------------------------------------
# Unit tests
# ---------------------------------------------------------------------------
if(UV_BUILD_TESTS)
    enable_testing()
    include(Catch)

    add_executable(uv_core_tests
        tests/cpp/test_config.cpp
        tests/cpp/test_core_algorithms.cpp
        tests/cpp/test_m1_media.cpp
        tests/cpp/test_m2_calibration.cpp
        tests/cpp/test_m3_dac.cpp
    )
    target_link_libraries(uv_core_tests PRIVATE
        uv_core
        Catch2::Catch2WithMain
    )
    if(MSVC)
        target_compile_options(uv_core_tests PRIVATE /utf-8 /W4)
    else()
        target_compile_options(uv_core_tests PRIVATE -Wall -Wextra)
    endif()

    catch_discover_tests(uv_core_tests)

    add_executable(uv_golden_tool
        tests/cpp/golden_tool.cpp
    )
    target_link_libraries(uv_golden_tool PRIVATE uv_core)
    if(MSVC)
        target_compile_options(uv_golden_tool PRIVATE /utf-8 /W4)
    else()
        target_compile_options(uv_golden_tool PRIVATE -Wall -Wextra)
    endif()
endif()
