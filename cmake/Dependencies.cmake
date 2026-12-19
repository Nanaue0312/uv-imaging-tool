# CMake dependency management without vcpkg:
# - FetchContent source builds: nlohmann_json, miniz, Catch2, trimmed OpenCV
# - FetchContent prebuilt dev archive (Windows) or Homebrew/FFMPEG_ROOT (macOS): FFmpeg

include(FetchContent)

set(FETCHCONTENT_UPDATES_DISCONNECTED ON CACHE BOOL "Avoid re-fetching dependencies on reconfigure")

# ---------------------------------------------------------------------------
# 1. nlohmann/json (prefer system/MSYS2 package, fallback to FetchContent)
# ---------------------------------------------------------------------------
find_package(nlohmann_json 3.11 QUIET)
if(NOT nlohmann_json_FOUND)
    FetchContent_Declare(
        nlohmann_json
        GIT_REPOSITORY https://github.com/nlohmann/json.git
        GIT_TAG v3.11.3
        GIT_SHALLOW TRUE
    )
    set(JSON_BuildTests OFF CACHE BOOL "" FORCE)
    set(JSON_Install OFF CACHE BOOL "" FORCE)
    FetchContent_MakeAvailable(nlohmann_json)
endif()

# ---------------------------------------------------------------------------
# 2. miniz (ZIP / zlib inflate-deflate for .npz and dac-lut.zip)
# ---------------------------------------------------------------------------
FetchContent_Declare(
    miniz
    GIT_REPOSITORY https://github.com/richgel999/miniz.git
    GIT_TAG 3.0.2
    GIT_SHALLOW TRUE
)
set(BUILD_EXAMPLES OFF CACHE BOOL "" FORCE)
set(BUILD_TESTS OFF CACHE BOOL "" FORCE)
set(INSTALL_PROJECT OFF CACHE BOOL "" FORCE)
set(AMALGAMATE_SOURCES OFF CACHE BOOL "" FORCE)
FetchContent_MakeAvailable(miniz)

# ---------------------------------------------------------------------------
# 3. Catch2 (prefer system/MSYS2 package, fallback to FetchContent)
# ---------------------------------------------------------------------------
if(UV_BUILD_TESTS)
    find_package(Catch2 3 QUIET)
    if(NOT Catch2_FOUND)
        FetchContent_Declare(
            Catch2
            GIT_REPOSITORY https://github.com/catchorg/Catch2.git
            GIT_TAG v3.8.1
            GIT_SHALLOW TRUE
        )
        FetchContent_MakeAvailable(Catch2)
        # Work around MSVC 19.44 /O2 ICE in Catch2 catch_commandline.cpp
        if(MSVC AND TARGET Catch2)
            target_compile_options(Catch2 PRIVATE $<$<CONFIG:Release>:/Od>)
        endif()
    endif()
endif()

