cmake_minimum_required(VERSION 3.24)
project(nuke-hevc-reader LANGUAGES CXX)

if(NOT WIN32 OR NOT MSVC OR NOT CMAKE_SIZEOF_VOID_P EQUAL 8)
    message(FATAL_ERROR "nuke-hevc-reader requires the Windows x64 Nuke NDK and MSVC")
endif()

find_package(Nuke CONFIG REQUIRED)
get_filename_component(nuke_root "${Nuke_DIR}" DIRECTORY)
set(nuke_plugins "${nuke_root}/plugins")

function(read_version_macro macro output)
    foreach(header IN LISTS ARGN)
        if(EXISTS "${header}")
            file(STRINGS "${header}" definition REGEX "^#[ \t]*define[ \t]+${macro}[ \t]+[0-9]+")
            if(definition MATCHES "${macro}[ \t]+([0-9]+)")
                set("${output}" "${CMAKE_MATCH_1}" PARENT_SCOPE)
                return()
            endif()
        endif()
    endforeach()
    message(FATAL_ERROR "Cannot read ${macro} from ${ARGN}")
endfunction()

set(nuke_version_header "${nuke_root}/include/DDImage/ddImageVersionNumbers.h")
read_version_macro(kDDImageVersionMajorNum nuke_major "${nuke_version_header}")
read_version_macro(kDDImageVersionMinorNum nuke_minor "${nuke_version_header}")
set(nuke_branch "${nuke_major}.${nuke_minor}")

# Use the DLLs imported by the selected Nuke's MOV reader. Their names
# differ between installations, even with the same FFmpeg ABI.
execute_process(COMMAND "${CMAKE_LINKER}" /DUMP /DEPENDENTS "${nuke_plugins}/movReader.dll"
    OUTPUT_VARIABLE mov_dependencies
    ERROR_VARIABLE mov_dependencies_error
    RESULT_VARIABLE dependency_status)
if(NOT dependency_status STREQUAL "0")
    message(FATAL_ERROR "Cannot inspect the Nuke MOV reader: ${mov_dependencies}\n${mov_dependencies_error}")
endif()
foreach(component IN ITEMS avformat avcodec avutil swscale)
    if(NOT mov_dependencies MATCHES "[\r\n][ \t]+(${component}[^ \t\r\n]*-([0-9]+))\\.dll[ \t]*[\r\n]")
        message(FATAL_ERROR "No ${component} DLL import found in ${nuke_plugins}/movReader.dll")
    endif()
    set("${component}_dll" "${CMAKE_MATCH_1}")
    set("${component}_major" "${CMAKE_MATCH_2}")
endforeach()
message(STATUS "Nuke ${nuke_branch} FFmpeg: ${avformat_dll}, ${avcodec_dll}, ${avutil_dll}, ${swscale_dll}")

# Use the public headers for the target FFmpeg ABI. Only the headers are
# needed from the source tree, so neither configure nor build FFmpeg.
set(NUKEHEVC_FFMPEG_HEADERS "" CACHE PATH "Optional FFmpeg source or include directory for this Nuke SDK")
if(NUKEHEVC_FFMPEG_HEADERS)
    set(ffmpeg_headers_dir "${NUKEHEVC_FFMPEG_HEADERS}")
else()
    if(avformat_major EQUAL 60 AND avcodec_major EQUAL 60 AND avutil_major EQUAL 58 AND swscale_major EQUAL 7)
        set(ffmpeg_version 6.1.1)
        set(ffmpeg_sha256 8684f4b00f94b85461884c3719382f1261f0d9eb3d59640a1f4ac0873616f968)
    elseif(avformat_major EQUAL 58 AND avcodec_major EQUAL 58 AND avutil_major EQUAL 56 AND swscale_major EQUAL 5)
        set(ffmpeg_version 4.2)
        set(ffmpeg_sha256 023f10831a97ad93d798f53a3640e55cd564abfeba807ecbe8524dac4fedecd5)
    else()
        message(FATAL_ERROR "Set NUKEHEVC_FFMPEG_HEADERS to the headers matching the FFmpeg ABI listed above")
    endif()
    include(FetchContent)
    FetchContent_Declare(ffmpeg_headers
        URL https://ffmpeg.org/releases/ffmpeg-${ffmpeg_version}.tar.xz
        URL_HASH SHA256=${ffmpeg_sha256}
        DOWNLOAD_EXTRACT_TIMESTAMP TRUE)
    FetchContent_MakeAvailable(ffmpeg_headers)
    set(ffmpeg_headers_dir "${ffmpeg_headers_SOURCE_DIR}")
endif()

