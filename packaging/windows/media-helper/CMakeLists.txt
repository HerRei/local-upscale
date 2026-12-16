cmake_minimum_required(VERSION 3.20)
project(localsr-media LANGUAGES CXX)

if(NOT WIN32)
    message(FATAL_ERROR "packaging/windows/media-helper targets Windows (Media Foundation) only.")
endif()

add_executable(localsr-media src/main.cpp)
target_compile_features(localsr-media PRIVATE cxx_std_17)
target_compile_definitions(localsr-media PRIVATE UNICODE _UNICODE WIN32_LEAN_AND_MEAN NOMINMAX)

if(MSVC)
    target_compile_options(localsr-media PRIVATE /W4 /EHsc /utf-8)
else()
    target_compile_options(localsr-media PRIVATE -Wall -Wextra)
endif()

# Links ONLY standard Windows SDK system libraries (Media Foundation + D3D11/DXGI).
# No third-party codec code is bundled or linked.
target_link_libraries(localsr-media PRIVATE
    mfplat
    mfreadwrite
    mfuuid
    mf
    d3d11
    dxgi
    ole32
    shlwapi
    wmcodecdspuuid
)
