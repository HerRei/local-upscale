// localsr-media (Windows): LocalSR's bridge to the codecs that ship with Windows
// (Media Foundation + vendor hardware MFTs for Intel Quick Sync, NVIDIA NVENC/NVDEC,
// AMD VCN/AMF, and Qualcomm Snapdragon).
//
// Protocol: localsr-media/1 (identical to packaging/macos/media-helper/main.swift)
//
//   localsr-media.exe version
//   localsr-media.exe probe <file>
//   localsr-media.exe canencode [--codec h264|hevc] [--width N --height N] [--fps F]
//   localsr-media.exe decode <file> [--audio out.wav] [--max-frames N] [--no-video] [--no-audio]
//   localsr-media.exe encode --output out.mp4 --codec h264|hevc [--container mp4|mov]
//                            [--quality 0..1] [--bitrate N] [--hdr HLG|PQ]
//                            [--audio in.wav] [--aac-bitrate N] [--no-reordering] < frames
//
// Frame stream (both directions, binary stdin/stdout via _O_BINARY):
//   1. One UTF-8 JSON header line terminated by '\n'.
//   2. Repeated 16-byte little-endian frame header (int64 pts, int32 duration, uint32 length)
//      followed by `length` bytes of tightly packed nv12 (8-bit) or p010le (10-bit) planes.

#include <windows.h>
#include <codecapi.h>
#include <d3d11.h>
#include <dxgi.h>
#include <fcntl.h>
#include <io.h>
#include <mfapi.h>
#include <mferror.h>
#include <mfidl.h>
#include <mfreadwrite.h>
#include <shlwapi.h>
#include <wrl/client.h>

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iostream>
#include <map>
#include <sstream>
#include <stdexcept>
#include <string>
#include <vector>

using Microsoft::WRL::ComPtr;

namespace {

constexpr int kHelperVersion = 2;
constexpr const char* kStreamTag = "localsr-media/1";
constexpr int64_t kMfUnitsPerSecond = 10'000'000LL;  // 100-nanosecond ticks

struct HelperError : std::runtime_error {
    using std::runtime_error::runtime_error;
};

std::string hr_hex(HRESULT hr) {
    char buf[32];
    std::snprintf(buf, sizeof(buf), "0x%08X", static_cast<unsigned int>(hr));
    return std::string(buf);
}

void check_hr(HRESULT hr, const std::string& context) {
    if (FAILED(hr)) {
        throw HelperError(context + " failed (HRESULT " + hr_hex(hr) + ")");
    }
}

std::wstring utf8_to_wide(const std::string& input) {
    if (input.empty()) return L"";
    int needed = MultiByteToWideChar(CP_UTF8, 0, input.c_str(), static_cast<int>(input.size()), nullptr, 0);
    if (needed <= 0) throw HelperError("invalid UTF-8 argument");
    std::wstring out(static_cast<size_t>(needed), L'\0');
    MultiByteToWideChar(CP_UTF8, 0, input.c_str(), static_cast<int>(input.size()), out.data(), needed);
    return out;
}

std::string wide_to_utf8(const std::wstring& input) {
    if (input.empty()) return "";
    int needed = WideCharToMultiByte(CP_UTF8, 0, input.c_str(), static_cast<int>(input.size()), nullptr, 0, nullptr, nullptr);
    if (needed <= 0) return "";
    std::string out(static_cast<size_t>(needed), '\0');
    WideCharToMultiByte(CP_UTF8, 0, input.c_str(), static_cast<int>(input.size()), out.data(), needed, nullptr, nullptr);
    return out;
}

std::string json_escape(const std::string& s) {
    std::string out;
    out.reserve(s.size() + 8);
    for (unsigned char c : s) {
        switch (c) {
            case '\"': out += "\\\""; break;
            case '\\': out += "\\\\"; break;
            case '\b': out += "\\b"; break;
            case '\f': out += "\\f"; break;
            case '\n': out += "\\n"; break;
            case '\r': out += "\\r"; break;
            case '\t': out += "\\t"; break;
            default:
                if (c < 0x20) {
                    char buf[8];
                    std::snprintf(buf, sizeof(buf), "\\u%04x", c);
                    out += buf;
                } else {
                    out.push_back(static_cast<char>(c));
                }
        }
    }
    return out;
}

void write_all_stdout(const void* data, size_t count) {
    const auto* ptr = static_cast<const uint8_t*>(data);
    size_t written = 0;
    while (written < count) {
        int chunk = static_cast<int>(std::min<size_t>(count - written, 1u << 20));
        int rc = _write(_fileno(stdout), ptr + written, chunk);
        if (rc <= 0) throw HelperError("stdout write failed");
        written += static_cast<size_t>(rc);
    }
}

size_t read_exact_stdin(void* data, size_t count) {
    auto* ptr = static_cast<uint8_t*>(data);
    size_t total = 0;
    while (total < count) {
        int chunk = static_cast<int>(std::min<size_t>(count - total, 1u << 20));
        int rc = _read(_fileno(stdin), ptr + total, chunk);
        if (rc < 0) throw HelperError("stdin read failed");
        if (rc == 0) break;
        total += static_cast<size_t>(rc);
    }
    return total;
}

std::string read_line_stdin() {
    std::string line;
    char ch = 0;
    while (true) {
        size_t got = read_exact_stdin(&ch, 1);
        if (got == 0 || ch == '\n') break;
        if (ch != '\r') line.push_back(ch);
        if (line.size() > 65536) throw HelperError("stream header exceeds 64 KiB");
    }
    return line;
}

struct FrameHeader {
    int64_t pts = 0;
    int32_t duration = 0;
    uint32_t length = 0;
};
static_assert(sizeof(FrameHeader) == 16, "localsr-media/1 frame header must be 16 bytes");

struct Arguments {
    std::vector<std::string> positional;
    std::map<std::string, std::string> options;
    std::map<std::string, std::vector<std::string>> multi_options;
    std::map<std::string, bool> flags;

