cmake_minimum_required(VERSION 3.16)
project(gpu-reverb-win C)

set(CMAKE_C_STANDARD 11)

# WASAPI front-end
add_executable(fft_wasapi fft_wasapi.c wasapi.c)
target_compile_definitions(fft_wasapi PRIVATE _WIN32_WINNT=0x0601)
target_link_libraries(fft_wasapi PRIVATE ole32 uuid)

# Vulkan engine (same sources as Linux)
add_executable(fft_stream ../fft_stream.c)
find_package(Vulkan REQUIRED)
target_link_libraries(fft_stream PRIVATE Vulkan::Vulkan)