# ---------------------------------------------------------------------------
# 4. OpenCV (trimmed: core, imgproc, imgcodecs, photo; NO FFmpeg, NO HighGUI)
# ---------------------------------------------------------------------------
if(UV_ENABLE_OPENCV)
    find_package(OpenCV QUIET COMPONENTS core imgproc imgcodecs photo)
    if(NOT OpenCV_FOUND)
        FetchContent_Declare(
            opencv
            GIT_REPOSITORY https://github.com/opencv/opencv.git
            GIT_TAG 4.10.0
            GIT_SHALLOW TRUE
        )
        set(BUILD_LIST "core,imgproc,imgcodecs,photo" CACHE STRING "" FORCE)
        set(BUILD_SHARED_LIBS OFF CACHE BOOL "" FORCE)
        set(BUILD_TESTS OFF CACHE BOOL "" FORCE)
        set(BUILD_PERF_TESTS OFF CACHE BOOL "" FORCE)
        set(BUILD_EXAMPLES OFF CACHE BOOL "" FORCE)
        set(BUILD_DOCS OFF CACHE BOOL "" FORCE)
        set(BUILD_opencv_apps OFF CACHE BOOL "" FORCE)
        set(BUILD_opencv_java OFF CACHE BOOL "" FORCE)
        set(BUILD_opencv_python2 OFF CACHE BOOL "" FORCE)
        set(BUILD_opencv_python3 OFF CACHE BOOL "" FORCE)
        set(BUILD_opencv_highgui OFF CACHE BOOL "" FORCE)
        set(BUILD_opencv_videoio OFF CACHE BOOL "" FORCE)
        set(WITH_FFMPEG OFF CACHE BOOL "" FORCE)
        set(WITH_GSTREAMER OFF CACHE BOOL "" FORCE)
        set(WITH_QT OFF CACHE BOOL "" FORCE)
        set(WITH_GTK OFF CACHE BOOL "" FORCE)
        set(WITH_WIN32UI OFF CACHE BOOL "" FORCE)
        set(WITH_MSMF OFF CACHE BOOL "" FORCE)
        set(WITH_DSHOW OFF CACHE BOOL "" FORCE)
        set(WITH_AVFOUNDATION OFF CACHE BOOL "" FORCE)
        set(WITH_OBSENSOR OFF CACHE BOOL "" FORCE)
        set(WITH_1394 OFF CACHE BOOL "" FORCE)
        set(WITH_V4L OFF CACHE BOOL "" FORCE)
        set(WITH_GPHOTO2 OFF CACHE BOOL "" FORCE)
        set(WITH_ARAVIS OFF CACHE BOOL "" FORCE)
        set(WITH_UEYE OFF CACHE BOOL "" FORCE)
        set(WITH_OPENCL OFF CACHE BOOL "" FORCE)
        set(WITH_IPP OFF CACHE BOOL "" FORCE)
        set(WITH_ITT OFF CACHE BOOL "" FORCE)
        set(WITH_PROTOBUF OFF CACHE BOOL "" FORCE)
        set(WITH_ADE OFF CACHE BOOL "" FORCE)
        set(WITH_JASPER OFF CACHE BOOL "" FORCE)
        set(WITH_OPENJPEG OFF CACHE BOOL "" FORCE)
        set(WITH_WEBP OFF CACHE BOOL "" FORCE)
        set(WITH_OPENEXR OFF CACHE BOOL "" FORCE)
        set(WITH_TIFF ON CACHE BOOL "" FORCE)
        set(WITH_PNG ON CACHE BOOL "" FORCE)
        set(WITH_JPEG ON CACHE BOOL "" FORCE)
        set(BUILD_ZLIB ON CACHE BOOL "" FORCE)
        set(BUILD_PNG ON CACHE BOOL "" FORCE)
        set(BUILD_JPEG ON CACHE BOOL "" FORCE)
        set(BUILD_TIFF ON CACHE BOOL "" FORCE)
        set(OPENCV_ENABLE_NONFREE OFF CACHE BOOL "" FORCE)
        FetchContent_MakeAvailable(opencv)

        # OpenCV's subproject targets don't attach INTERFACE_INCLUDE_DIRECTORIES for
        # sibling modules in FetchContent builds; expose generated + module headers via BUILD_INTERFACE
        # so OpenCV's own install(EXPORT) validation remains clean.
        # Note: OpenCV generates opencv2/opencv_modules.hpp into CMAKE_BINARY_DIR (or OPENCV_CONFIG_FILE_INCLUDE_DIR).
        foreach(_ocv_mod core imgproc imgcodecs photo)
            if(TARGET opencv_${_ocv_mod})
                target_include_directories(opencv_${_ocv_mod} INTERFACE
                    "$<BUILD_INTERFACE:${CMAKE_BINARY_DIR}>"
                    "$<BUILD_INTERFACE:${opencv_BINARY_DIR}>"
                    "$<BUILD_INTERFACE:${opencv_SOURCE_DIR}/include>"
                    "$<BUILD_INTERFACE:${opencv_SOURCE_DIR}/modules/${_ocv_mod}/include>"
                )
            endif()
        endforeach()
    endif()
endif()