    static Arguments parse(int argc, char** argv, int start_index) {
        Arguments args;
        for (int i = start_index; i < argc; ++i) {
            std::string tok = argv[i];
            if (tok.rfind("--", 0) == 0) {
                std::string name = tok.substr(2);
                if (name == "no-video" || name == "no-audio" || name == "no-reordering") {
                    args.flags[name] = true;
                } else if (i + 1 < argc) {
                    std::string value = argv[++i];
                    args.options[name] = value;
                    args.multi_options[name].push_back(value);
                } else {
                    throw HelperError("missing value for --" + name);
                }
            } else {
                args.positional.push_back(tok);
            }
        }
        return args;
    }

    int opt_int(const std::string& name, int fallback) const {
        auto it = options.find(name);
        return it == options.end() ? fallback : std::stoi(it->second);
    }

    double opt_double(const std::string& name, double fallback) const {
        auto it = options.find(name);
        return it == options.end() ? fallback : std::stod(it->second);
    }

    std::string opt_str(const std::string& name, const std::string& fallback = "") const {
        auto it = options.find(name);
        return it == options.end() ? fallback : it->second;
    }

    bool has_flag(const std::string& name) const {
        auto it = flags.find(name);
        return it != flags.end() && it->second;
    }
};

struct ComMfScope {
    ComMfScope() {
        check_hr(CoInitializeEx(nullptr, COINIT_MULTITHREADED), "CoInitializeEx");
        check_hr(MFStartup(MF_VERSION, MFSTARTUP_FULL), "MFStartup");
    }
    ~ComMfScope() {
        MFShutdown();
        CoUninitialize();
    }
};

// Create an optional D3D11 device + IMFDXGIDeviceManager so hardware MFTs (Quick Sync,
// NVENC/NVDEC, AMD VCN) can run on GPU surfaces instead of software fallback.
ComPtr<IMFDXGIDeviceManager> create_dxgi_manager() {
    ComPtr<ID3D11Device> device;
    ComPtr<ID3D11DeviceContext> context;
    UINT flags = D3D11_CREATE_DEVICE_VIDEO_SUPPORT | D3D11_CREATE_DEVICE_BGRA_SUPPORT;
    D3D_FEATURE_LEVEL levels[] = {D3D_FEATURE_LEVEL_11_1, D3D_FEATURE_LEVEL_11_0};
    HRESULT hr = D3D11CreateDevice(
        nullptr, D3D_DRIVER_TYPE_HARDWARE, nullptr, flags, levels, 2, D3D11_SDK_VERSION,
        &device, nullptr, &context);
    if (FAILED(hr)) return nullptr;

    ComPtr<ID3D10Multithread> mt;
    if (SUCCEEDED(device.As(&mt))) {
        mt->SetMultithreadProtected(TRUE);
    }
    UINT reset_token = 0;
    ComPtr<IMFDXGIDeviceManager> manager;
    if (FAILED(MFCreateDXGIDeviceManager(&reset_token, &manager))) return nullptr;
    if (FAILED(manager->ResetDevice(device.Get(), reset_token))) return nullptr;
    return manager;
}

std::string codec_name_from_subtype(const GUID& subtype) {
    if (subtype == MFVideoFormat_H264) return "avc1";
    if (subtype == MFVideoFormat_HEVC) return "hvc1";
    if (subtype == MFVideoFormat_AV1) return "av01";
    if (subtype == MFVideoFormat_VP90) return "vp09";
    if (subtype == MFAudioFormat_AAC) return "aac";
    if (subtype == MFAudioFormat_MP3) return "mp3";
    if (subtype == MFAudioFormat_PCM) return "pcm";
    return "unknown";
}

std::string primaries_name(UINT32 code) {
    switch (code) {
        case MFVideoPrimaries_BT709: return "bt709";
        case MFVideoPrimaries_BT2020: return "bt2020";
        case MFVideoPrimaries_BT470_2_SysBG: return "bt470bg";
        case MFVideoPrimaries_SMPTE170M: return "smpte170m";
        case MFVideoPrimaries_SMPTE240M: return "smpte240m";
        default: return "";
    }
}

std::string transfer_name(UINT32 code) {
    switch (code) {
        case MFVideoTransFunc_709: return "bt709";
        case MFVideoTransFunc_2084: return "smpte2084";
        case MFVideoTransFunc_HLG: return "arib-std-b67";
        case MFVideoTransFunc_sRGB: return "iec61966-2-1";
        case MFVideoTransFunc_2020: return "bt2020-10";
        default: return "";
    }
}

std::string matrix_name(UINT32 code) {
    switch (code) {
        case MFVideoTransferMatrix_BT709: return "bt709";
        case MFVideoTransferMatrix_BT601: return "smpte170m";
        case MFVideoTransferMatrix_BT2020_10:
        case MFVideoTransferMatrix_BT2020_12: return "bt2020nc";
        case MFVideoTransferMatrix_SMPTE240M: return "smpte240m";
        default: return "";
    }
}

void write_wav_header(std::ofstream& out, uint32_t sample_rate, uint16_t channels, uint32_t data_bytes) {
    uint16_t bits = 16;
    uint16_t block_align = static_cast<uint16_t>(channels * bits / 8);
    uint32_t byte_rate = sample_rate * block_align;
    uint32_t riff_size = 36 + data_bytes;
    uint32_t fmt_size = 16;
    uint16_t audio_fmt = 1;
    out.seekp(0);
    out.write("RIFF", 4);
    out.write(reinterpret_cast<const char*>(&riff_size), 4);
    out.write("WAVEfmt ", 8);
    out.write(reinterpret_cast<const char*>(&fmt_size), 4);
    out.write(reinterpret_cast<const char*>(&audio_fmt), 2);
    out.write(reinterpret_cast<const char*>(&channels), 2);
    out.write(reinterpret_cast<const char*>(&sample_rate), 4);
    out.write(reinterpret_cast<const char*>(&byte_rate), 4);
    out.write(reinterpret_cast<const char*>(&block_align), 2);
    out.write(reinterpret_cast<const char*>(&bits), 2);
    out.write("data", 4);
    out.write(reinterpret_cast<const char*>(&data_bytes), 4);
}

// Minimal JSON string/int/bool field extractor for the flat encode header sent by system_codecs.py.
std::string json_get_string(const std::string& json, const std::string& key, const std::string& fallback = "") {
    std::string needle = "\"" + key + "\"";
    auto pos = json.find(needle);
    if (pos == std::string::npos) return fallback;
    pos = json.find(':', pos + needle.size());
    if (pos == std::string::npos) return fallback;
    pos = json.find('\"', pos + 1);
    if (pos == std::string::npos) return fallback;
    auto end = json.find('\"', pos + 1);
    if (end == std::string::npos) return fallback;
    return json.substr(pos + 1, end - pos - 1);
}

int64_t json_get_int(const std::string& json, const std::string& key, int64_t fallback = 0) {
    std::string needle = "\"" + key + "\"";
    auto pos = json.find(needle);
    if (pos == std::string::npos) return fallback;
    pos = json.find(':', pos + needle.size());
    if (pos == std::string::npos) return fallback;
    ++pos;
    while (pos < json.size() && (json[pos] == ' ' || json[pos] == '\t')) ++pos;
    return std::strtoll(json.c_str() + pos, nullptr, 10);
}

double json_get_double(const std::string& json, const std::string& key, double fallback = 0.0) {
    std::string needle = "\"" + key + "\"";
    auto pos = json.find(needle);
    if (pos == std::string::npos) return fallback;
    pos = json.find(':', pos + needle.size());
    if (pos == std::string::npos) return fallback;
    ++pos;
    while (pos < json.size() && (json[pos] == ' ' || json[pos] == '\t')) ++pos;
    return std::strtod(json.c_str() + pos, nullptr);
}

bool json_get_bool(const std::string& json, const std::string& key, bool fallback = false) {
    std::string needle = "\"" + key + "\"";
    auto pos = json.find(needle);
    if (pos == std::string::npos) return fallback;
    pos = json.find(':', pos + needle.size());
    if (pos == std::string::npos) return fallback;
    ++pos;
    while (pos < json.size() && (json[pos] == ' ' || json[pos] == '\t')) ++pos;
    if (json.compare(pos, 4, "true") == 0) return true;
    if (json.compare(pos, 5, "false") == 0) return false;
    return fallback;
}

void cmd_version() {
    std::ostringstream oss;
    oss << "{\"helper\":\"localsr-media\",\"platform\":\"Windows\",\"stream\":\"" << kStreamTag
        << "\",\"version\":" << kHelperVersion << "}\n";
    std::string line = oss.str();
    write_all_stdout(line.data(), line.size());
}

bool mft_encoder_exists(const GUID& output_subtype, bool hardware_only) {
    MFT_REGISTER_TYPE_INFO out_type = {MFMediaType_Video, output_subtype};
    UINT32 flags = MFT_ENUM_FLAG_SORTANDFILTER |
                   (hardware_only ? MFT_ENUM_FLAG_HARDWARE
                                  : (MFT_ENUM_FLAG_HARDWARE | MFT_ENUM_FLAG_SYNCMFT | MFT_ENUM_FLAG_ASYNCMFT));
    IMFActivate** activates = nullptr;
    UINT32 count = 0;
    HRESULT hr = MFTEnumEx(MFT_CATEGORY_VIDEO_ENCODER, flags, nullptr, &out_type, &activates, &count);
    if (FAILED(hr)) return false;
    for (UINT32 i = 0; i < count; ++i) {
        if (activates[i]) activates[i]->Release();
    }
    CoTaskMemFree(activates);
    return count > 0;
}

void cmd_canencode() {
    ComMfScope mf;
    bool h264_hw = mft_encoder_exists(MFVideoFormat_H264, true);
    bool h264_any = h264_hw || mft_encoder_exists(MFVideoFormat_H264, false);
    bool hevc_hw = mft_encoder_exists(MFVideoFormat_HEVC, true);
    bool hevc_any = hevc_hw || mft_encoder_exists(MFVideoFormat_HEVC, false);
    std::ostringstream oss;
    oss << "{\"h264\":" << (h264_any ? "true" : "false")
        << ",\"h264_hardware\":" << (h264_hw ? "true" : "false")
        << ",\"hevc\":" << (hevc_any ? "true" : "false")
        << ",\"hevc_hardware\":" << (hevc_hw ? "true" : "false")
        << ",\"prores\":false}\n";
    std::string line = oss.str();
    write_all_stdout(line.data(), line.size());
}

ComPtr<IMFSourceReader> open_source_reader(const std::string& path, IMFDXGIDeviceManager* dxgi) {
    ComPtr<IMFAttributes> attrs;
    check_hr(MFCreateAttributes(&attrs, 4), "MFCreateAttributes");
    attrs->SetUINT32(MF_READWRITE_ENABLE_HARDWARE_TRANSFORMS, TRUE);
    attrs->SetUINT32(MF_SOURCE_READER_ENABLE_ADVANCED_VIDEO_PROCESSING, TRUE);
    if (dxgi != nullptr) {
        attrs->SetUnknown(MF_SOURCE_READER_D3D_MANAGER, dxgi);
    }
    ComPtr<IMFSourceReader> reader;
    std::wstring wpath = utf8_to_wide(path);
    check_hr(MFCreateSourceReaderFromURL(wpath.c_str(), attrs.Get(), &reader), "MFCreateSourceReaderFromURL");
    return reader;
}

void cmd_probe(const Arguments& args) {
    if (args.positional.empty()) throw HelperError("probe needs a file");
    ComMfScope mf;
    auto dxgi = create_dxgi_manager();
    ComPtr<IMFSourceReader> reader;
    try {
        reader = open_source_reader(args.positional[0], dxgi.Get());
    } catch (const HelperError&) {
        std::string out = "{\"audio\":null,\"audio_tracks\":[],\"duration\":0,\"readable\":false,\"subtitle_tracks\":0,\"video\":null}\n";
        write_all_stdout(out.data(), out.size());
        return;
    }

    double duration = 0.0;
    PROPVARIANT var;
    PropVariantInit(&var);
    if (SUCCEEDED(reader->GetPresentationAttribute(MF_SOURCE_READER_MEDIASOURCE, MF_PD_DURATION, &var))) {
        if (var.vt == VT_UI8) duration = static_cast<double>(var.uhVal.QuadPart) / static_cast<double>(kMfUnitsPerSecond);
    }
    PropVariantClear(&var);

    std::ostringstream oss;
    oss << "{\"readable\":true,\"duration\":" << duration << ",\"subtitle_tracks\":0,";

    ComPtr<IMFMediaType> vtype;
    if (SUCCEEDED(reader->GetNativeMediaType(MF_SOURCE_READER_FIRST_VIDEO_STREAM, 0, &vtype))) {
        GUID subtype = GUID_NULL;
        vtype->GetGUID(MF_MT_SUBTYPE, &subtype);
        UINT32 w = 0, h = 0;
        MFGetAttributeSize(vtype.Get(), MF_MT_FRAME_SIZE, &w, &h);
        UINT32 fps_n = 30, fps_d = 1;
        MFGetAttributeRatio(vtype.Get(), MF_MT_FRAME_RATE, &fps_n, &fps_d);
        double fps = fps_d ? static_cast<double>(fps_n) / static_cast<double>(fps_d) : 0.0;
        UINT32 sar_n = 1, sar_d = 1;
        if (FAILED(MFGetAttributeRatio(vtype.Get(), MF_MT_PIXEL_ASPECT_RATIO, &sar_n, &sar_d)) || sar_d == 0) {
            sar_n = sar_d = 1;
        }
        UINT32 pri = MFGetAttributeUINT32(vtype.Get(), MF_MT_VIDEO_PRIMARIES, 0);
        UINT32 trc = MFGetAttributeUINT32(vtype.Get(), MF_MT_TRANSFER_FUNCTION, 0);
        UINT32 mat = MFGetAttributeUINT32(vtype.Get(), MF_MT_YUV_MATRIX, 0);
        UINT32 rng = MFGetAttributeUINT32(vtype.Get(), MF_MT_VIDEO_NOMINAL_RANGE, MFNominalRange_16_235);
        UINT32 rot = MFGetAttributeUINT32(vtype.Get(), MF_MT_VIDEO_ROTATION, 0);
        std::string trc_s = transfer_name(trc);
        std::string hdr = (trc_s == "smpte2084") ? "PQ" : (trc_s == "arib-std-b67" ? "HLG" : "");
        int bit_depth = hdr.empty() ? 8 : 10;
        oss << "\"video\":{\"bit_depth\":" << bit_depth
            << ",\"codec\":\"" << codec_name_from_subtype(subtype) << "\""
            << ",\"color\":{\"matrix\":\"" << matrix_name(mat)
            << "\",\"primaries\":\"" << primaries_name(pri)
            << "\",\"transfer\":\"" << trc_s << "\"}"
            << ",\"decodable\":true,\"duration\":" << duration
            << ",\"frames\":" << static_cast<int64_t>(std::llround(duration * fps))
            << ",\"full_range\":" << (rng == MFNominalRange_0_255 ? "true" : "false")
            << ",\"hdr\":\"" << hdr << "\""
            << ",\"height\":" << h
            << ",\"mirrored\":false,\"nominal_fps\":" << fps
            << ",\"rotation\":" << rot
            << ",\"sar\":[" << sar_n << "," << sar_d << "]"
            << ",\"timescale\":90000,\"transform\":[1,0,0,1],\"width\":" << w << "},";
    } else {
        oss << "\"video\":null,";
    }

    ComPtr<IMFMediaType> atype;
    if (SUCCEEDED(reader->GetNativeMediaType(MF_SOURCE_READER_FIRST_AUDIO_STREAM, 0, &atype))) {
        GUID subtype = GUID_NULL;
        atype->GetGUID(MF_MT_SUBTYPE, &subtype);
        UINT32 rate = MFGetAttributeUINT32(atype.Get(), MF_MT_AUDIO_SAMPLES_PER_SECOND, 0);
        UINT32 ch = MFGetAttributeUINT32(atype.Get(), MF_MT_AUDIO_NUM_CHANNELS, 0);
        std::ostringstream ajson;
        ajson << "{\"channels\":" << ch << ",\"codec\":\"" << codec_name_from_subtype(subtype)
              << "\",\"decodable\":true,\"sample_rate\":" << rate << "}";
        oss << "\"audio\":" << ajson.str() << ",\"audio_tracks\":[" << ajson.str() << "]}\n";
    } else {
        oss << "\"audio\":null,\"audio_tracks\":[]}\n";
    }
    std::string out = oss.str();
    write_all_stdout(out.data(), out.size());
}

void cmd_decode(const Arguments& args) {
    if (args.positional.empty()) throw HelperError("decode needs a file");
    ComMfScope mf;
    auto dxgi = create_dxgi_manager();
    auto reader = open_source_reader(args.positional[0], dxgi.Get());
    int max_frames = args.opt_int("max-frames", 0);
    bool no_video = args.has_flag("no-video");
    bool no_audio = args.has_flag("no-audio");
    std::string audio_wav = args.opt_str("audio");

    std::string audio_json = "null";
    if (!audio_wav.empty() && !no_audio) {
        ComPtr<IMFMediaType> pcm;
        check_hr(MFCreateMediaType(&pcm), "MFCreateMediaType(pcm)");
        pcm->SetGUID(MF_MT_MAJOR_TYPE, MFMediaType_Audio);
        pcm->SetGUID(MF_MT_SUBTYPE, MFAudioFormat_PCM);
        pcm->SetUINT32(MF_MT_AUDIO_BITS_PER_SAMPLE, 16);
        if (SUCCEEDED(reader->SetCurrentMediaType(MF_SOURCE_READER_FIRST_AUDIO_STREAM, nullptr, pcm.Get()))) {
            ComPtr<IMFMediaType> actual;
            reader->GetCurrentMediaType(MF_SOURCE_READER_FIRST_AUDIO_STREAM, &actual);
            UINT32 rate = MFGetAttributeUINT32(actual.Get(), MF_MT_AUDIO_SAMPLES_PER_SECOND, 48000);
            UINT32 ch = MFGetAttributeUINT32(actual.Get(), MF_MT_AUDIO_NUM_CHANNELS, 2);
            std::ofstream wav(audio_wav, std::ios::binary);
            write_wav_header(wav, rate, static_cast<uint16_t>(ch), 0);
            uint32_t written = 0;
            double start_s = 0.0;
            bool first = true;
            while (true) {
                DWORD stream_idx = 0, flags = 0;
                LONGLONG ts = 0;
                ComPtr<IMFSample> sample;
                check_hr(reader->ReadSample(MF_SOURCE_READER_FIRST_AUDIO_STREAM, 0, &stream_idx, &flags, &ts, &sample), "ReadSample(audio)");
                if (flags & MF_SOURCE_READERF_ENDOFSTREAM) break;
                if (!sample) continue;
                if (first) {
                    first = false;
                    start_s = static_cast<double>(ts) / static_cast<double>(kMfUnitsPerSecond);
                }
                ComPtr<IMFMediaBuffer> buf;
                check_hr(sample->ConvertToContiguousBuffer(&buf), "ConvertToContiguousBuffer(audio)");
                BYTE* ptr = nullptr;
                DWORD len = 0;
                check_hr(buf->Lock(&ptr, nullptr, &len), "Lock(audio)");
                wav.write(reinterpret_cast<const char*>(ptr), len);
                written += len;
                buf->Unlock();
            }
            write_wav_header(wav, rate, static_cast<uint16_t>(ch), written);
            wav.close();
            if (written > 0) {
                std::ostringstream aj;
                aj << "{\"bits\":16,\"bytes\":" << written << ",\"channels\":" << ch
                   << ",\"path\":\"" << json_escape(audio_wav)
                   << "\",\"sample_rate\":" << rate << ",\"start\":" << start_s << "}";
                audio_json = aj.str();
            }
        }
    }

    if (no_video) {
        std::ostringstream hdr;
        hdr << "{\"audio\":" << audio_json << ",\"audio_tracks\":[" << (audio_json == "null" ? "" : audio_json)
            << "],\"stream\":\"" << kStreamTag << "\",\"video\":false}\n";
        std::string s = hdr.str();
        write_all_stdout(s.data(), s.size());
        return;
    }

    // Reopen reader cleanly for video streaming after audio pass.
    reader = open_source_reader(args.positional[0], dxgi.Get());
    ComPtr<IMFMediaType> native_v;
    check_hr(reader->GetNativeMediaType(MF_SOURCE_READER_FIRST_VIDEO_STREAM, 0, &native_v), "GetNativeMediaType(video)");
    UINT32 w = 0, h = 0;
    MFGetAttributeSize(native_v.Get(), MF_MT_FRAME_SIZE, &w, &h);
    UINT32 fps_n = 30, fps_d = 1;
    MFGetAttributeRatio(native_v.Get(), MF_MT_FRAME_RATE, &fps_n, &fps_d);
    double fps = fps_d ? static_cast<double>(fps_n) / static_cast<double>(fps_d) : 30.0;
    UINT32 pri = MFGetAttributeUINT32(native_v.Get(), MF_MT_VIDEO_PRIMARIES, 0);
    UINT32 trc = MFGetAttributeUINT32(native_v.Get(), MF_MT_TRANSFER_FUNCTION, 0);
    UINT32 mat = MFGetAttributeUINT32(native_v.Get(), MF_MT_YUV_MATRIX, 0);
    UINT32 rng = MFGetAttributeUINT32(native_v.Get(), MF_MT_VIDEO_NOMINAL_RANGE, MFNominalRange_16_235);
    std::string trc_s = transfer_name(trc);
    bool ten_bit = (trc_s == "smpte2084" || trc_s == "arib-std-b67");
    std::string fmt = args.opt_str("format", ten_bit ? "p010le" : "nv12");
    GUID out_guid = (fmt == "p010le") ? MFVideoFormat_P010 : MFVideoFormat_NV12;
    size_t bps = (fmt == "p010le") ? 2 : 1;

    ComPtr<IMFMediaType> out_v;
    check_hr(MFCreateMediaType(&out_v), "MFCreateMediaType(video)");
    out_v->SetGUID(MF_MT_MAJOR_TYPE, MFMediaType_Video);
    out_v->SetGUID(MF_MT_SUBTYPE, out_guid);
    check_hr(reader->SetCurrentMediaType(MF_SOURCE_READER_FIRST_VIDEO_STREAM, nullptr, out_v.Get()), "SetCurrentMediaType(video)");

    constexpr int64_t kTimescale = 90000;
    std::ostringstream hdr;
    hdr << "{\"audio\":" << audio_json
        << ",\"audio_tracks\":[" << (audio_json == "null" ? "" : audio_json) << "]"
        << ",\"color\":{\"matrix\":\"" << matrix_name(mat)
        << "\",\"primaries\":\"" << primaries_name(pri)
        << "\",\"transfer\":\"" << trc_s << "\"}"
        << ",\"format\":\"" << fmt << "\""
        << ",\"full_range\":" << (rng == MFNominalRange_0_255 ? "true" : "false")
        << ",\"height\":" << h
        << ",\"nominal_fps\":" << fps
        << ",\"sar\":[1,1],\"stream\":\"" << kStreamTag
        << "\",\"timescale\":" << kTimescale
        << ",\"transform\":[1,0,0,1],\"video\":true,\"width\":" << w << "}\n";
    std::string hline = hdr.str();
    write_all_stdout(hline.data(), hline.size());

    size_t y_row = w * bps;
    size_t uv_row = ((w + 1) / 2) * 2 * bps;
    size_t uv_rows = (h + 1) / 2;
    size_t tight_size = y_row * h + uv_row * uv_rows;
    std::vector<uint8_t> tight(tight_size);

    int count = 0;
    while (true) {
        DWORD stream_idx = 0, flags = 0;
        LONGLONG ts = 0;
        ComPtr<IMFSample> sample;
        check_hr(reader->ReadSample(MF_SOURCE_READER_FIRST_VIDEO_STREAM, 0, &stream_idx, &flags, &ts, &sample), "ReadSample(video)");
        if (flags & MF_SOURCE_READERF_ENDOFSTREAM) break;
        if (!sample) continue;
        LONGLONG dur = 0;
        sample->GetSampleDuration(&dur);
        ComPtr<IMFMediaBuffer> buf;
        check_hr(sample->ConvertToContiguousBuffer(&buf), "ConvertToContiguousBuffer(video)");
        BYTE* ptr = nullptr;
        DWORD len = 0;
        check_hr(buf->Lock(&ptr, nullptr, &len), "Lock(video)");
        ComPtr<IMF2DBuffer> buf2d;
        if (SUCCEEDED(buf.As(&buf2d))) {
            BYTE* scan0 = nullptr;
            LONG pitch = 0;
            buf->Unlock();
            check_hr(buf2d->Lock2D(&scan0, &pitch), "Lock2D");
            size_t abs_pitch = static_cast<size_t>(std::abs(pitch));
            for (UINT32 r = 0; r < h; ++r) {
                std::memcpy(tight.data() + r * y_row, scan0 + r * abs_pitch, y_row);
            }
            const BYTE* uv_src = scan0 + h * abs_pitch;
            for (size_t r = 0; r < uv_rows; ++r) {
                std::memcpy(tight.data() + y_row * h + r * uv_row, uv_src + r * abs_pitch, uv_row);
            }
            buf2d->Unlock2D();
        } else {
            size_t copy_len = std::min<size_t>(len, tight_size);
            std::memcpy(tight.data(), ptr, copy_len);
            buf->Unlock();
        }
        FrameHeader fh;
        fh.pts = (ts * kTimescale + kMfUnitsPerSecond / 2) / kMfUnitsPerSecond;
        fh.duration = static_cast<int32_t>((dur * kTimescale + kMfUnitsPerSecond / 2) / kMfUnitsPerSecond);
        fh.length = static_cast<uint32_t>(tight.size());
        write_all_stdout(&fh, sizeof(fh));
        write_all_stdout(tight.data(), tight.size());
        ++count;
        if (max_frames > 0 && count >= max_frames) break;
    }
}

void cmd_encode(const Arguments& args) {
    std::string output = args.opt_str("output");
    std::string codec = args.opt_str("codec");
    if (output.empty()) throw HelperError("encode needs --output");
    if (codec != "h264" && codec != "hevc") throw HelperError("Windows encode supports --codec h264 or hevc");
    double quality = std::clamp(args.opt_double("quality", 0.7), 0.0, 1.0);
    int bitrate = args.opt_int("bitrate", 0);
    std::string hdr = args.opt_str("hdr");
    bool no_reordering = args.has_flag("no-reordering");

    std::string hline = read_line_stdin();
    if (json_get_string(hline, "stream") != kStreamTag) {
        throw HelperError("unexpected stream header");
    }
    UINT32 w = static_cast<UINT32>(json_get_int(hline, "width"));
    UINT32 h = static_cast<UINT32>(json_get_int(hline, "height"));
    int64_t timescale = std::max<int64_t>(1, json_get_int(hline, "timescale", 90000));
    double fps = json_get_double(hline, "fps", 30.0);
    if (fps <= 0.0) fps = 30.0;
    std::string fmt = json_get_string(hline, "format", "nv12");
    bool full_range = json_get_bool(hline, "full_range", false);
    if (w == 0 || h == 0) throw HelperError("stream header needs width and height");
    bool ten_bit = (fmt == "p010le");
    if (!hdr.empty() && !ten_bit) throw HelperError("HDR export needs p010le frames");

    ComMfScope mf;
    auto dxgi = create_dxgi_manager();

    ComPtr<IMFAttributes> sink_attrs;
    check_hr(MFCreateAttributes(&sink_attrs, 4), "MFCreateAttributes(sink)");
    sink_attrs->SetUINT32(MF_READWRITE_ENABLE_HARDWARE_TRANSFORMS, TRUE);
    sink_attrs->SetGUID(MF_TRANSCODE_CONTAINERTYPE, MFTranscodeContainerType_MPEG4);
    if (dxgi) sink_attrs->SetUnknown(MF_SINK_WRITER_D3D_MANAGER, dxgi.Get());

    ComPtr<IMFSinkWriter> writer;
    std::wstring wout = utf8_to_wide(output);
    check_hr(MFCreateSinkWriterFromURL(wout.c_str(), nullptr, sink_attrs.Get(), &writer), "MFCreateSinkWriterFromURL");

    ComPtr<IMFMediaType> out_type;
    check_hr(MFCreateMediaType(&out_type), "MFCreateMediaType(out)");
    out_type->SetGUID(MF_MT_MAJOR_TYPE, MFMediaType_Video);
    out_type->SetGUID(MF_MT_SUBTYPE, codec == "hevc" ? MFVideoFormat_HEVC : MFVideoFormat_H264);
    MFSetAttributeSize(out_type.Get(), MF_MT_FRAME_SIZE, w, h);
    UINT32 fps_num = static_cast<UINT32>(std::llround(fps * 1000.0));
    MFSetAttributeRatio(out_type.Get(), MF_MT_FRAME_RATE, fps_num, 1000);
    MFSetAttributeRatio(out_type.Get(), MF_MT_PIXEL_ASPECT_RATIO, 1, 1);
    out_type->SetUINT32(MF_MT_INTERLACE_MODE, MFVideoInterlace_Progressive);
    UINT32 target_bitrate = bitrate > 0
        ? static_cast<UINT32>(bitrate)
        : static_cast<UINT32>(std::max<double>(500'000.0, static_cast<double>(w) * h * fps * (0.04 + 0.16 * quality)));
    out_type->SetUINT32(MF_MT_AVG_BITRATE, target_bitrate);
    if (codec == "hevc" && ten_bit) {
        out_type->SetUINT32(MF_MT_MPEG2_PROFILE, eAVEncH265VProfile_Main_420_10);
    }
    out_type->SetUINT32(MF_MT_VIDEO_NOMINAL_RANGE, full_range ? MFNominalRange_0_255 : MFNominalRange_16_235);
    if (hdr == "PQ" || hdr == "HLG") {
        out_type->SetUINT32(MF_MT_VIDEO_PRIMARIES, MFVideoPrimaries_BT2020);
        out_type->SetUINT32(MF_MT_YUV_MATRIX, MFVideoTransferMatrix_BT2020_10);
        out_type->SetUINT32(MF_MT_TRANSFER_FUNCTION, hdr == "PQ" ? MFVideoTransFunc_2084 : MFVideoTransFunc_HLG);
    } else {
        out_type->SetUINT32(MF_MT_VIDEO_PRIMARIES, MFVideoPrimaries_BT709);
        out_type->SetUINT32(MF_MT_YUV_MATRIX, MFVideoTransferMatrix_BT709);
        out_type->SetUINT32(MF_MT_TRANSFER_FUNCTION, MFVideoTransFunc_709);
    }

    DWORD stream_index = 0;
    check_hr(writer->AddStream(out_type.Get(), &stream_index), "IMFSinkWriter::AddStream");

    ComPtr<IMFMediaType> in_type;
    check_hr(MFCreateMediaType(&in_type), "MFCreateMediaType(in)");
    in_type->SetGUID(MF_MT_MAJOR_TYPE, MFMediaType_Video);
    in_type->SetGUID(MF_MT_SUBTYPE, ten_bit ? MFVideoFormat_P010 : MFVideoFormat_NV12);
    MFSetAttributeSize(in_type.Get(), MF_MT_FRAME_SIZE, w, h);
    MFSetAttributeRatio(in_type.Get(), MF_MT_FRAME_RATE, fps_num, 1000);
    MFSetAttributeRatio(in_type.Get(), MF_MT_PIXEL_ASPECT_RATIO, 1, 1);
    in_type->SetUINT32(MF_MT_INTERLACE_MODE, MFVideoInterlace_Progressive);
    check_hr(writer->SetInputMediaType(stream_index, in_type.Get(), nullptr), "IMFSinkWriter::SetInputMediaType");

    // Configure constant-quality rate control (and B-frame control) via ICodecAPI when supported.
    ComPtr<ICodecAPI> codec_api;
    if (SUCCEEDED(writer->GetServiceForStream(stream_index, GUID_NULL, IID_PPV_ARGS(&codec_api)))) {
        VARIANT val;
        if (bitrate == 0) {
            VariantInit(&val);
            val.vt = VT_UI4;
            val.ulVal = eAVEncCommonRateControlMode_Quality;
            codec_api->SetValue(&CODECAPI_AVEncCommonRateControlMode, &val);
            val.ulVal = static_cast<ULONG>(std::clamp<int>(static_cast<int>(std::llround(quality * 100.0)), 1, 100));
            codec_api->SetValue(&CODECAPI_AVEncCommonQuality, &val);
        }
        if (no_reordering) {
            VariantInit(&val);
            val.vt = VT_UI4;
            val.ulVal = 0;
            codec_api->SetValue(&CODECAPI_AVEncMPVDefaultBPictureCount, &val);
        }
    }

    check_hr(writer->BeginWriting(), "IMFSinkWriter::BeginWriting");

    size_t bps = ten_bit ? 2 : 1;
    size_t expected = w * bps * h + ((w + 1) / 2) * 2 * bps * ((h + 1) / 2);
    std::vector<uint8_t> payload(expected);
    int64_t frames = 0;
    while (true) {
        FrameHeader fh;
        size_t got = read_exact_stdin(&fh, sizeof(fh));
        if (got == 0) break;
        if (got != sizeof(fh)) throw HelperError("truncated frame header");
        if (fh.length != expected) throw HelperError("unexpected frame payload length");
        if (read_exact_stdin(payload.data(), expected) != expected) throw HelperError("truncated frame payload");

        ComPtr<IMFMediaBuffer> buf;
        check_hr(MFCreateMemoryBuffer(static_cast<DWORD>(expected), &buf), "MFCreateMemoryBuffer");
        BYTE* dst = nullptr;
        check_hr(buf->Lock(&dst, nullptr, nullptr), "Lock(enc)");
        std::memcpy(dst, payload.data(), expected);
        buf->Unlock();
        check_hr(buf->SetCurrentLength(static_cast<DWORD>(expected)), "SetCurrentLength");

        ComPtr<IMFSample> sample;
        check_hr(MFCreateSample(&sample), "MFCreateSample");
        check_hr(sample->AddBuffer(buf.Get()), "AddBuffer");
        LONGLONG sample_time = (fh.pts * kMfUnitsPerSecond) / timescale;
        LONGLONG sample_dur = fh.duration > 0
            ? (static_cast<LONGLONG>(fh.duration) * kMfUnitsPerSecond) / timescale
            : static_cast<LONGLONG>(kMfUnitsPerSecond / fps);
        sample->SetSampleTime(sample_time);
        sample->SetSampleDuration(sample_dur);
        check_hr(writer->WriteSample(stream_index, sample.Get()), "IMFSinkWriter::WriteSample");
        ++frames;
    }
    if (frames == 0) throw HelperError("no frames were received");
    check_hr(writer->Finalize(), "IMFSinkWriter::Finalize");

    std::ostringstream oss;
    oss << "{\"codec\":\"" << codec << "\",\"frames\":" << frames
        << ",\"hdr\":\"" << hdr << "\",\"output\":\"" << json_escape(output) << "\"}\n";
    std::string done = oss.str();
    write_all_stdout(done.data(), done.size());
}

}  // namespace

int main(int argc, char** argv) {
    _setmode(_fileno(stdin), _O_BINARY);
    _setmode(_fileno(stdout), _O_BINARY);
    try {
        if (argc < 2) throw HelperError("usage: localsr-media version|probe|canencode|decode|encode ...");
        std::string cmd = argv[1];
        Arguments parsed = Arguments::parse(argc, argv, 2);
        if (cmd == "version") {
            cmd_version();
        } else if (cmd == "canencode") {
            cmd_canencode();
        } else if (cmd == "probe") {
            cmd_probe(parsed);
        } else if (cmd == "decode") {
            cmd_decode(parsed);
        } else if (cmd == "encode") {
            cmd_encode(parsed);
        } else {
            throw HelperError("unknown command " + cmd);
        }
        return 0;
    } catch (const std::exception& exc) {
        std::fprintf(stderr, "localsr-media: %s\n", exc.what());
        return 1;
    }
}