foreach(component IN ITEMS avformat avcodec avutil swscale)
    set(component_headers "${ffmpeg_headers_dir}/lib${component}")
    string(TOUPPER "LIB${component}_VERSION_MAJOR" macro)
    read_version_macro("${macro}" header_major "${component_headers}/version.h" "${component_headers}/version_major.h")
    if(NOT header_major EQUAL ${component}_major)
        message(FATAL_ERROR "${component_headers} has ABI ${header_major}, but ${${component}_dll}.dll requires ABI ${${component}_major}")
    endif()
endforeach()

file(CONFIGURE OUTPUT "${CMAKE_CURRENT_BINARY_DIR}/include/libavutil/avconfig.h" CONTENT [=[
#ifndef AVUTIL_AVCONFIG_H
#define AVUTIL_AVCONFIG_H
#define AV_HAVE_BIGENDIAN 0
#define AV_HAVE_FAST_UNALIGNED 1
#endif
]=])

if(nuke_major EQUAL 16)
    set(hevc_target hevcConverter)
    set(converter_color_functions av_color_space_name av_color_transfer_name)
    add_executable(hevcConverter src/HevcConverter.cpp)
    target_compile_features(hevcConverter PRIVATE cxx_std_17)
    set_target_properties(hevcConverter PROPERTIES
        RUNTIME_OUTPUT_DIRECTORY "${PROJECT_SOURCE_DIR}/plugins/${nuke_branch}/$<0:>")
else()
    set(hevc_target hevcReader)
    add_nuke_plugin(hevcReader src/HevcReader.cpp)
    set_target_properties(hevcReader PROPERTIES
        LIBRARY_OUTPUT_DIRECTORY "${PROJECT_SOURCE_DIR}/plugins/${nuke_branch}/$<0:>")
endif()
target_include_directories(${hevc_target} PRIVATE
    "${CMAKE_CURRENT_BINARY_DIR}/include" "${ffmpeg_headers_dir}")

# Nuke ships the FFmpeg DLLs without MSVC import libraries. Generate an
# import library for each DLL from the public functions the reader uses.
function(link_foundry_ffmpeg dll)
    set(dll_path "${nuke_plugins}/${dll}.dll")
    if(NOT EXISTS "${dll_path}")
        message(FATAL_ERROR "Missing FFmpeg library in this Nuke installation: ${dll_path}")
    endif()
    set(definition "${CMAKE_CURRENT_BINARY_DIR}/${dll}.def")
    set(import_library "${CMAKE_CURRENT_BINARY_DIR}/${dll}.lib")
    string(JOIN "\n    " exports ${ARGN})
    file(CONFIGURE OUTPUT "${definition}" CONTENT "LIBRARY @dll@.dll\nEXPORTS\n    @exports@\n" @ONLY)
    add_custom_command(OUTPUT "${import_library}"
        COMMAND "${CMAKE_AR}" /NOLOGO /MACHINE:X64 "/DEF:${definition}" "/OUT:${import_library}"
        DEPENDS "${definition}" "${dll_path}"
        VERBATIM)
    target_sources(${hevc_target} PRIVATE "${import_library}")
    target_link_libraries(${hevc_target} PRIVATE "${import_library}")
endfunction()

link_foundry_ffmpeg("${avformat_dll}"
    av_find_best_stream av_find_input_format av_guess_frame_rate av_read_frame
    avformat_close_input avformat_find_stream_info avformat_open_input
    avformat_alloc_output_context2 avformat_free_context avformat_new_stream
    avformat_write_header av_interleaved_write_frame av_write_trailer avio_open avio_closep
    av_stream_get_side_data av_stream_new_side_data)
link_foundry_ffmpeg("${avcodec_dll}"
    av_packet_alloc av_packet_free av_packet_unref avcodec_alloc_context3
    avcodec_find_decoder avcodec_free_context avcodec_get_name avcodec_open2
    avcodec_parameters_to_context avcodec_receive_frame avcodec_send_packet
    avcodec_find_encoder_by_name avcodec_parameters_from_context avcodec_send_frame
    avcodec_receive_packet av_packet_rescale_ts)
link_foundry_ffmpeg("${avutil_dll}"
    av_frame_alloc av_frame_free av_frame_get_buffer av_get_pix_fmt av_pix_fmt_desc_get av_strerror
    av_frame_make_writable av_dict_set av_dict_get av_opt_set av_rescale_q av_log_set_level
    ${converter_color_functions})
link_foundry_ffmpeg("${swscale_dll}"
    sws_freeContext sws_getCoefficients sws_getContext sws_scale sws_setColorspaceDetails)