# ---------------------------------------------------------------------------
# 5. FFmpeg C libraries (in-process libavformat/libavcodec/libavutil/libswscale/libavfilter)
# ---------------------------------------------------------------------------
function(uv_setup_ffmpeg)
    if(NOT UV_ENABLE_FFMPEG)
        return()
    endif()

    set(_ffmpeg_root "${UV_FFMPEG_ROOT}")
    if(WIN32 AND MINGW AND NOT _ffmpeg_root)
        # Prefer MSYS2 CLANG64 FFmpeg matching the LLVM/Clang64 toolchain
        get_filename_component(_cc_bin "${CMAKE_CXX_COMPILER}" DIRECTORY)
        get_filename_component(_clang64_prefix "${_cc_bin}" DIRECTORY)
        if(EXISTS "${_clang64_prefix}/include/libavcodec/avcodec.h")
            set(_ffmpeg_root "${_clang64_prefix}")
        endif()
    endif()
    if(WIN32 AND NOT _ffmpeg_root)
        FetchContent_Declare(
            ffmpeg_win64
            URL "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-n8.1-latest-win64-gpl-shared-8.1.zip"
            DOWNLOAD_EXTRACT_TIMESTAMP TRUE
        )
        FetchContent_GetProperties(ffmpeg_win64)
        if(NOT ffmpeg_win64_POPULATED)
            message(STATUS "Downloading prebuilt Win64 FFmpeg dev package...")
            FetchContent_Populate(ffmpeg_win64)
        endif()
        set(_ffmpeg_root "${ffmpeg_win64_SOURCE_DIR}")
    elseif(APPLE AND NOT _ffmpeg_root)
        # Prefer Homebrew FFmpeg on Apple Silicon / Intel macOS
        foreach(_brew_prefix "/opt/homebrew/opt/ffmpeg" "/opt/homebrew" "/usr/local/opt/ffmpeg" "/usr/local")
            if(EXISTS "${_brew_prefix}/include/libavcodec/avcodec.h")
                set(_ffmpeg_root "${_brew_prefix}")
                break()
            endif()
        endforeach()
    endif()

    if(NOT _ffmpeg_root OR NOT EXISTS "${_ffmpeg_root}/include/libavcodec/avcodec.h")
        message(FATAL_ERROR
            "FFmpeg development headers not found. "
            "On macOS run 'brew install ffmpeg' or pass -DUV_FFMPEG_ROOT=<path>. "
            "On Windows ensure network access or pass -DUV_FFMPEG_ROOT=<path>.")
    endif()

    set(_ffmpeg_libs avformat avcodec avfilter avutil swscale swresample)
    add_library(UV::FFmpeg INTERFACE IMPORTED GLOBAL)
    target_include_directories(UV::FFmpeg INTERFACE "${_ffmpeg_root}/include")

    set(_linked_libs "")
    foreach(_lib ${_ffmpeg_libs})
        find_library(_found_${_lib}
            NAMES ${_lib}
            PATHS "${_ffmpeg_root}/lib"
            NO_DEFAULT_PATH
            REQUIRED
        )
        list(APPEND _linked_libs "${_found_${_lib}}")
    endforeach()
    target_link_libraries(UV::FFmpeg INTERFACE ${_linked_libs})

    set(UV_FFMPEG_BIN_DIR "${_ffmpeg_root}/bin" CACHE PATH "FFmpeg runtime DLL directory" FORCE)
    message(STATUS "Configured FFmpeg from ${_ffmpeg_root}")
endfunction()

uv_setup_ffmpeg()

# ---------------------------------------------------------------------------
# 6. QCustomPlot 2.1.1 (interactive line charts for ResultsDialog & DAC curve)
# ---------------------------------------------------------------------------
FetchContent_Declare(
    qcustomplot_src
    URL "https://www.qcustomplot.com/release/2.1.1/QCustomPlot-source.tar.gz"
    DOWNLOAD_EXTRACT_TIMESTAMP TRUE
)
FetchContent_GetProperties(qcustomplot_src)
if(NOT qcustomplot_src_POPULATED)
    message(STATUS "Downloading QCustomPlot 2.1.1 source archive...")
    FetchContent_Populate(qcustomplot_src)
endif()

set(_qcp_dir "${qcustomplot_src_SOURCE_DIR}")
if(EXISTS "${qcustomplot_src_SOURCE_DIR}/qcustomplot-source/qcustomplot.h")
    set(_qcp_dir "${qcustomplot_src_SOURCE_DIR}/qcustomplot-source")
endif()

add_library(qcustomplot STATIC
    "${_qcp_dir}/qcustomplot.h"
    "${_qcp_dir}/qcustomplot.cpp"
)
set_target_properties(qcustomplot PROPERTIES AUTOMOC ON)
target_include_directories(qcustomplot SYSTEM PUBLIC "${_qcp_dir}")
target_link_libraries(qcustomplot PUBLIC
    Qt6::Core
    Qt6::Gui
    Qt6::Widgets
    Qt6::PrintSupport
)
if(MSVC)
    target_compile_options(qcustomplot PRIVATE /W0 /utf-8)
else()
    target_compile_options(qcustomplot PRIVATE -w)
endif()
