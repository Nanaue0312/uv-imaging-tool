# Packaging helper: deploy Qt runtime and FFmpeg DLLs into build/dist bundle

function(uv_configure_packaging target_name)
    if(WIN32)
        get_target_property(_qmake_exe Qt6::qmake IMPORTED_LOCATION)
        get_filename_component(_qt_bin_dir "${_qmake_exe}" DIRECTORY)
        find_program(WINDEPLOYQT_EXECUTABLE
            NAMES windeployqt-qt6 windeployqt6 windeployqt
            HINTS "${_qt_bin_dir}"
        )

        if(WINDEPLOYQT_EXECUTABLE)
            add_custom_target(deploy_windows
                COMMAND ${CMAKE_COMMAND} -E make_directory "${CMAKE_BINARY_DIR}/dist"
                COMMAND ${CMAKE_COMMAND} -E copy "$<TARGET_FILE:${target_name}>" "${CMAKE_BINARY_DIR}/dist/"
                COMMAND "${WINDEPLOYQT_EXECUTABLE}"
                    --no-translations
                    --no-opengl-sw
                    --no-system-d3d-compiler
                    --dir "${CMAKE_BINARY_DIR}/dist"
                    "${CMAKE_BINARY_DIR}/dist/$<TARGET_FILE_NAME:${target_name}>"
                DEPENDS ${target_name}
                COMMENT "Deploying Windows Qt6 runtime to ${CMAKE_BINARY_DIR}/dist"
            )
            if(MINGW)
                # Copy only the direct runtime DLLs required by target_name from MSYS2 clang64/bin
                find_program(_llvm_objdump NAMES llvm-objdump objdump HINTS "${_qt_bin_dir}")
                if(_llvm_objdump)
                    add_custom_command(TARGET deploy_windows POST_BUILD
                        COMMAND ${CMAKE_COMMAND}
                            -DTARGET_EXE="${CMAKE_BINARY_DIR}/dist/$<TARGET_FILE_NAME:${target_name}>"
                            -DDEST_DIR="${CMAKE_BINARY_DIR}/dist"
                            -DSYS_BIN_DIR="${_qt_bin_dir}"
                            -DOBJDUMP="${_llvm_objdump}"
                            -P "${CMAKE_SOURCE_DIR}/cmake/CopyMingwDeps.cmake"
                        COMMENT "Copying required MSYS2 CLANG64 runtime DLLs to ${CMAKE_BINARY_DIR}/dist"
                    )
                endif()
            elseif(UV_ENABLE_FFMPEG AND EXISTS "${UV_FFMPEG_BIN_DIR}")
                add_custom_command(TARGET deploy_windows POST_BUILD
                    COMMAND ${CMAKE_COMMAND} -E copy_directory
                        "${UV_FFMPEG_BIN_DIR}"
                        "${CMAKE_BINARY_DIR}/dist"
                    COMMENT "Copying FFmpeg runtime DLLs to ${CMAKE_BINARY_DIR}/dist"
                )
            endif()
        endif()
    elseif(APPLE)
        get_target_property(_qmake_exe Qt6::qmake IMPORTED_LOCATION)
        get_filename_component(_qt_bin_dir "${_qmake_exe}" DIRECTORY)
        find_program(MACDEPLOYQT_EXECUTABLE macdeployqt HINTS "${_qt_bin_dir}")

        if(MACDEPLOYQT_EXECUTABLE)
            add_custom_target(deploy_macos
                COMMAND "${MACDEPLOYQT_EXECUTABLE}"
                    "$<TARGET_BUNDLE_DIR:${target_name}>"
                    -always-overwrite
                COMMAND bash "${CMAKE_SOURCE_DIR}/scripts/package_macos_bundle.sh"
                    "$<TARGET_BUNDLE_DIR:${target_name}>"
                DEPENDS ${target_name}
                COMMENT "Deploying macOS Qt6 frameworks, bundling dylibs, and signing .app bundle"
            )
        endif()
    endif()
endfunction()
