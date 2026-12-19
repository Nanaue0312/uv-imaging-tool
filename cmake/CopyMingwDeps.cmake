# Recursively resolve and copy non-system DLLs from SYS_BIN_DIR into DEST_DIR
# using llvm-objdump -p (works reliably for MSYS2 CLANG64 / LLVM binaries).
# Seed the BFS queue with both TARGET_EXE and any deployed Qt plugin DLLs under DEST_DIR.

set(_queue "${TARGET_EXE}")
file(GLOB_RECURSE _plugin_dlls "${DEST_DIR}/*/*.dll")
list(APPEND _queue ${_plugin_dlls})
set(_visited "")

while(_queue)
    list(POP_FRONT _queue _current)
    get_filename_component(_cur_name "${_current}" NAME)
    string(TOLOWER "${_cur_name}" _cur_lower)
    if(_cur_lower IN_LIST _visited)
        continue()
    endif()
    list(APPEND _visited "${_cur_lower}")

    execute_process(
        COMMAND "${OBJDUMP}" -p "${_current}"
        OUTPUT_VARIABLE _out
        ERROR_QUIET
    )
    string(REGEX MATCHALL "DLL Name: [^\r\n]+" _matches "${_out}")
    foreach(_m ${_matches})
        string(REGEX REPLACE "^DLL Name: [ \t]*" "" _dll "${_m}")
        string(STRIP "${_dll}" _dll)
        string(TOLOWER "${_dll}" _dll_lower)
        if(_dll_lower IN_LIST _visited)
            continue()
        endif()
        if(EXISTS "${SYS_BIN_DIR}/${_dll}")
            if(NOT EXISTS "${DEST_DIR}/${_dll}")
                file(COPY_FILE "${SYS_BIN_DIR}/${_dll}" "${DEST_DIR}/${_dll}")
            endif()
            list(APPEND _queue "${SYS_BIN_DIR}/${_dll}")
        endif()
    endforeach()
endwhile()
