cmake_minimum_required(VERSION 3.20)
project(localsr-media LANGUAGES CXX)

# localsr-media.exe: LocalSR's bridge to the codecs of Windows (Media Foundation).
# Built with MSVC on Windows and cross-built with mingw-w64 elsewhere; see
# scripts/build_windows_media_helper.py.

if(NOT WIN32)
    message(FATAL_ERROR "packaging/windows/media-helper targets Windows (Media Foundation) only.")
endif()

# The static C runtime: the helper sits beside the worker, outside the folder that
# holds the worker's own runtime DLLs, so it must not need them.
set(CMAKE_MSVC_RUNTIME_LIBRARY "MultiThreaded$<$<CONFIG:Debug>:Debug>")

add_executable(localsr-media src/main.cpp)
target_compile_features(localsr-media PRIVATE cxx_std_17)
target_compile_definitions(localsr-media PRIVATE
    UNICODE _UNICODE WIN32_LEAN_AND_MEAN NOMINMAX _WIN32_WINNT=0x0A00 WINVER=0x0A00)

if(MSVC)
    target_compile_options(localsr-media PRIVATE /W4 /EHsc /utf-8 /permissive-)
else()
    target_compile_options(localsr-media PRIVATE -Wall -Wextra)
    target_link_options(localsr-media PRIVATE -municode -static -s)
endif()

# Only Windows system libraries. Media Foundation (mfplat.dll, mfreadwrite.dll) is
# loaded at run time, so a PC without it can still start the helper and report the
# reason; mfuuid and uuid are static GUID tables, not DLLs. No codec code is linked.
target_link_libraries(localsr-media PRIVATE
    d3d11
    dxgi
    ole32
    oleaut32
    uuid
    mfuuid
)
