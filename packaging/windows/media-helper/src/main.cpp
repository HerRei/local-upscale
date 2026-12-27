// localsr-media (Windows): LocalSR's bridge to the codecs that ship with Windows.
//
// LocalSR's own media runtime deliberately contains no H.264, HEVC or AAC code.
// Windows does, behind Media Foundation: the inbox H.264 and AAC transforms, the
// HEVC Video Extensions when the user has them, and the hardware encoders and
// decoders the GPU driver registers (Intel Quick Sync, NVIDIA NVENC/NVDEC, AMD
// VCN, Qualcomm). This program reads such files with IMFSourceReader and writes
// them with IMFSinkWriter, and exchanges raw frames with the LocalSR worker over
// pipes, so no codec code is ever loaded into LocalSR itself. It speaks the same
// localsr-media/1 protocol as the macOS helper (packaging/macos/media-helper).
//
//   localsr-media version
//   localsr-media selftest [--software] [--adapter auto|igpu|dgpu|intel|amd|nvidia|N|LUID]
//   localsr-media probe <file>
//   localsr-media decode <file> [--audio out.wav] [--max-frames N] [--no-video] [--no-audio]
//                        [--format nv12|p010le] [--software]
//                        [--start-seconds S --duration-seconds S]
//   localsr-media canencode [--codec h264|hevc|prores|prores_hq] [--width N --height N]
//                           [--fps F] [--color P,T,M] [--hdr HLG|PQ] [--bit-depth 10]
//                           [--audio-rate N [--audio-channels N]]
//   localsr-media encode --output out.mp4 --codec h264|hevc [--quality 0..1]
//                        [--container mp4] [--bitrate N] [--hdr HLG|PQ]
//                        [--mastering-display HEX24 [--content-light HEX4]]
//                        [--audio in.wav]... [--aac-bitrate N] [--rotation DEG]
//                        [--no-reordering] [--software] < frames
//   localsr-media mux --video picture.mp4 --output out.mp4 [--container mp4]
//                     [--audio in.wav]... [--aac-bitrate N]
//
// Frame stream (both directions): one JSON header line, then for each frame a
// 16-byte little-endian record (pts int64, duration int32, payload uint32) and
// the payload: tightly packed nv12 (8-bit) or p010le (10-bit) planes.
//
// Media Foundation (mfplat.dll, mfreadwrite.dll) is loaded at run time, not
// linked: on Windows N without the Media Feature Pack, or Windows Server without
// Server Media Foundation, the helper still starts, `version` still answers and
// `selftest` fails with the reason, so LocalSR goes on exactly as without it.
// The adapter for hardware transforms is the default one unless --adapter or
// LOCALSR_MEDIA_ADAPTER picks another (on a laptop with Intel graphics and a
// discrete GPU, "igpu" keeps encoding off the GPU that runs the model).
// Every command refuses an option it does not know instead of ignoring it.

#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif

#include <initguid.h>

#include <windows.h>

#include <d3d11.h>
#include <dxgi.h>
#include <fcntl.h>
#include <io.h>
#include <mfapi.h>
#include <mferror.h>
#include <mfidl.h>
#include <mfreadwrite.h>
#include <mftransform.h>
#include <codecapi.h>
#include <strmif.h>
#include <wrl/client.h>

#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <cwchar>
#include <filesystem>
#include <fstream>
#include <iterator>
#include <map>
#include <memory>
#include <optional>
#include <set>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

using Microsoft::WRL::ComPtr;

namespace {

constexpr int kHelperVersion = 3;
constexpr const char* kStreamTag = "localsr-media/1";
constexpr int64_t kTicksPerSecond = 10'000'000;  // Media Foundation's 100 ns unit
constexpr int64_t kDecodeTimescale = 90'000;

// GUIDs that older SDK headers (and mingw-w64) lack. The values are those of the
// Windows 10 SDK; a transform that does not know one simply ignores it.
// Codec API properties (codecapi.h).
constexpr GUID kRateControlMode = {0x1c0608e9, 0x370c, 0x4710, {0x8a, 0x58, 0xcb, 0x61, 0x81, 0xc4, 0x24, 0x23}};
constexpr GUID kCommonQuality = {0xfcbf57a3, 0x7ea5, 0x4b0c, {0x96, 0x44, 0x69, 0xb4, 0x0c, 0x39, 0xc3, 0x91}};
constexpr GUID kDefaultBPictureCount = {0x8d390aac, 0xdc5c, 0x4200, {0xb5, 0x7f, 0x81, 0x4d, 0x04, 0xba, 0xba, 0xb2}};
constexpr GUID kGopSize = {0x95f31b26, 0x95a4, 0x41aa, {0x93, 0x03, 0x24, 0x6a, 0x7f, 0xc6, 0xee, 0xf1}};
// HDR10 static metadata on a media type (mfapi.h, Windows 10).
constexpr GUID kMaxMasteringLuminance = {0xd6c6b997, 0x272f, 0x4ca1, {0x8d, 0x00, 0x80, 0x42, 0x11, 0x1a, 0x0f, 0xf6}};
constexpr GUID kMinMasteringLuminance = {0x839a4460, 0x4e7e, 0x4b4f, {0xae, 0x79, 0xcc, 0x08, 0x90, 0x5c, 0x7b, 0x27}};
constexpr GUID kMaxContentLightLevel = {0x50253128, 0xc110, 0x4de4, {0x98, 0xae, 0x46, 0xa3, 0x24, 0xfa, 0xe6, 0xda}};
constexpr GUID kMaxFrameAverageLightLevel = {0x58d4bf57, 0x6f52, 0x4733, {0xa1, 0x95, 0xa9, 0xe2, 0x9e, 0xcf, 0x9e, 0x27}};
// Subtitle streams (mfapi.h, Windows 10).
constexpr GUID kMediaTypeSubtitle = {0xa6d13581, 0xed50, 0x4e65, {0xae, 0x08, 0x26, 0x06, 0x55, 0x76, 0xaa, 0xcc}};
// ICodecAPI's interface ID (strmif.h; MSVC keeps it in strmiids.lib).
constexpr GUID kCodecApiInterface = {0x901db4c7, 0x31ce, 0x41a2, {0x85, 0xdc, 0x8f, 0xa0, 0xbf, 0x41, 0xb8, 0xda}};
// MFAudioFormat_RAW_AAC1: AAC without ADTS headers (WAVE_FORMAT_RAW_AAC1).
constexpr GUID kRawAac = {0x000000ff, 0x0000, 0x0010, {0x80, 0x00, 0x00, 0xaa, 0x00, 0x38, 0x9b, 0x71}};

// eAVEncCommonRateControlMode_Quality and the H.264/HEVC profile numbers.
constexpr UINT32 kRateControlQuality = 3;
constexpr UINT32 kH264ProfileHigh = 100;
constexpr UINT32 kHevcProfileMain = 1;
constexpr UINT32 kHevcProfileMain10 = 2;

const char* const kHevcExtensionHint =
    "Install the HEVC Video Extensions from the Microsoft Store, or choose H.264 or AV1.";

// MARK: - Errors and text

struct HelperError : std::runtime_error {
    using std::runtime_error::runtime_error;
};

std::string hr_text(HRESULT hr) {
    char buffer[16];
    std::snprintf(buffer, sizeof(buffer), "0x%08lX", static_cast<unsigned long>(hr));
    return buffer;
}

void check(HRESULT hr, const std::string& what) {
    if (FAILED(hr)) throw HelperError(what + " failed (HRESULT " + hr_text(hr) + ")");
}

std::wstring widen(const std::string& text) {
    if (text.empty()) return std::wstring();
    const int size = static_cast<int>(text.size());
    const int needed = MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, text.data(), size, nullptr, 0);
    if (needed <= 0) throw HelperError("argument is not UTF-8: " + text);
    std::wstring result(static_cast<size_t>(needed), L'\0');
    MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, text.data(), size, result.data(), needed);
    return result;
}

std::string narrow(const wchar_t* text) {
    if (text == nullptr || *text == L'\0') return std::string();
    const int needed = WideCharToMultiByte(CP_UTF8, 0, text, -1, nullptr, 0, nullptr, nullptr);
    if (needed <= 1) return std::string();
    std::string result(static_cast<size_t>(needed), '\0');
    WideCharToMultiByte(CP_UTF8, 0, text, -1, result.data(), needed, nullptr, nullptr);
    result.resize(static_cast<size_t>(needed - 1));
    return result;
}

std::string environment(const wchar_t* name) {
    wchar_t buffer[512];
    const DWORD length = GetEnvironmentVariableW(name, buffer, static_cast<DWORD>(std::size(buffer)));
    if (length == 0 || length >= std::size(buffer)) return std::string();
    return narrow(buffer);
}

std::string upper(std::string text) {
    for (char& c : text) {
        if (c >= 'a' && c <= 'z') c = static_cast<char>(c - 'a' + 'A');
    }
    return text;
}

std::string codec_label(const std::string& codec) {
    if (codec == "h264") return "H.264";
    if (codec == "hevc") return "HEVC";
    return upper(codec);
}

// MARK: - JSON

class Json {
public:
    enum class Kind { Null, Bool, Integer, Number, String, Array, Object };

    Json() = default;
    Json(std::nullptr_t) {}
    Json(bool value) : kind_(Kind::Bool), bool_(value) {}
    Json(int value) : kind_(Kind::Integer), integer_(value) {}
    Json(unsigned value) : kind_(Kind::Integer), integer_(static_cast<int64_t>(value)) {}
    Json(long value) : kind_(Kind::Integer), integer_(value) {}
    Json(unsigned long value) : kind_(Kind::Integer), integer_(static_cast<int64_t>(value)) {}
    Json(long long value) : kind_(Kind::Integer), integer_(value) {}
    Json(unsigned long long value) : kind_(Kind::Integer), integer_(static_cast<int64_t>(value)) {}
    Json(double value) : kind_(Kind::Number), number_(value) {}
    Json(const char* value) : kind_(Kind::String), string_(value) {}
    Json(std::string value) : kind_(Kind::String), string_(std::move(value)) {}

    static Json array() {
        Json result;
        result.kind_ = Kind::Array;
        return result;
    }
    static Json object() {
        Json result;
        result.kind_ = Kind::Object;
        return result;
    }

    Kind kind() const { return kind_; }
    bool is_null() const { return kind_ == Kind::Null; }

    Json& operator[](const std::string& key) {
        if (kind_ != Kind::Object) {
            kind_ = Kind::Object;
            members_.clear();
        }
        for (auto& member : members_) {
            if (member.first == key) return member.second;
        }
        members_.emplace_back(key, Json());
        return members_.back().second;
    }

    const Json* find(const std::string& key) const {
        if (kind_ != Kind::Object) return nullptr;
        for (const auto& member : members_) {
            if (member.first == key) return &member.second;
        }
        return nullptr;
    }

    void push(Json value) {
        if (kind_ != Kind::Array) {
            kind_ = Kind::Array;
            items_.clear();
        }
        items_.push_back(std::move(value));
    }

    const std::vector<Json>& items() const { return items_; }

    std::string text(const std::string& fallback = "") const {
        return kind_ == Kind::String ? string_ : fallback;
    }
    double number(double fallback = 0.0) const {
        if (kind_ == Kind::Integer) return static_cast<double>(integer_);
        if (kind_ == Kind::Number) return number_;
        return fallback;
    }
    int64_t integer(int64_t fallback = 0) const {
        if (kind_ == Kind::Integer) return integer_;
        if (kind_ == Kind::Number) return static_cast<int64_t>(std::llround(number_));
        return fallback;
    }
    bool boolean(bool fallback = false) const { return kind_ == Kind::Bool ? bool_ : fallback; }

    std::string dump() const {
        std::string out;
        write(out);
        return out;
    }

    static Json parse(const std::string& text) {
        size_t position = 0;
        Json value = parse_value(text, position, 0);
        skip_space(text, position);
        if (position != text.size()) throw HelperError("stream header has trailing data");
        return value;
    }

private:
    void write(std::string& out) const {
        switch (kind_) {
            case Kind::Null: out += "null"; break;
            case Kind::Bool: out += bool_ ? "true" : "false"; break;
            case Kind::Integer: out += std::to_string(integer_); break;
            case Kind::Number: {
                if (!std::isfinite(number_)) {
                    out += "0";
                    break;
                }
                char buffer[32];
                std::snprintf(buffer, sizeof(buffer), "%.17g", number_);
                out += buffer;
                if (std::strpbrk(buffer, ".eEn") == nullptr) out += ".0";
                break;
            }
            case Kind::String: write_string(out, string_); break;
            case Kind::Array: {
                out += '[';
                for (size_t i = 0; i < items_.size(); ++i) {
                    if (i) out += ',';
                    items_[i].write(out);
                }
                out += ']';
                break;
            }
            case Kind::Object: {
                // Sorted keys, as the macOS helper writes them.
                std::vector<const std::pair<std::string, Json>*> sorted;
                for (const auto& member : members_) sorted.push_back(&member);
                std::sort(sorted.begin(), sorted.end(), [](const auto* a, const auto* b) { return a->first < b->first; });
                out += '{';
                for (size_t i = 0; i < sorted.size(); ++i) {
                    if (i) out += ',';
                    write_string(out, sorted[i]->first);
                    out += ':';
                    sorted[i]->second.write(out);
                }
                out += '}';
                break;
            }
        }
    }

    static void write_string(std::string& out, const std::string& value) {
        out += '"';
        for (unsigned char c : value) {
            switch (c) {
                case '"': out += "\\\""; break;
                case '\\': out += "\\\\"; break;
                case '\n': out += "\\n"; break;
                case '\r': out += "\\r"; break;
                case '\t': out += "\\t"; break;
                default:
                    if (c < 0x20) {
                        char buffer[8];
                        std::snprintf(buffer, sizeof(buffer), "\\u%04x", static_cast<unsigned>(c));
                        out += buffer;
                    } else {
                        out += static_cast<char>(c);
                    }
            }
        }
        out += '"';
    }

    static void skip_space(const std::string& text, size_t& position) {
        while (position < text.size() &&
               (text[position] == ' ' || text[position] == '\t' || text[position] == '\r' || text[position] == '\n')) {
            ++position;
        }
    }

    static void append_utf8(std::string& out, unsigned code) {
        if (code < 0x80) {
            out += static_cast<char>(code);
        } else if (code < 0x800) {
            out += static_cast<char>(0xC0 | (code >> 6));
            out += static_cast<char>(0x80 | (code & 0x3F));
        } else if (code < 0x10000) {
            out += static_cast<char>(0xE0 | (code >> 12));
            out += static_cast<char>(0x80 | ((code >> 6) & 0x3F));
            out += static_cast<char>(0x80 | (code & 0x3F));
        } else {
            out += static_cast<char>(0xF0 | (code >> 18));
            out += static_cast<char>(0x80 | ((code >> 12) & 0x3F));
            out += static_cast<char>(0x80 | ((code >> 6) & 0x3F));
            out += static_cast<char>(0x80 | (code & 0x3F));
        }
    }

    static unsigned parse_hex4(const std::string& text, size_t& position) {
        if (position + 4 > text.size()) throw HelperError("stream header has a bad escape");
        unsigned code = 0;
        for (int i = 0; i < 4; ++i) {
            const char c = text[position++];
            code <<= 4;
            if (c >= '0' && c <= '9') code |= static_cast<unsigned>(c - '0');
            else if (c >= 'a' && c <= 'f') code |= static_cast<unsigned>(c - 'a' + 10);
            else if (c >= 'A' && c <= 'F') code |= static_cast<unsigned>(c - 'A' + 10);
            else throw HelperError("stream header has a bad escape");
        }
        return code;
    }

    static std::string parse_string(const std::string& text, size_t& position) {
        ++position;  // opening quote
        std::string out;
        while (position < text.size()) {
            const char c = text[position++];
            if (c == '"') return out;
            if (c != '\\') {
                out += c;
                continue;
            }
            if (position >= text.size()) break;
            const char escape = text[position++];
            switch (escape) {
                case '"': out += '"'; break;
                case '\\': out += '\\'; break;
                case '/': out += '/'; break;
                case 'b': out += '\b'; break;
                case 'f': out += '\f'; break;
                case 'n': out += '\n'; break;
                case 'r': out += '\r'; break;
                case 't': out += '\t'; break;
                case 'u': {
                    unsigned code = parse_hex4(text, position);
                    if (code >= 0xD800 && code < 0xDC00 && position + 6 <= text.size() && text[position] == '\\' &&
                        text[position + 1] == 'u') {
                        position += 2;
                        const unsigned low = parse_hex4(text, position);
                        code = 0x10000 + ((code - 0xD800) << 10) + (low - 0xDC00);
                    }
                    append_utf8(out, code);
                    break;
                }
                default: throw HelperError("stream header has a bad escape");
            }
        }
        throw HelperError("stream header has an unterminated string");
    }

    static Json parse_value(const std::string& text, size_t& position, int depth) {
        if (depth > 32) throw HelperError("stream header is nested too deeply");
        skip_space(text, position);
        if (position >= text.size()) throw HelperError("stream header ended early");
        const char c = text[position];
        if (c == '{') {
            ++position;
            Json result = object();
            skip_space(text, position);
            if (position < text.size() && text[position] == '}') {
                ++position;
                return result;
            }
            while (true) {
                skip_space(text, position);
                if (position >= text.size() || text[position] != '"') throw HelperError("stream header has a bad key");
                std::string key = parse_string(text, position);
                skip_space(text, position);
                if (position >= text.size() || text[position] != ':') throw HelperError("stream header lacks ':'");
                ++position;
                result[key] = parse_value(text, position, depth + 1);
                skip_space(text, position);
                if (position < text.size() && text[position] == ',') {
                    ++position;
                    continue;
                }
                if (position < text.size() && text[position] == '}') {
                    ++position;
                    return result;
                }
                throw HelperError("stream header has a bad object");
            }
        }
        if (c == '[') {
            ++position;
            Json result = array();
            skip_space(text, position);
            if (position < text.size() && text[position] == ']') {
                ++position;
                return result;
            }
            while (true) {
                result.push(parse_value(text, position, depth + 1));
                skip_space(text, position);
                if (position < text.size() && text[position] == ',') {
                    ++position;
                    continue;
                }
                if (position < text.size() && text[position] == ']') {
                    ++position;
                    return result;
                }
                throw HelperError("stream header has a bad array");
            }
        }
        if (c == '"') return Json(parse_string(text, position));
        if (text.compare(position, 4, "true") == 0) {
            position += 4;
            return Json(true);
        }
        if (text.compare(position, 5, "false") == 0) {
            position += 5;
            return Json(false);
        }
        if (text.compare(position, 4, "null") == 0) {
            position += 4;
            return Json();
        }
        const size_t start = position;
        bool fractional = false;
        while (position < text.size()) {
            const char d = text[position];
            if ((d >= '0' && d <= '9') || d == '-' || d == '+') {
                ++position;
            } else if (d == '.' || d == 'e' || d == 'E') {
                fractional = true;
                ++position;
            } else {
                break;
            }
        }
        if (start == position) throw HelperError("stream header has an unexpected character");
        const std::string token = text.substr(start, position - start);
        if (fractional) return Json(std::strtod(token.c_str(), nullptr));
        return Json(static_cast<long long>(std::strtoll(token.c_str(), nullptr, 10)));
    }

    Kind kind_ = Kind::Null;
    bool bool_ = false;
    int64_t integer_ = 0;
    double number_ = 0.0;
    std::string string_;
    std::vector<Json> items_;
    std::vector<std::pair<std::string, Json>> members_;
};

// MARK: - Pipes

void write_all(const void* data, size_t count) {
    const auto* bytes = static_cast<const uint8_t*>(data);
    size_t written = 0;
    while (written < count) {
        const unsigned chunk = static_cast<unsigned>(std::min<size_t>(count - written, size_t{1} << 24));
        const int result = _write(_fileno(stdout), bytes + written, chunk);
        if (result <= 0) throw HelperError("write failed: the reader closed the pipe");
        written += static_cast<size_t>(result);
    }
}

void print_json(const Json& value) {
    const std::string line = value.dump() + "\n";
    write_all(line.data(), line.size());
}

size_t read_exactly(void* data, size_t count) {
    auto* bytes = static_cast<uint8_t*>(data);
    size_t total = 0;
    while (total < count) {
        const unsigned chunk = static_cast<unsigned>(std::min<size_t>(count - total, size_t{1} << 24));
        const int result = _read(_fileno(stdin), bytes + total, chunk);
        if (result < 0) throw HelperError("read failed");
        if (result == 0) break;
        total += static_cast<size_t>(result);
    }
    return total;
}

std::string read_line() {
    std::string line;
    char c = 0;
    while (read_exactly(&c, 1) == 1 && c != '\n') {
        line += c;
        if (line.size() > 65536) throw HelperError("stream header is too long");
    }
    if (!line.empty() && line.back() == '\r') line.pop_back();
    return line;
}

struct FrameHeader {
    int64_t pts = 0;
    int32_t duration = 0;
    uint32_t length = 0;

    static constexpr size_t kSize = 16;

    void write() const {
        uint8_t bytes[kSize];
        for (int i = 0; i < 8; ++i) bytes[i] = static_cast<uint8_t>(static_cast<uint64_t>(pts) >> (8 * i));
        for (int i = 0; i < 4; ++i) bytes[8 + i] = static_cast<uint8_t>(static_cast<uint32_t>(duration) >> (8 * i));
        for (int i = 0; i < 4; ++i) bytes[12 + i] = static_cast<uint8_t>(length >> (8 * i));
        write_all(bytes, kSize);
    }

    static std::optional<FrameHeader> read() {
        uint8_t bytes[kSize];
        const size_t count = read_exactly(bytes, kSize);
        if (count == 0) return std::nullopt;
        if (count != kSize) throw HelperError("truncated frame header");
        FrameHeader header;
        uint64_t pts = 0;
        uint32_t duration = 0;
        uint32_t length = 0;
        for (int i = 7; i >= 0; --i) pts = (pts << 8) | bytes[i];
        for (int i = 3; i >= 0; --i) duration = (duration << 8) | bytes[8 + i];
        for (int i = 3; i >= 0; --i) length = (length << 8) | bytes[12 + i];
        header.pts = static_cast<int64_t>(pts);
        header.duration = static_cast<int32_t>(duration);
        header.length = length;
        return header;
    }
};

// MARK: - Arguments

struct Arguments {
    std::vector<std::string> positional;
    std::map<std::string, std::string> options;
    std::map<std::string, std::vector<std::string>> values;
    std::set<std::string> flags;

    Arguments(int argc, wchar_t** argv, int first) {
        static const std::set<std::string> kFlags = {"no-video", "no-audio", "no-reordering", "software"};
        for (int i = first; i < argc; ++i) {
            const std::string item = narrow(argv[i]);
            if (item.rfind("--", 0) != 0) {
                positional.push_back(item);
                continue;
            }
            const std::string name = item.substr(2);
            if (kFlags.count(name)) {
                flags.insert(name);
            } else if (i + 1 < argc) {
                const std::string value = narrow(argv[++i]);
                options[name] = value;
                values[name].push_back(value);
            } else {
                throw HelperError("missing value for --" + name);
            }
        }
    }

    // Refuses any option or flag the command does not read: an unknown one would
    // otherwise be ignored without a word (a mistyped or macOS-only option).
    void only(const std::string& command, const std::set<std::string>& known) const {
        for (const auto& option : options) {
            if (!known.count(option.first)) throw HelperError(command + " has no option --" + option.first);
        }
        for (const auto& name : flags) {
            if (!known.count(name)) throw HelperError(command + " has no option --" + name);
        }
    }

    bool flag(const std::string& name) const { return flags.count(name) != 0; }

    std::string text(const std::string& name, const std::string& fallback = "") const {
        const auto found = options.find(name);
        return found == options.end() ? fallback : found->second;
    }

    long long integer(const std::string& name, long long fallback) const {
        const auto found = options.find(name);
        if (found == options.end()) return fallback;
        char* end = nullptr;
        const long long value = std::strtoll(found->second.c_str(), &end, 10);
        if (end == found->second.c_str() || *end != '\0') throw HelperError("--" + name + " expects an integer");
        return value;
    }

    double number(const std::string& name, double fallback) const {
        const auto found = options.find(name);
        if (found == options.end()) return fallback;
        char* end = nullptr;
        const double value = std::strtod(found->second.c_str(), &end);
        if (end == found->second.c_str() || *end != '\0') throw HelperError("--" + name + " expects a number");
        return value;
    }
};

// MARK: - Media Foundation, loaded at run time

template <typename Function>
Function procedure(HMODULE module, const char* name) {
    // Through void(*)(), which every function pointer type may be cast to and from.
    return reinterpret_cast<Function>(reinterpret_cast<void (*)()>(GetProcAddress(module, name)));
}

struct MediaFoundation {
    decltype(&::MFStartup) Startup = nullptr;
    decltype(&::MFShutdown) Shutdown = nullptr;
    decltype(&::MFCreateAttributes) CreateAttributes = nullptr;
    decltype(&::MFCreateMediaType) CreateMediaType = nullptr;
    decltype(&::MFCreateMemoryBuffer) CreateMemoryBuffer = nullptr;
    decltype(&::MFCreateSample) CreateSample = nullptr;
    decltype(&::MFTEnumEx) TEnumEx = nullptr;
    decltype(&::MFCreateDXGIDeviceManager) CreateDXGIDeviceManager = nullptr;
    decltype(&::MFCreateSourceReaderFromURL) CreateSourceReaderFromURL = nullptr;
    decltype(&::MFCreateSinkWriterFromURL) CreateSinkWriterFromURL = nullptr;

    // Empty when loaded, otherwise why not.
    std::string load() {
        HMODULE plat = LoadLibraryExW(L"mfplat.dll", nullptr, LOAD_LIBRARY_SEARCH_SYSTEM32);
        HMODULE readwrite = LoadLibraryExW(L"mfreadwrite.dll", nullptr, LOAD_LIBRARY_SEARCH_SYSTEM32);
        if (plat == nullptr || readwrite == nullptr) {
            return "Media Foundation is not installed on this PC (mfplat.dll or mfreadwrite.dll is missing); "
                   "Windows N editions need the Media Feature Pack";
        }
        Startup = procedure<decltype(Startup)>(plat, "MFStartup");
        Shutdown = procedure<decltype(Shutdown)>(plat, "MFShutdown");
        CreateAttributes = procedure<decltype(CreateAttributes)>(plat, "MFCreateAttributes");
        CreateMediaType = procedure<decltype(CreateMediaType)>(plat, "MFCreateMediaType");
        CreateMemoryBuffer = procedure<decltype(CreateMemoryBuffer)>(plat, "MFCreateMemoryBuffer");
        CreateSample = procedure<decltype(CreateSample)>(plat, "MFCreateSample");
        TEnumEx = procedure<decltype(TEnumEx)>(plat, "MFTEnumEx");
        CreateDXGIDeviceManager = procedure<decltype(CreateDXGIDeviceManager)>(plat, "MFCreateDXGIDeviceManager");
        CreateSourceReaderFromURL = procedure<decltype(CreateSourceReaderFromURL)>(readwrite, "MFCreateSourceReaderFromURL");
        CreateSinkWriterFromURL = procedure<decltype(CreateSinkWriterFromURL)>(readwrite, "MFCreateSinkWriterFromURL");
        if (!Startup || !Shutdown || !CreateAttributes || !CreateMediaType || !CreateMemoryBuffer || !CreateSample ||
            !TEnumEx || !CreateDXGIDeviceManager || !CreateSourceReaderFromURL || !CreateSinkWriterFromURL) {
            return "this Windows version's Media Foundation lacks functions LocalSR needs (Windows 10 or later is required)";
        }
        return std::string();
    }
};

MediaFoundation mf;

// COM and Media Foundation for the life of one command.
class Session {
public:
    Session() {
        const std::string missing = mf.load();
        if (!missing.empty()) throw HelperError(missing);
        check(CoInitializeEx(nullptr, COINIT_MULTITHREADED), "CoInitializeEx");
        com_ = true;
        check(mf.Startup(MF_VERSION, MFSTARTUP_FULL), "MFStartup");
        started_ = true;
    }
    ~Session() {
        if (started_) mf.Shutdown();
        if (com_) CoUninitialize();
    }
    Session(const Session&) = delete;
    Session& operator=(const Session&) = delete;

private:
    bool com_ = false;
    bool started_ = false;
};

ComPtr<IMFAttributes> attributes(UINT32 size) {
    ComPtr<IMFAttributes> result;
    check(mf.CreateAttributes(&result, size), "MFCreateAttributes");
    return result;
}

ComPtr<IMFMediaType> media_type(const GUID& major, const GUID& subtype) {
    ComPtr<IMFMediaType> result;
    check(mf.CreateMediaType(&result), "MFCreateMediaType");
    result->SetGUID(MF_MT_MAJOR_TYPE, major);
    result->SetGUID(MF_MT_SUBTYPE, subtype);
    return result;
}

// How many transforms of a category handle this format; `hardware_only` counts only GPU ones.
UINT32 transform_count(const GUID& category, const GUID& major, const GUID& subtype, bool input, bool hardware_only) {
    MFT_REGISTER_TYPE_INFO info = {major, subtype};
    const UINT32 flags = MFT_ENUM_FLAG_SORTANDFILTER |
                         (hardware_only ? MFT_ENUM_FLAG_HARDWARE
                                        : (MFT_ENUM_FLAG_HARDWARE | MFT_ENUM_FLAG_SYNCMFT | MFT_ENUM_FLAG_ASYNCMFT));
    IMFActivate** found = nullptr;
    UINT32 count = 0;
    if (FAILED(mf.TEnumEx(category, flags, input ? &info : nullptr, input ? nullptr : &info, &found, &count))) return 0;
    for (UINT32 i = 0; i < count; ++i) found[i]->Release();
    CoTaskMemFree(found);
    return count;
}

// MARK: - Direct3D 11 adapter

struct Adapter {
    std::string name;
    UINT vendor = 0;
    UINT device = 0;
    LUID luid = {0, 0};
    unsigned long long memory = 0;

    Json json() const {
        Json result = Json::object();
        char luid_text[32];
        std::snprintf(luid_text, sizeof(luid_text), "%08lX%08lX", static_cast<unsigned long>(luid.HighPart),
                      static_cast<unsigned long>(luid.LowPart));
        char vendor_text[8];
        std::snprintf(vendor_text, sizeof(vendor_text), "%04x", vendor);
        result["name"] = name;
        result["vendor"] = std::string(vendor_text);
        result["luid"] = std::string(luid_text);
        result["dedicated_memory"] = memory;
        return result;
    }
};

struct Gpu {
    ComPtr<ID3D11Device> device;
    ComPtr<IMFDXGIDeviceManager> manager;
    Adapter adapter;
};

std::vector<std::pair<ComPtr<IDXGIAdapter1>, Adapter>> hardware_adapters() {
    std::vector<std::pair<ComPtr<IDXGIAdapter1>, Adapter>> result;
    ComPtr<IDXGIFactory1> factory;
    if (FAILED(CreateDXGIFactory1(IID_PPV_ARGS(&factory)))) return result;
    for (UINT index = 0;; ++index) {
        ComPtr<IDXGIAdapter1> adapter;
        if (factory->EnumAdapters1(index, &adapter) == DXGI_ERROR_NOT_FOUND) break;
        DXGI_ADAPTER_DESC1 desc = {};
        if (FAILED(adapter->GetDesc1(&desc))) continue;
        // Microsoft Basic Render Driver and WARP have no media engine.
        if ((desc.Flags & DXGI_ADAPTER_FLAG_SOFTWARE) != 0 || desc.VendorId == 0x1414) continue;
        Adapter info;
        info.name = narrow(desc.Description);
        info.vendor = desc.VendorId;
        info.device = desc.DeviceId;
        info.luid = desc.AdapterLuid;
        info.memory = desc.DedicatedVideoMemory;
        result.emplace_back(adapter, info);
    }
    return result;
}

std::string adapter_choice(const Arguments& args) {
    std::string choice = args.text("adapter", environment(L"LOCALSR_MEDIA_ADAPTER"));
    for (char& c : choice) {
        if (c >= 'A' && c <= 'Z') c = static_cast<char>(c - 'A' + 'a');
    }
    return choice.empty() ? "auto" : choice;
}

// The adapter the transforms run on, or none when the choice is "software" or no
// hardware adapter can create a video device.
std::optional<Gpu> open_gpu(const Arguments& args) {
    if (args.flag("software")) return std::nullopt;
    const std::string choice = adapter_choice(args);
    if (choice == "software" || choice == "none") return std::nullopt;
    auto adapters = hardware_adapters();
    if (adapters.empty()) return std::nullopt;
    size_t pick = 0;
    auto by_vendor = [&](UINT vendor) -> std::optional<size_t> {
        for (size_t i = 0; i < adapters.size(); ++i) {
            if (adapters[i].second.vendor == vendor) return i;
        }
        return std::nullopt;
    };
    if (choice == "intel" || choice == "amd" || choice == "nvidia" || choice == "qualcomm") {
        const UINT vendor = choice == "intel" ? 0x8086 : choice == "amd" ? 0x1002 : choice == "nvidia" ? 0x10de : 0x5143;
        pick = by_vendor(vendor).value_or(0);
    } else if (choice == "igpu") {
        // Integrated graphics: Intel when present, otherwise the adapter with the least own memory.
        if (auto intel = by_vendor(0x8086)) {
            pick = *intel;
        } else {
            for (size_t i = 1; i < adapters.size(); ++i) {
                if (adapters[i].second.memory < adapters[pick].second.memory) pick = i;
            }
        }
    } else if (choice == "dgpu") {
        for (size_t i = 1; i < adapters.size(); ++i) {
            if (adapters[i].second.memory > adapters[pick].second.memory) pick = i;
        }
    } else if (choice != "auto") {
        bool matched = false;
        if (choice.size() <= 2 && std::all_of(choice.begin(), choice.end(), [](char c) { return c >= '0' && c <= '9'; })) {
            const size_t index = static_cast<size_t>(std::stoul(choice));
            if (index < adapters.size()) {
                pick = index;
                matched = true;
            }
        } else {
            for (size_t i = 0; i < adapters.size(); ++i) {
                std::string luid = adapters[i].second.json()["luid"].text();
                for (char& c : luid) {
                    if (c >= 'A' && c <= 'Z') c = static_cast<char>(c - 'A' + 'a');
                }
                if (luid == choice) {
                    pick = i;
                    matched = true;
                }
            }
        }
        if (!matched) {
            std::fprintf(stderr, "localsr-media: no adapter matches \"%s\"; using the default one\n", choice.c_str());
        }
    }
    Gpu gpu;
    gpu.adapter = adapters[pick].second;
    const D3D_FEATURE_LEVEL levels[] = {D3D_FEATURE_LEVEL_11_1, D3D_FEATURE_LEVEL_11_0, D3D_FEATURE_LEVEL_10_1,
                                        D3D_FEATURE_LEVEL_10_0};
    HRESULT hr = D3D11CreateDevice(adapters[pick].first.Get(), D3D_DRIVER_TYPE_UNKNOWN, nullptr,
                                   D3D11_CREATE_DEVICE_VIDEO_SUPPORT | D3D11_CREATE_DEVICE_BGRA_SUPPORT, levels,
                                   static_cast<UINT>(std::size(levels)), D3D11_SDK_VERSION, &gpu.device, nullptr,
                                   nullptr);
    if (FAILED(hr)) return std::nullopt;
    ComPtr<ID3D10Multithread> multithread;
    if (SUCCEEDED(gpu.device.As(&multithread))) multithread->SetMultithreadProtected(TRUE);
    UINT token = 0;
    if (FAILED(mf.CreateDXGIDeviceManager(&token, &gpu.manager))) return std::nullopt;
    if (FAILED(gpu.manager->ResetDevice(gpu.device.Get(), token))) return std::nullopt;
    return gpu;
}

// MARK: - Colour tags

struct Named {
    const char* name;
    UINT32 value;
};

// FFmpeg's names, as LocalSR uses them, to Media Foundation's values. The first entry
// for a value is the name reported when decoding.
const Named kPrimaries[] = {
    {"bt709", MFVideoPrimaries_BT709},         {"bt470m", MFVideoPrimaries_BT470_2_SysM},
    {"bt470bg", MFVideoPrimaries_BT470_2_SysBG}, {"smpte170m", MFVideoPrimaries_SMPTE170M},
    {"smpte240m", MFVideoPrimaries_SMPTE240M}, {"bt2020", MFVideoPrimaries_BT2020},
    {"smpte431", MFVideoPrimaries_DCI_P3},     {"smpte170m", MFVideoPrimaries_SMPTE_C},
    {"bt470bg", MFVideoPrimaries_EBU3213},
};
const Named kTransfers[] = {
    {"bt709", MFVideoTransFunc_709},           {"gamma22", MFVideoTransFunc_22},
    {"gamma28", MFVideoTransFunc_28},          {"smpte240m", MFVideoTransFunc_240M},
    {"linear", MFVideoTransFunc_10},           {"iec61966-2-1", MFVideoTransFunc_sRGB},
    {"bt2020-10", MFVideoTransFunc_2020},      {"smpte2084", MFVideoTransFunc_2084},
    {"arib-std-b67", MFVideoTransFunc_HLG},    {"smpte170m", MFVideoTransFunc_709},
    {"bt2020-12", MFVideoTransFunc_2020},
};
const Named kMatrices[] = {
    {"bt709", MFVideoTransferMatrix_BT709},       {"smpte170m", MFVideoTransferMatrix_BT601},
    {"smpte240m", MFVideoTransferMatrix_SMPTE240M}, {"bt2020nc", MFVideoTransferMatrix_BT2020_10},
    {"bt2020nc", MFVideoTransferMatrix_BT2020_12}, {"bt470bg", MFVideoTransferMatrix_BT601},
    {"bt601", MFVideoTransferMatrix_BT601},
};

template <size_t N>
std::string name_of(const Named (&table)[N], UINT32 value) {
    for (const auto& entry : table) {
        if (entry.value == value) return entry.name;
    }
    return std::string();
}

template <size_t N>
std::optional<UINT32> value_of(const Named (&table)[N], const std::string& name) {
    for (const auto& entry : table) {
        if (name == entry.name) return entry.value;
    }
    return std::nullopt;
}

struct ColorTags {
    std::string primaries;
    std::string transfer;
    std::string matrix;
    bool full_range = false;

    bool bt709() const { return primaries == "bt709" && transfer == "bt709" && matrix == "bt709"; }

    Json json() const {
        Json result = Json::object();
        result["primaries"] = primaries;
        result["transfer"] = transfer;
        result["matrix"] = matrix;
        return result;
    }

    std::string hdr() const {
        if (transfer == "arib-std-b67") return "HLG";
        if (transfer == "smpte2084") return "PQ";
        return std::string();
    }
};

uint32_t big_endian(const std::vector<uint8_t>& bytes, size_t offset, size_t size) {
    uint32_t value = 0;
    for (size_t i = 0; i < size; ++i) value = (value << 8) | bytes[offset + i];
    return value;
}

// The MPEG-4 sink can drop colour attributes when generating the AVC sample
// description. Work with the actual ISO BMFF boxes, whose colour codes (H.273)
// differ from the Media Foundation enumeration values.
struct Mp4Box {
    size_t offset;
    size_t end;
};

std::optional<Mp4Box> find_mp4_box(const std::vector<uint8_t>& bytes, size_t start, size_t end,
                                   const char* type) {
    if (end > bytes.size()) return std::nullopt;
    while (start <= end && end - start >= 8) {
        const uint32_t size = big_endian(bytes, start, 4);
        if (size < 8 || size > end - start) return std::nullopt;
        if (std::memcmp(bytes.data() + start + 4, type, 4) == 0) return Mp4Box{start, start + size};
        start += size;
    }
    return std::nullopt;
}

std::optional<Mp4Box> avc_sample_entry(const std::vector<uint8_t>& bytes, Mp4Box stsd) {
    // stsd: box header, version/flags, entry count. VisualSampleEntry has
    // another 78 bytes of fixed fields before its child boxes.
    if (stsd.end - stsd.offset < 16) return std::nullopt;
    auto avc = find_mp4_box(bytes, stsd.offset + 16, stsd.end, "avc1");
    if (!avc) avc = find_mp4_box(bytes, stsd.offset + 16, stsd.end, "avc3");
    if (!avc || avc->end - avc->offset < 86) return std::nullopt;
    return avc;
}

std::optional<bool> mp4_bt709(const std::vector<uint8_t>& bytes, Mp4Box avc) {
    const auto colr = find_mp4_box(bytes, avc.offset + 86, avc.end, "colr");
    if (!colr || colr->end - colr->offset < 18) return std::nullopt;
    const size_t payload = colr->offset + 8;
    if (std::memcmp(bytes.data() + payload, "nclx", 4) != 0 || colr->end - colr->offset < 19 ||
        big_endian(bytes, payload + 4, 2) != 1 || big_endian(bytes, payload + 6, 2) != 1 ||
        big_endian(bytes, payload + 8, 2) != 1) return std::nullopt;
    return (bytes[payload + 10] & 0x80) != 0;
}

// Update the H.264 sample entry of a movie header generated by our own sink.
// The media data precedes moov, so growing the header leaves every chunk
// offset and all the encoded samples intact.
bool set_mp4_bt709(std::vector<uint8_t>& moov, bool full_range) {
    const auto root = find_mp4_box(moov, 0, moov.size(), "moov");
    if (!root || root->end != moov.size()) return false;
    size_t track_offset = root->offset + 8;
    while (const auto track = find_mp4_box(moov, track_offset, root->end, "trak")) {
        track_offset = track->end;
        std::vector<Mp4Box> parents{*root, *track};
        for (const char* type : {"mdia", "minf", "stbl", "stsd"}) {
            const auto child = find_mp4_box(moov, parents.back().offset + 8, parents.back().end, type);
            if (!child) break;
            parents.push_back(*child);
        }
        if (parents.size() != 6) continue;
        const auto avc = avc_sample_entry(moov, parents.back());
        if (!avc) continue;
        if (mp4_bt709(moov, *avc) == std::optional<bool>(full_range)) return true;
        parents.push_back(*avc);
        const auto previous = find_mp4_box(moov, avc->offset + 86, avc->end, "colr");
        const Mp4Box replace = previous.value_or(Mp4Box{avc->end, avc->end});
        const std::vector<uint8_t> colr = {
            0, 0, 0, 19, 'c', 'o', 'l', 'r', 'n', 'c', 'l', 'x',
            0, 1, 0, 1, 0, 1, static_cast<uint8_t>(full_range ? 0x80 : 0)
        };
        const int64_t delta = static_cast<int64_t>(colr.size()) - static_cast<int64_t>(replace.end - replace.offset);
        for (const auto& parent : parents) {
            const int64_t size = static_cast<int64_t>(parent.end - parent.offset) + delta;
            if (size > UINT32_MAX) return false;
        }
        moov.erase(moov.begin() + replace.offset, moov.begin() + replace.end);
        moov.insert(moov.begin() + replace.offset, colr.begin(), colr.end());
        for (const auto& parent : parents) {
            const uint32_t size = static_cast<uint32_t>(static_cast<int64_t>(parent.end - parent.offset) + delta);
            for (size_t i = 0; i < 4; ++i) moov[parent.offset + i] = static_cast<uint8_t>(size >> (24 - i * 8));
        }
        return true;
    }
    return false;
}

// Read just the movie header, seeking over mdat (including large, 64-bit boxes).
std::optional<std::streamoff> read_mp4_movie(std::istream& file, std::vector<uint8_t>& movie) {
    file.seekg(0, std::ios::end);
    const std::streamoff end = file.tellg();
    for (std::streamoff offset = 0; offset >= 0 && end - offset >= 8;) {
        std::vector<uint8_t> header(16);
        file.seekg(offset);
        if (!file.read(reinterpret_cast<char*>(header.data()), 8)) return std::nullopt;
        uint64_t size = big_endian(header, 0, 4);
        uint64_t header_size = 8;
        if (size == 1) {
            if (!file.read(reinterpret_cast<char*>(header.data() + 8), 8)) return std::nullopt;
            size = (static_cast<uint64_t>(big_endian(header, 8, 4)) << 32) | big_endian(header, 12, 4);
            header_size = 16;
        }
        if (size < header_size || size > static_cast<uint64_t>(end - offset)) return std::nullopt;
        if (std::memcmp(header.data() + 4, "moov", 4) == 0) {
            if (header_size != 8 || size > UINT32_MAX) return std::nullopt;
            movie.resize(static_cast<size_t>(size));
            file.seekg(offset);
            if (!file.read(reinterpret_cast<char*>(movie.data()), static_cast<std::streamsize>(movie.size()))) return std::nullopt;
            return offset;
        }
        offset += static_cast<std::streamoff>(size);
    }
    return std::nullopt;
}

struct Mp4AudioTrack {
    Mp4Box track;
    Mp4Box stsd;
    uint32_t id;
};

std::vector<Mp4AudioTrack> mp4_audio_tracks(const std::vector<uint8_t>& movie) {
    std::vector<Mp4AudioTrack> audio;
    const auto moov = find_mp4_box(movie, 0, movie.size(), "moov");
    if (!moov) return audio;
    size_t offset = moov->offset + 8;
    while (const auto track = find_mp4_box(movie, offset, moov->end, "trak")) {
        offset = track->end;
        const auto tkhd = find_mp4_box(movie, track->offset + 8, track->end, "tkhd");
        const auto mdia = find_mp4_box(movie, track->offset + 8, track->end, "mdia");
        if (!tkhd || tkhd->end - tkhd->offset < 12 || !mdia) continue;
        const size_t id_offset = tkhd->offset + (movie[tkhd->offset + 8] == 1 ? 28 : 20);
        if (id_offset + 4 > tkhd->end) continue;
        const auto hdlr = find_mp4_box(movie, mdia->offset + 8, mdia->end, "hdlr");
        if (!hdlr || hdlr->end - hdlr->offset < 20 ||
            std::memcmp(movie.data() + hdlr->offset + 16, "soun", 4) != 0) continue;
        const auto minf = find_mp4_box(movie, mdia->offset + 8, mdia->end, "minf");
        if (!minf) continue;
        const auto stbl = find_mp4_box(movie, minf->offset + 8, minf->end, "stbl");
        if (!stbl) continue;
        const auto stsd = find_mp4_box(movie, stbl->offset + 8, stbl->end, "stsd");
        if (stsd) audio.push_back({*track, *stsd, big_endian(movie, id_offset, 4)});
    }
    return audio;
}

// Store audio trak boxes in the writer's stream identifier order, even when
// the sink enumerates them differently. Dynamically added streams normally
// receive increasing IDs; use the actual sink identifiers when available.
void order_mp4_audio(std::vector<uint8_t>& movie, const std::vector<uint32_t>& ids) {
    const auto slots = mp4_audio_tracks(movie);
    auto tracks = slots;
    const bool have_ids = ids.size() == slots.size() &&
        std::all_of(slots.begin(), slots.end(), [&](const Mp4AudioTrack& track) {
            return std::find(ids.begin(), ids.end(), track.id) != ids.end();
        });
    std::stable_sort(tracks.begin(), tracks.end(), [&](const Mp4AudioTrack& a, const Mp4AudioTrack& b) {
        if (!have_ids) return a.id < b.id;
        return std::find(ids.begin(), ids.end(), a.id) < std::find(ids.begin(), ids.end(), b.id);
    });
    std::vector<uint8_t> ordered;
    ordered.reserve(movie.size());
    size_t offset = 0;
    for (size_t i = 0; i < slots.size(); ++i) {
        ordered.insert(ordered.end(), movie.begin() + offset, movie.begin() + slots[i].track.offset);
        ordered.insert(ordered.end(), movie.begin() + tracks[i].track.offset, movie.begin() + tracks[i].track.end);
        offset = slots[i].track.end;
    }
    ordered.insert(ordered.end(), movie.begin() + offset, movie.end());
    movie.swap(ordered);
}

int64_t rescale(int64_t value, int64_t from, int64_t to) {
    // value * to / from, rounded half away from zero, without overflow for real timestamps.
    const long double exact = static_cast<long double>(value) * to / from;
    return static_cast<int64_t>(exact < 0 ? exact - 0.5L : exact + 0.5L);
}

uint64_t big_endian64(const std::vector<uint8_t>& bytes, size_t offset) {
    return (static_cast<uint64_t>(big_endian(bytes, offset, 4)) << 32) | big_endian(bytes, offset + 4, 4);
}

void put_big_endian(std::vector<uint8_t>& bytes, size_t offset, uint64_t value, size_t size) {
    for (size_t i = 0; i < size; ++i) bytes[offset + i] = static_cast<uint8_t>(value >> (8 * (size - 1 - i)));
}

// Put `replacement` where `target` is and correct the sizes of its enclosing boxes.
bool replace_mp4_box(std::vector<uint8_t>& bytes, const std::vector<Mp4Box>& parents, Mp4Box target,
                     const std::vector<uint8_t>& replacement) {
    const int64_t delta = static_cast<int64_t>(replacement.size()) - static_cast<int64_t>(target.end - target.offset);
    for (const auto& parent : parents) {
        if (static_cast<int64_t>(parent.end - parent.offset) + delta > UINT32_MAX) return false;
    }
    bytes.erase(bytes.begin() + target.offset, bytes.begin() + target.end);
    bytes.insert(bytes.begin() + target.offset, replacement.begin(), replacement.end());
    for (const auto& parent : parents) {
        put_big_endian(bytes, parent.offset, static_cast<uint64_t>(static_cast<int64_t>(parent.end - parent.offset) + delta), 4);
    }
    return true;
}

// A top-level box of a file: where it starts and how long it is.
struct FileBox {
    char type[4];
    uint64_t offset;
    uint64_t size;
};

std::vector<FileBox> file_boxes(std::istream& file) {
    std::vector<FileBox> boxes;
    file.seekg(0, std::ios::end);
    const uint64_t end = static_cast<uint64_t>(file.tellg());
    for (uint64_t offset = 0; end - offset >= 8;) {
        std::vector<uint8_t> header(16);
        file.seekg(static_cast<std::streamoff>(offset));
        if (!file.read(reinterpret_cast<char*>(header.data()), 8)) throw HelperError("unreadable MP4 box");
        uint64_t size = big_endian(header, 0, 4);
        if (size == 1) {
            if (!file.read(reinterpret_cast<char*>(header.data() + 8), 8)) throw HelperError("unreadable MP4 box");
            size = big_endian64(header, 8);
        } else if (size == 0) {
            size = end - offset;
        }
        if (size < 8 || size > end - offset) throw HelperError("damaged MP4 box");
        FileBox box{{}, offset, size};
        std::memcpy(box.type, header.data() + 4, 4);
        boxes.push_back(box);
        offset += size;
    }
    return boxes;
}

void copy_bytes(std::istream& from, uint64_t offset, uint64_t size, std::ostream& to) {
    std::vector<char> buffer(1 << 20);
    from.seekg(static_cast<std::streamoff>(offset));
    while (size > 0) {
        const auto chunk = static_cast<std::streamsize>(std::min<uint64_t>(size, buffer.size()));
        if (!from.read(buffer.data(), chunk) || !to.write(buffer.data(), chunk)) throw HelperError("copying media data failed");
        size -= static_cast<uint64_t>(chunk);
    }
}

// A box's timescale and duration fields (mvhd and mdhd share the layout).
struct Timing {
    size_t duration;  // offset of the duration field
    size_t width;     // 4 or 8 bytes
    uint32_t timescale;
};

Timing header_timing(const std::vector<uint8_t>& bytes, Mp4Box box) {
    const bool wide = bytes[box.offset + 8] == 1;
    return wide ? Timing{box.offset + 32, 8, big_endian(bytes, box.offset + 28, 4)}
                : Timing{box.offset + 24, 4, big_endian(bytes, box.offset + 20, 4)};
}

uint64_t read_field(const std::vector<uint8_t>& bytes, size_t offset, size_t width) {
    return width == 8 ? big_endian64(bytes, offset) : big_endian(bytes, offset, 4);
}

// One audio trak of a soundtrack-only movie, made ready for the picture's movie: its
// track number, its durations in the picture's movie timescale, and its chunk offsets
// where its media data lands in the output.
template <typename Shift>
std::vector<uint8_t> moved_audio_track(std::vector<uint8_t> track, uint32_t id, uint32_t from_scale, uint32_t to_scale,
                                       Shift shift, uint64_t& duration) {
    const Mp4Box trak{0, track.size()};
    const auto tkhd = find_mp4_box(track, 8, trak.end, "tkhd");
    if (!tkhd || tkhd->end - tkhd->offset < 32) throw HelperError("the soundtrack has no track header");
    const bool wide = track[tkhd->offset + 8] == 1;
    put_big_endian(track, tkhd->offset + (wide ? 28 : 20), id, 4);
    const size_t length_at = tkhd->offset + (wide ? 36 : 28);
    const uint64_t length = static_cast<uint64_t>(
        rescale(static_cast<int64_t>(read_field(track, length_at, wide ? 8 : 4)), from_scale, to_scale));
    if (!wide && length > UINT32_MAX) throw HelperError("the soundtrack is too long for its track header");
    put_big_endian(track, length_at, length, wide ? 8 : 4);
    duration = length;
    if (const auto edts = find_mp4_box(track, 8, trak.end, "edts")) {
        if (const auto elst = find_mp4_box(track, edts->offset + 8, edts->end, "elst")) {
            const bool wide_list = track[elst->offset + 8] == 1;
            const size_t entry = wide_list ? 20 : 12;
            const uint32_t count = big_endian(track, elst->offset + 12, 4);
            if (elst->end - elst->offset < 16 + size_t{count} * entry) throw HelperError("damaged soundtrack edit list");
            for (uint32_t i = 0; i < count; ++i) {
                const size_t at = elst->offset + 16 + size_t{i} * entry;
                const auto value = static_cast<int64_t>(read_field(track, at, wide_list ? 8 : 4));
                put_big_endian(track, at, static_cast<uint64_t>(rescale(value, from_scale, to_scale)), wide_list ? 8 : 4);
            }
        }
    }
    std::vector<Mp4Box> parents{trak};
    for (const char* type : {"mdia", "minf", "stbl"}) {
        const auto child = find_mp4_box(track, parents.back().offset + 8, parents.back().end, type);
        if (!child) throw HelperError("the soundtrack has no sample table");
        parents.push_back(*child);
    }
    const Mp4Box stbl = parents.back();
    auto offsets = find_mp4_box(track, stbl.offset + 8, stbl.end, "stco");
    const bool large = !offsets;
    if (large) offsets = find_mp4_box(track, stbl.offset + 8, stbl.end, "co64");
    if (!offsets || offsets->end - offsets->offset < 16) throw HelperError("the soundtrack has no chunk offsets");
    const uint32_t count = big_endian(track, offsets->offset + 12, 4);
    const size_t width = large ? 8 : 4;
    if (offsets->end - offsets->offset < 16 + size_t{count} * width) throw HelperError("damaged soundtrack chunk offsets");
    std::vector<uint64_t> moved;
    for (uint32_t i = 0; i < count; ++i) moved.push_back(shift(read_field(track, offsets->offset + 16 + i * width, width)));
    // Behind a picture of more than 4 GB, the offsets need the 64-bit table.
    const bool wide_offsets = large || std::any_of(moved.begin(), moved.end(), [](uint64_t at) { return at > UINT32_MAX; });
    std::vector<uint8_t> table(16 + moved.size() * (wide_offsets ? 8 : 4));
    put_big_endian(table, 0, table.size(), 4);
    std::memcpy(table.data() + 4, wide_offsets ? "co64" : "stco", 4);
    put_big_endian(table, 12, count, 4);
    for (size_t i = 0; i < moved.size(); ++i) put_big_endian(table, 16 + i * (wide_offsets ? 8 : 4), moved[i], wide_offsets ? 8 : 4);
    if (!replace_mp4_box(track, parents, *offsets, table)) throw HelperError("the soundtrack track is too large");
    return track;
}

// Reopen only after Finalize and release of the URL sink. The standard MP4
// sink writes moov at EOF, so no encoded samples or their offsets need moving.
template <typename Change>
bool rewrite_mp4_movie(const std::filesystem::path& path, Change change) {
    std::fstream file(path, std::ios::binary | std::ios::in | std::ios::out);
    std::vector<uint8_t> movie;
    const auto offset = read_mp4_movie(file, movie);
    if (!offset) return false;
    const size_t size = movie.size();
    file.seekg(0, std::ios::end);
    if (file.tellg() - *offset != static_cast<std::streamoff>(size)) return false;
    if (!change(movie)) return false;
    file.seekp(*offset);
    file.write(reinterpret_cast<const char*>(movie.data()), static_cast<std::streamsize>(movie.size()));
    file.close();
    if (!file) return false;
    if (movie.size() < size) {
        std::error_code error;
        std::filesystem::resize_file(path, static_cast<uint64_t>(*offset) + movie.size(), error);
        if (error) return false;
    }
    return true;
}

bool write_mp4_metadata(const std::filesystem::path& path, std::optional<bool> bt709,
                        bool multiple_audio, const std::vector<uint32_t>& audio_ids) {
    return rewrite_mp4_movie(path, [&](std::vector<uint8_t>& movie) {
        if (bt709 && !set_mp4_bt709(movie, *bt709)) return false;
        if (multiple_audio) order_mp4_audio(movie, audio_ids);
        return true;
    });
}

std::vector<uint8_t> mp4_description(IMFMediaType* type) {
    UINT8* data = nullptr;
    UINT32 size = 0;
    if (FAILED(type->GetAllocatedBlob(MF_MT_MPEG4_SAMPLE_DESCRIPTION, &data, &size)) || !data) return {};
    const std::unique_ptr<UINT8, decltype(&CoTaskMemFree)> owned(data, &CoTaskMemFree);
    return std::vector<uint8_t>(data, data + size);
}

ColorTags color_tags(IMFMediaType* type) {
    ColorTags tags;
    tags.primaries = name_of(kPrimaries, MFGetAttributeUINT32(type, MF_MT_VIDEO_PRIMARIES, 0));
    tags.transfer = name_of(kTransfers, MFGetAttributeUINT32(type, MF_MT_TRANSFER_FUNCTION, 0));
    tags.matrix = name_of(kMatrices, MFGetAttributeUINT32(type, MF_MT_YUV_MATRIX, 0));
    tags.full_range = MFGetAttributeUINT32(type, MF_MT_VIDEO_NOMINAL_RANGE, MFNominalRange_16_235) == MFNominalRange_0_255;
    // The native compressed media type may omit the container's colour
    // information. Prefer an explicit BT.709 AVC sample-entry declaration.
    const auto description = mp4_description(type);
    const auto stsd = find_mp4_box(description, 0, description.size(), "stsd");
    if (stsd) {
        if (const auto avc = avc_sample_entry(description, *stsd)) {
            if (const auto range = mp4_bt709(description, *avc)) {
                tags.primaries = tags.transfer = tags.matrix = "bt709";
                tags.full_range = *range;
            }
        }
    }
    return tags;
}

void apply_color(IMFMediaType* type, const ColorTags& tags, const std::string& hdr) {
    if (hdr == "HLG" || hdr == "PQ") {
        type->SetUINT32(MF_MT_VIDEO_PRIMARIES, MFVideoPrimaries_BT2020);
        type->SetUINT32(MF_MT_TRANSFER_FUNCTION, hdr == "HLG" ? MFVideoTransFunc_HLG : MFVideoTransFunc_2084);
        type->SetUINT32(MF_MT_YUV_MATRIX, MFVideoTransferMatrix_BT2020_10);
    } else {
        if (auto value = value_of(kPrimaries, tags.primaries)) type->SetUINT32(MF_MT_VIDEO_PRIMARIES, *value);
        if (auto value = value_of(kTransfers, tags.transfer)) type->SetUINT32(MF_MT_TRANSFER_FUNCTION, *value);
        if (auto value = value_of(kMatrices, tags.matrix)) type->SetUINT32(MF_MT_YUV_MATRIX, *value);
    }
    type->SetUINT32(MF_MT_VIDEO_NOMINAL_RANGE, tags.full_range ? MFNominalRange_0_255 : MFNominalRange_16_235);
}

// MARK: - Formats

std::string four_cc(const GUID& subtype) {
    // Media Foundation's video and many audio subtypes are FourCC-based GUIDs.
    std::string text;
    for (int i = 0; i < 4; ++i) {
        const char c = static_cast<char>((subtype.Data1 >> (8 * i)) & 0xFF);
        if (c >= 0x20 && c < 0x7F) text += c;
    }
    while (!text.empty() && text.back() == ' ') text.pop_back();
    for (char& c : text) {
        if (c >= 'A' && c <= 'Z') c = static_cast<char>(c - 'A' + 'a');
    }
    return text.empty() ? "unknown" : text;
}

// The codec names the macOS helper reports (ISO base media sample entries).
std::string video_codec_name(const GUID& subtype) {
    if (subtype == MFVideoFormat_H264 || subtype == MFVideoFormat_H264_ES) return "avc1";
    if (subtype == MFVideoFormat_HEVC || subtype == MFVideoFormat_HEVC_ES) return "hvc1";
    if (subtype == MFVideoFormat_AV1) return "av01";
    if (subtype == MFVideoFormat_VP90) return "vp09";
    if (subtype == MFVideoFormat_VP80) return "vp08";
    if (subtype == MFVideoFormat_MP4V || subtype == MFVideoFormat_M4S2) return "mp4v";
    if (subtype == MFVideoFormat_MJPG) return "jpeg";
    return four_cc(subtype);
}

std::string audio_codec_name(const GUID& subtype) {
    if (subtype == MFAudioFormat_AAC || subtype == kRawAac) return "aac";
    if (subtype == MFAudioFormat_PCM || subtype == MFAudioFormat_Float) return "lpcm";
    if (subtype == MFAudioFormat_MP3 || subtype == MFAudioFormat_MPEG) return ".mp3";
    if (subtype == MFAudioFormat_Dolby_AC3) return "ac-3";
    if (subtype == MFAudioFormat_Dolby_DDPlus) return "ec-3";
    if (subtype == MFAudioFormat_ALAC) return "alac";
    if (subtype == MFAudioFormat_FLAC) return "flac";
    if (subtype == MFAudioFormat_Opus) return "opus";
    return four_cc(subtype);
}

struct Layout {
    std::string name;
    GUID subtype;
    size_t bytes_per_sample;

    static Layout from(const std::string& name) {
        if (name == "nv12") return Layout{name, MFVideoFormat_NV12, 1};
        if (name == "p010le") return Layout{name, MFVideoFormat_P010, 2};
        throw HelperError("unsupported frame format " + name + "; Windows takes nv12 or p010le");
    }

    size_t luma_row(UINT32 width) const { return width * bytes_per_sample; }
    size_t chroma_row(UINT32 width) const { return ((width + 1) / 2) * 2 * bytes_per_sample; }
    size_t payload(UINT32 width, UINT32 height) const {
        return luma_row(width) * height + chroma_row(width) * ((height + 1) / 2);
    }
};

std::pair<UINT32, UINT32> frame_rate(double fps) {
    if (!(fps > 0.0)) fps = 30.0;
    const double ntsc = fps * 1001.0 / 1000.0;
    if (std::fabs(ntsc - std::round(ntsc)) < 0.001 && std::fabs(fps - std::round(fps)) > 0.001) {
        return {static_cast<UINT32>(std::llround(ntsc)) * 1000u, 1001u};
    }
    if (std::fabs(fps - std::round(fps)) < 0.0005) return {static_cast<UINT32>(std::llround(fps)), 1u};
    return {static_cast<UINT32>(std::llround(fps * 1000.0)), 1000u};
}

// MARK: - Reading

ComPtr<IMFSourceReader> open_reader(const std::string& path, const Gpu* gpu, bool processing) {
    ComPtr<IMFAttributes> attrs = attributes(4);
    if (gpu != nullptr) {
        attrs->SetUnknown(MF_SOURCE_READER_D3D_MANAGER, gpu->manager.Get());
        attrs->SetUINT32(MF_READWRITE_ENABLE_HARDWARE_TRANSFORMS, TRUE);
    } else {
        attrs->SetUINT32(MF_SOURCE_READER_DISABLE_DXVA, TRUE);
    }
    if (processing) attrs->SetUINT32(MF_SOURCE_READER_ENABLE_ADVANCED_VIDEO_PROCESSING, TRUE);
    ComPtr<IMFSourceReader> reader;
    check(mf.CreateSourceReaderFromURL(widen(path).c_str(), attrs.Get(), &reader), "opening " + path);
    return reader;
}

bool aperture(IMFMediaType* type, MFVideoArea& area) {
    UINT32 size = 0;
    for (const GUID* key : {&MF_MT_MINIMUM_DISPLAY_APERTURE, &MF_MT_GEOMETRIC_APERTURE, &MF_MT_PAN_SCAN_APERTURE}) {
        if (SUCCEEDED(type->GetBlob(*key, reinterpret_cast<UINT8*>(&area), sizeof(area), &size)) &&
            size == sizeof(area) && area.Area.cx > 0 && area.Area.cy > 0) {
            return true;
        }
    }
    return false;
}

struct VideoInfo {
    DWORD stream = 0;
    std::string codec;
    GUID subtype = GUID{};
    UINT32 width = 0;
    UINT32 height = 0;
    UINT32 sar_n = 1;
    UINT32 sar_d = 1;
    ColorTags color;
    int bit_depth = 8;
    int rotation = 0;
    double fps = 0.0;
    double duration = 0.0;
    bool decodable = false;

    bool ten_bit() const { return bit_depth > 8 || !color.hdr().empty(); }

    Json transform() const {
        // The display matrix [a, b, c, d] AVFoundation reports: Media Foundation's
        // rotation is counter-clockwise, which a clockwise display rotation undoes.
        const double radians = rotation * 3.14159265358979323846 / 180.0;
        const double a = std::round(std::cos(radians));
        const double b = std::round(std::sin(radians));
        Json result = Json::array();
        result.push(a);
        result.push(b);
        result.push(-b);
        result.push(a);
        return result;
    }

    int frames() const { return fps > 0 ? static_cast<int>(std::llround(duration * fps)) : 0; }

    Json json() const {
        Json result = Json::object();
        Json sar = Json::array();
        sar.push(sar_n);
        sar.push(sar_d);
        result["codec"] = codec;
        result["width"] = width;
        result["height"] = height;
        result["sar"] = sar;
        result["bit_depth"] = bit_depth;
        result["color"] = color.json();
        result["full_range"] = color.full_range;
        result["hdr"] = color.hdr();
        result["rotation"] = rotation;
        result["mirrored"] = false;
        result["nominal_fps"] = fps;
        result["transform"] = transform();
        result["timescale"] = kDecodeTimescale;
        result["duration"] = duration;
        result["decodable"] = decodable;
        result["frames"] = frames();
        return result;
    }
};

struct AudioInfo {
    DWORD stream = 0;
    std::optional<DWORD> track_id;
    std::vector<uint8_t> description;
    std::string codec;
    UINT32 sample_rate = 0;
    UINT32 channels = 0;
    std::string language;
    bool decodable = false;

    Json json() const {
        Json result = Json::object();
        result["codec"] = codec;
        result["sample_rate"] = static_cast<double>(sample_rate);
        result["channels"] = channels;
        result["decodable"] = decodable;
        if (!language.empty()) result["language"] = language;
        return result;
    }
};

struct AssetInfo {
    bool readable = false;
    double duration = 0.0;
    std::optional<VideoInfo> video;
    std::vector<AudioInfo> audio;
    int subtitles = 0;
};

ComPtr<IMFMediaType> pcm_request(UINT32 channels) {
    ComPtr<IMFMediaType> type = media_type(MFMediaType_Audio, MFAudioFormat_PCM);
    type->SetUINT32(MF_MT_AUDIO_BITS_PER_SAMPLE, 16);
    if (channels) type->SetUINT32(MF_MT_AUDIO_NUM_CHANNELS, channels);
    return type;
}

bool accepts(IMFSourceReader* reader, DWORD stream, IMFMediaType* type) {
    return SUCCEEDED(reader->SetCurrentMediaType(stream, nullptr, type));
}

void order_audio_by_mp4_tracks(const std::string& path, std::vector<AudioInfo>& audio) {
    if (audio.size() < 2 || std::any_of(audio.begin(), audio.end(),
                                      [](const AudioInfo& item) { return item.description.empty(); })) return;
    std::ifstream file(std::filesystem::path(widen(path)), std::ios::binary);
    std::vector<uint8_t> movie;
    if (!read_mp4_movie(file, movie)) return;
    const auto tracks = mp4_audio_tracks(movie);
    if (tracks.size() != audio.size()) return;
    // MP4 sources may assign their own stream identifiers. Match the actual
    // sample descriptions too. Use identifiers to distinguish equal
    // descriptions only when the whole set agrees with the file's track IDs.
    const auto same_description = [&](const AudioInfo& item, const Mp4AudioTrack& track) {
        return std::equal(item.description.begin(), item.description.end(),
                          movie.begin() + track.stsd.offset, movie.begin() + track.stsd.end);
    };
    const bool have_ids = std::all_of(tracks.begin(), tracks.end(), [&](const Mp4AudioTrack& track) {
        return std::any_of(audio.begin(), audio.end(), [&](const AudioInfo& item) {
            return item.track_id == track.id && same_description(item, track);
        });
    });
    auto remaining = audio;
    std::vector<AudioInfo> ordered;
    for (const auto& track : tracks) {
        auto found = std::find_if(remaining.begin(), remaining.end(), [&](const AudioInfo& item) {
            return (!have_ids || item.track_id == track.id) && same_description(item, track);
        });
        if (found == remaining.end()) return;
        ordered.push_back(std::move(*found));
        remaining.erase(found);
    }
    audio.swap(ordered);
}

AssetInfo inspect(const std::string& path, const Gpu* gpu = nullptr) {
    AssetInfo info;
    if (GetFileAttributesW(widen(path).c_str()) == INVALID_FILE_ATTRIBUTES) throw HelperError("cannot read " + path);
    ComPtr<IMFSourceReader> reader;
    try {
        reader = open_reader(path, gpu, false);
    } catch (const HelperError&) {
        return info;
    }
    info.readable = true;
    PROPVARIANT value;
    PropVariantInit(&value);
    if (SUCCEEDED(reader->GetPresentationAttribute(MF_SOURCE_READER_MEDIASOURCE, MF_PD_DURATION, &value)) &&
        value.vt == VT_UI8) {
        info.duration = static_cast<double>(value.uhVal.QuadPart) / kTicksPerSecond;
    }
    PropVariantClear(&value);
    ComPtr<IMFMediaSource> source;
    ComPtr<IMFPresentationDescriptor> presentation;
    if (SUCCEEDED(reader->GetServiceForStream(MF_SOURCE_READER_MEDIASOURCE, GUID{},
                                               IID_PPV_ARGS(&source)))) {
        source->CreatePresentationDescriptor(&presentation);
    }
    for (DWORD stream = 0;; ++stream) {
        ComPtr<IMFMediaType> native;
        const HRESULT hr = reader->GetNativeMediaType(stream, 0, &native);
        if (hr == MF_E_INVALIDSTREAMNUMBER) break;
        if (FAILED(hr)) continue;
        GUID major = GUID{};
        GUID subtype = GUID{};
        native->GetGUID(MF_MT_MAJOR_TYPE, &major);
        native->GetGUID(MF_MT_SUBTYPE, &subtype);
        if (major == MFMediaType_Video && !info.video) {
            VideoInfo video;
            video.stream = stream;
            video.subtype = subtype;
            video.codec = video_codec_name(subtype);
            UINT32 width = 0;
            UINT32 height = 0;
            MFGetAttributeSize(native.Get(), MF_MT_FRAME_SIZE, &width, &height);
            MFVideoArea area = {};
            if (aperture(native.Get(), area)) {
                width = static_cast<UINT32>(area.Area.cx);
                height = static_cast<UINT32>(area.Area.cy);
            }
            video.width = width;
            video.height = height;
            UINT32 numerator = 0;
            UINT32 denominator = 0;
            if (SUCCEEDED(MFGetAttributeRatio(native.Get(), MF_MT_PIXEL_ASPECT_RATIO, &numerator, &denominator)) &&
                numerator > 0 && denominator > 0) {
                video.sar_n = numerator;
                video.sar_d = denominator;
            }
            if (SUCCEEDED(MFGetAttributeRatio(native.Get(), MF_MT_FRAME_RATE, &numerator, &denominator)) &&
                denominator > 0) {
                video.fps = static_cast<double>(numerator) / denominator;
            }
            video.color = color_tags(native.Get());
            video.rotation = static_cast<int>(MFGetAttributeUINT32(native.Get(), MF_MT_VIDEO_ROTATION, 0) % 360);
            video.duration = info.duration;
            const UINT32 profile = MFGetAttributeUINT32(native.Get(), MF_MT_MPEG2_PROFILE, 0);
            if ((subtype == MFVideoFormat_HEVC && profile == kHevcProfileMain10) ||
                (subtype == MFVideoFormat_H264 && profile >= 110)) {
                video.bit_depth = 10;
            }
            // Whether a decoder exists, and what it outputs: 8-bit decoders refuse P010.
            if (video.ten_bit()) {
                video.bit_depth = 10;
                video.decodable = accepts(reader.Get(), stream, media_type(MFMediaType_Video, MFVideoFormat_P010).Get());
            }
            if (!video.decodable && !video.ten_bit() &&
                accepts(reader.Get(), stream, media_type(MFMediaType_Video, MFVideoFormat_NV12).Get())) {
                video.decodable = true;
            }
            if (!video.decodable && accepts(reader.Get(), stream, media_type(MFMediaType_Video, MFVideoFormat_P010).Get())) {
                video.decodable = true;
                video.bit_depth = 10;
            }
            if (!video.decodable && video.bit_depth == 8) {
                // A decoder that writes another layout still counts: decode converts it.
                try {
                    ComPtr<IMFSourceReader> converting = open_reader(path, nullptr, true);
                    video.decodable =
                        accepts(converting.Get(), stream, media_type(MFMediaType_Video, MFVideoFormat_NV12).Get());
                } catch (const HelperError&) {
                    video.decodable = false;
                }
            }
            if (video.ten_bit()) video.bit_depth = 10;
            info.video = video;
        } else if (major == MFMediaType_Audio) {
            AudioInfo audio;
            audio.stream = stream;
            // MPEG-4 track identifiers are independent of the source reader's
            // enumeration order. Keep the reader index for ReadSample.
            audio.description = mp4_description(native.Get());
            if (presentation && !audio.description.empty()) {
                BOOL selected = FALSE;
                ComPtr<IMFStreamDescriptor> descriptor;
                DWORD id = 0;
                if (SUCCEEDED(presentation->GetStreamDescriptorByIndex(stream, &selected, &descriptor)) &&
                    SUCCEEDED(descriptor->GetStreamIdentifier(&id))) audio.track_id = id;
            }
            audio.codec = audio_codec_name(subtype);
            audio.sample_rate = MFGetAttributeUINT32(native.Get(), MF_MT_AUDIO_SAMPLES_PER_SECOND, 0);
            audio.channels = MFGetAttributeUINT32(native.Get(), MF_MT_AUDIO_NUM_CHANNELS, 0);
            audio.decodable = accepts(reader.Get(), stream, pcm_request(0).Get());
            PROPVARIANT language;
            PropVariantInit(&language);
            if (SUCCEEDED(reader->GetPresentationAttribute(stream, MF_SD_LANGUAGE, &language)) &&
                language.vt == VT_LPWSTR) {
                audio.language = narrow(language.pwszVal);
            }
            PropVariantClear(&language);
            info.audio.push_back(audio);
        } else if (major == MFMediaType_SAMI || major == kMediaTypeSubtitle) {
            ++info.subtitles;
        }
    }
    order_audio_by_mp4_tracks(path, info.audio);
    return info;
}

// MARK: - WAV files

class WavWriter {
public:
    // A nonzero `mask` (WAVE speaker bits) writes WAVE_FORMAT_EXTENSIBLE, so readers take
    // surround as the layout it is rather than guessing from the channel count.
    WavWriter(const std::string& path, UINT32 rate, UINT32 channels, UINT32 mask = 0)
        : out_(std::filesystem::path(widen(path)), std::ios::binary | std::ios::trunc),
          rate_(rate),
          channels_(channels),
          mask_(mask) {
        if (!out_) throw HelperError("cannot create " + path);
        header(0);
    }

    void write(const uint8_t* data, size_t size) {
        out_.write(reinterpret_cast<const char*>(data), static_cast<std::streamsize>(size));
        bytes_ += size;
        if (!out_) throw HelperError("writing the soundtrack failed (disk full?)");
    }

    void finish() {
        out_.seekp(0);
        header(static_cast<uint32_t>(std::min<uint64_t>(bytes_, 0xFFFFFFF0u)));
        out_.close();
    }

    uint64_t bytes() const { return bytes_; }

private:
    void put32(uint32_t value) {
        const char bytes[4] = {static_cast<char>(value & 0xFF), static_cast<char>((value >> 8) & 0xFF),
                               static_cast<char>((value >> 16) & 0xFF), static_cast<char>((value >> 24) & 0xFF)};
        out_.write(bytes, 4);
    }
    void put16(uint16_t value) {
        const char bytes[2] = {static_cast<char>(value & 0xFF), static_cast<char>((value >> 8) & 0xFF)};
        out_.write(bytes, 2);
    }
    void header(uint32_t data) {
        const uint16_t align = static_cast<uint16_t>(channels_ * 2);
        const bool extensible = mask_ != 0;
        out_.write("RIFF", 4);
        put32((extensible ? 60 : 36) + data);
        out_.write("WAVEfmt ", 8);
        put32(extensible ? 40 : 16);
        put16(extensible ? 0xFFFE : 1);
        put16(static_cast<uint16_t>(channels_));
        put32(rate_);
        put32(rate_ * align);
        put16(align);
        put16(16);
        if (extensible) {
            put16(22);
            put16(16);
            put32(mask_);
            // KSDATAFORMAT_SUBTYPE_PCM
            static const char pcm[16] = {1, 0, 0, 0, 0, 0, 0x10, 0, static_cast<char>(0x80), 0, 0,
                                         static_cast<char>(0xAA), 0, 0x38, static_cast<char>(0x9B), 0x71};
            out_.write(pcm, 16);
        }
        out_.write("data", 4);
        put32(data);
    }

    std::ofstream out_;
    UINT32 rate_;
    UINT32 channels_;
    UINT32 mask_;
    uint64_t bytes_ = 0;
};

UINT32 speaker_count(UINT32 mask) {
    UINT32 count = 0;
    for (; mask; mask &= mask - 1) ++count;
    return count;
}

// The WAVE speaker mask Windows uses for `channels` when a decoder names none.
UINT32 default_channel_mask(UINT32 channels) {
    switch (channels) {
        case 3: return 0x7;    // L R C
        case 4: return 0x33;   // L R BL BR
        case 5: return 0x37;   // L R C BL BR
        case 6: return 0x3F;   // 5.1
        case 7: return 0x13F;  // 6.1
        case 8: return 0x63F;  // 7.1
        default: return 0;
    }
}

struct WavReader {
    std::ifstream in;
    std::string path;
    UINT32 rate = 0;
    UINT32 channels = 0;
    UINT32 mask = 0;  // from WAVE_FORMAT_EXTENSIBLE; 0 when the file names none
    uint64_t data_bytes = 0;
    uint64_t consumed = 0;

    explicit WavReader(const std::string& file) : in(std::filesystem::path(widen(file)), std::ios::binary), path(file) {
        if (!in) throw HelperError("cannot read " + file);
        char riff[12];
        if (!in.read(riff, 12) || std::memcmp(riff, "RIFF", 4) != 0 || std::memcmp(riff + 8, "WAVE", 4) != 0) {
            throw HelperError(file + " is not a WAV file");
        }
        bool format = false;
        while (true) {
            char chunk[8];
            if (!in.read(chunk, 8)) throw HelperError(file + " has no audio data");
            const uint32_t size = static_cast<uint8_t>(chunk[4]) | (static_cast<uint8_t>(chunk[5]) << 8) |
                                  (static_cast<uint8_t>(chunk[6]) << 16) |
                                  (static_cast<uint32_t>(static_cast<uint8_t>(chunk[7])) << 24);
            if (std::memcmp(chunk, "fmt ", 4) == 0) {
                std::vector<uint8_t> body(size);
                if (!in.read(reinterpret_cast<char*>(body.data()), size) || size < 16) {
                    throw HelperError(file + " has a bad format chunk");
                }
                const uint16_t tag = static_cast<uint16_t>(body[0] | (body[1] << 8));
                channels = static_cast<UINT32>(body[2] | (body[3] << 8));
                rate = static_cast<UINT32>(body[4] | (body[5] << 8) | (body[6] << 16) | (body[7] << 24));
                const uint16_t bits = static_cast<uint16_t>(body[14] | (body[15] << 8));
                if ((tag != 1 && tag != 0xFFFE) || bits != 16) throw HelperError(file + " is not 16-bit PCM");
                if (tag == 0xFFFE && size >= 24) {
                    mask = static_cast<UINT32>(body[20] | (body[21] << 8) | (body[22] << 16)) |
                           (static_cast<UINT32>(body[23]) << 24);
                }
                format = true;
                if (size & 1) in.ignore(1);
            } else if (std::memcmp(chunk, "data", 4) == 0) {
                if (!format) throw HelperError(file + " has no format chunk");
                data_bytes = size;
                return;
            } else {
                in.ignore(static_cast<std::streamsize>(size + (size & 1)));
            }
        }
    }

    size_t block() const { return channels * 2; }

    // Up to `frames` sample frames; empty at the end.
    std::vector<uint8_t> next(size_t frames) {
        const uint64_t left = data_bytes - consumed;
        const size_t want = static_cast<size_t>(std::min<uint64_t>(left, frames * block()));
        std::vector<uint8_t> bytes(want);
        if (want) {
            in.read(reinterpret_cast<char*>(bytes.data()), static_cast<std::streamsize>(want));
            bytes.resize(static_cast<size_t>(in.gcount()) / block() * block());
        }
        consumed += bytes.size();
        if (bytes.empty()) consumed = data_bytes;
        return bytes;
    }
};

// Stereo from more channels: front left/right with the centre and surrounds folded in.
std::vector<uint8_t> downmix(const uint8_t* data, size_t size, UINT32 channels) {
    const size_t frames = size / (channels * 2);
    std::vector<uint8_t> out(frames * 4);
    const auto* in = reinterpret_cast<const int16_t*>(data);
    auto* stereo = reinterpret_cast<int16_t*>(out.data());
    for (size_t i = 0; i < frames; ++i) {
        const int16_t* s = in + i * channels;
        double left = s[0];
        double right = s[1];
        if (channels >= 6) {
            left += 0.7071 * s[2] + 0.7071 * s[4];
            right += 0.7071 * s[2] + 0.7071 * s[5];
            left /= 2.4142;
            right /= 2.4142;
        }
        stereo[2 * i] = static_cast<int16_t>(std::clamp(left, -32768.0, 32767.0));
        stereo[2 * i + 1] = static_cast<int16_t>(std::clamp(right, -32768.0, 32767.0));
    }
    return out;
}

// A presentation interval [start, end) in Media Foundation ticks.
struct TimeWindow {
    int64_t start = 0;
    int64_t end = 0;
};

// --start-seconds and --duration-seconds, which always come together; none when neither is given.
std::optional<TimeWindow> time_window(const Arguments& args) {
    const bool has_start = args.options.count("start-seconds") != 0;
    const bool has_duration = args.options.count("duration-seconds") != 0;
    if (!has_start && !has_duration) return std::nullopt;
    if (!has_start || !has_duration) throw HelperError("--start-seconds and --duration-seconds go together");
    const double start = args.number("start-seconds", 0.0);
    const double duration = args.number("duration-seconds", 0.0);
    if (!std::isfinite(start) || !std::isfinite(duration) || start < 0.0 || duration <= 0.0 ||
        start + duration > 1e9) {
        throw HelperError("--start-seconds must be 0 or more and --duration-seconds more than 0");
    }
    TimeWindow window;
    window.start = std::llround(start * kTicksPerSecond);
    window.end = std::llround((start + duration) * kTicksPerSecond);
    return window;
}

// Moves a reader to `ticks`; false when the source cannot seek.
bool seek_reader(IMFSourceReader* reader, int64_t ticks) {
    PROPVARIANT position;
    PropVariantInit(&position);
    position.vt = VT_I8;
    position.hVal.QuadPart = ticks;
    const HRESULT hr = reader->SetCurrentPosition(GUID{}, position);  // GUID_NULL: 100 ns units
    PropVariantClear(&position);
    return SUCCEEDED(hr);
}

// Decode one audio track to 16-bit PCM WAV; null when it yields no samples. Up to 8 channels
// keep their layout (WAVE_FORMAT_EXTENSIBLE with the decoder's channel mask); more are
// mixed down to stereo.
// With a window, only the samples that overlap it; "start" says where the first one begins.
Json decode_audio_track(const std::string& source, const AudioInfo& audio, const std::string& path,
                        const std::optional<TimeWindow>& window) {
    if (!audio.decodable) return Json();
    ComPtr<IMFSourceReader> reader = open_reader(source, nullptr, false);
    reader->SetStreamSelection(static_cast<DWORD>(MF_SOURCE_READER_ALL_STREAMS), FALSE);
    reader->SetStreamSelection(audio.stream, TRUE);
    bool manual_downmix = false;
    if (audio.channels > 2 && audio.channels <= 8 && accepts(reader.Get(), audio.stream, pcm_request(0).Get())) {
        manual_downmix = false;
    } else if (audio.channels > 2 && accepts(reader.Get(), audio.stream, pcm_request(2).Get())) {
        manual_downmix = false;
    } else if (accepts(reader.Get(), audio.stream, pcm_request(0).Get())) {
        manual_downmix = audio.channels > 2;
    } else {
        return Json();
    }
    ComPtr<IMFMediaType> actual;
    check(reader->GetCurrentMediaType(audio.stream, &actual), "reading the audio format");
    const UINT32 rate = MFGetAttributeUINT32(actual.Get(), MF_MT_AUDIO_SAMPLES_PER_SECOND, 0);
    const UINT32 decoded_channels = MFGetAttributeUINT32(actual.Get(), MF_MT_AUDIO_NUM_CHANNELS, 0);
    if (rate == 0 || decoded_channels == 0) return Json();
    manual_downmix = decoded_channels > 8;
    const UINT32 channels = manual_downmix ? 2 : decoded_channels;
    UINT32 mask = 0;
    if (channels > 2) {
        mask = MFGetAttributeUINT32(actual.Get(), MF_MT_AUDIO_CHANNEL_MASK, 0);
        if (speaker_count(mask) != channels) mask = default_channel_mask(channels);
    }
    // A source that cannot seek is read from the start; the samples before the window are dropped.
    if (window && window->start > 0) seek_reader(reader.Get(), window->start);
    std::unique_ptr<WavWriter> writer;
    double start = 0.0;
    while (true) {
        DWORD index = 0;
        DWORD flags = 0;
        LONGLONG time = 0;
        ComPtr<IMFSample> sample;
        check(reader->ReadSample(audio.stream, 0, &index, &flags, &time, &sample), "audio decode");
        if (flags & MF_SOURCE_READERF_ERROR) throw HelperError("audio decode failed");
        if (sample && window) {
            if (time >= window->end) break;
            LONGLONG duration = 0;
            sample->GetSampleDuration(&duration);
            if (time + duration <= window->start) sample.Reset();
        }
        if (sample) {
            ComPtr<IMFMediaBuffer> buffer;
            check(sample->ConvertToContiguousBuffer(&buffer), "reading decoded audio");
            BYTE* data = nullptr;
            DWORD length = 0;
            check(buffer->Lock(&data, nullptr, &length), "reading decoded audio");
            if (!writer) {
                writer = std::make_unique<WavWriter>(path, rate, channels, mask);
                start = static_cast<double>(time) / kTicksPerSecond;
            }
            if (manual_downmix) {
                const auto stereo = downmix(data, length, decoded_channels);
                writer->write(stereo.data(), stereo.size());
            } else {
                writer->write(data, length);
            }
            buffer->Unlock();
        }
        if (flags & MF_SOURCE_READERF_ENDOFSTREAM) break;
    }
    if (!writer) return Json();
    writer->finish();
    Json result = Json::object();
    result["path"] = path;
    result["sample_rate"] = rate;
    result["channels"] = channels;
    result["bits"] = 16;
    result["bytes"] = writer->bytes();
    result["start"] = start;
    if (!audio.language.empty()) result["language"] = audio.language;
    return result;
}

std::vector<Json> decode_audio_tracks(const std::string& source, const AssetInfo& info, const std::string& base,
                                     const std::optional<TimeWindow>& window) {
    std::vector<Json> decoded;
    for (const auto& audio : info.audio) {
        if (!audio.decodable) continue;
        const std::string path = decoded.empty() ? base : base + "." + std::to_string(decoded.size()) + ".wav";
        Json item = decode_audio_track(source, audio, path, window);
        if (!item.is_null()) decoded.push_back(item);
    }
    return decoded;
}

// MARK: - Video decoding

bool transform_is_hardware(IMFTransform* transform) {
    if (transform == nullptr) return false;
    ComPtr<IMFAttributes> attrs;
    if (FAILED(transform->GetAttributes(&attrs)) || !attrs) return false;
    UINT32 length = 0;
    return SUCCEEDED(attrs->GetStringLength(MFT_ENUM_HARDWARE_URL_Attribute, &length));
}

std::string transform_name(IMFTransform* transform, bool hardware) {
    if (transform != nullptr) {
        ComPtr<IMFAttributes> attrs;
        if (SUCCEEDED(transform->GetAttributes(&attrs)) && attrs) {
            wchar_t* name = nullptr;
            UINT32 length = 0;
            if (SUCCEEDED(attrs->GetAllocatedString(MFT_FRIENDLY_NAME_Attribute, &name, &length))) {
                std::string text = narrow(name);
                CoTaskMemFree(name);
                if (!text.empty()) return text;
            }
        }
    }
    return hardware ? "Media Foundation hardware transform" : "Media Foundation software transform";
}

struct DecodedFrame {
    int64_t pts = 0;
    int64_t duration = 0;
};

class VideoDecoder {
public:
    VideoDecoder(const std::string& path, const VideoInfo& video, const Layout& layout, const Gpu* gpu)
        : video_(video), layout_(layout) {
        reader_ = open_reader(path, gpu, true);
        reader_->SetStreamSelection(static_cast<DWORD>(MF_SOURCE_READER_ALL_STREAMS), FALSE);
        reader_->SetStreamSelection(video.stream, TRUE);
        check(reader_->SetCurrentMediaType(video.stream, nullptr, media_type(MFMediaType_Video, layout.subtype).Get()),
              "choosing the " + layout.name + " output");
        refresh();
        ComPtr<IMFSourceReaderEx> extended;
        if (SUCCEEDED(reader_.As(&extended))) {
            for (DWORD index = 0;; ++index) {
                GUID category = GUID{};
                ComPtr<IMFTransform> transform;
                if (FAILED(extended->GetTransformForStream(video.stream, index, &category, &transform))) break;
                if (category == MFT_CATEGORY_VIDEO_DECODER) {
                    hardware_ = transform_is_hardware(transform.Get());
                    name_ = transform_name(transform.Get(), hardware_);
                }
            }
        }
        payload_.resize(layout.payload(video.width, video.height));
    }

    bool hardware() const { return hardware_; }
    const std::string& name() const { return name_; }
    const std::vector<uint8_t>& payload() const { return payload_; }

    bool seek(int64_t ticks) { return seek_reader(reader_.Get(), ticks); }

    // The next frame into payload(); false at the end of the stream.
    bool next(DecodedFrame& frame) {
        while (true) {
            DWORD index = 0;
            DWORD flags = 0;
            LONGLONG time = 0;
            ComPtr<IMFSample> sample;
            check(reader_->ReadSample(video_.stream, 0, &index, &flags, &time, &sample), "video decode");
            if (flags & MF_SOURCE_READERF_ERROR) throw HelperError("video decode failed");
            if (flags & MF_SOURCE_READERF_CURRENTMEDIATYPECHANGED) refresh();
            if (sample) {
                LONGLONG duration = 0;
                sample->GetSampleDuration(&duration);
                copy(sample.Get());
                frame.pts = rescale(time, kTicksPerSecond, kDecodeTimescale);
                frame.duration = rescale(duration, kTicksPerSecond, kDecodeTimescale);
                return true;
            }
            if (flags & MF_SOURCE_READERF_ENDOFSTREAM) return false;
        }
    }

private:
    void refresh() {
        ComPtr<IMFMediaType> current;
        check(reader_->GetCurrentMediaType(video_.stream, &current), "reading the decoded format");
        UINT32 width = 0;
        UINT32 height = 0;
        MFGetAttributeSize(current.Get(), MF_MT_FRAME_SIZE, &width, &height);
        frame_width_ = width;
        frame_height_ = height;
        offset_x_ = 0;
        offset_y_ = 0;
        MFVideoArea area = {};
        if (aperture(current.Get(), area)) {
            offset_x_ = static_cast<UINT32>(std::max<LONG>(0, area.OffsetX.value));
            offset_y_ = static_cast<UINT32>(std::max<LONG>(0, area.OffsetY.value));
            width = static_cast<UINT32>(area.Area.cx);
            height = static_cast<UINT32>(area.Area.cy);
        }
        if (width != video_.width || height != video_.height || offset_x_ + width > frame_width_ ||
            offset_y_ + height > frame_height_) {
            throw HelperError("frame size changed to " + std::to_string(width) + "x" + std::to_string(height) +
                              "; resolution changes are not supported");
        }
        UINT32 stride = 0;
        stride_ = SUCCEEDED(current->GetUINT32(MF_MT_DEFAULT_STRIDE, &stride))
                      ? static_cast<LONG>(stride)
                      : static_cast<LONG>(layout_.luma_row(frame_width_));
    }

    void copy_planes(const BYTE* base, LONG pitch, UINT32 plane_rows, size_t available) {
        if (pitch <= 0) throw HelperError("decoded frame has an unsupported row order");
        const size_t row_pitch = static_cast<size_t>(pitch);
        const size_t luma = layout_.luma_row(video_.width);
        const size_t chroma = layout_.chroma_row(video_.width);
        const size_t chroma_rows = (video_.height + 1) / 2;
        const size_t x_luma = layout_.luma_row(offset_x_);
        const size_t x_uv = layout_.luma_row(offset_x_ & ~1u);
        if (offset_y_ + video_.height > plane_rows || x_luma + luma > row_pitch || x_uv + chroma > row_pitch)
            throw HelperError("decoded frame stride or aperture is invalid");
        const size_t needed = row_pitch * plane_rows + row_pitch * ((offset_y_ / 2) + chroma_rows - 1) + x_uv + chroma;
        if (available != 0 && needed > available) {
            throw HelperError("decoded frame is smaller than its format says");
        }
        uint8_t* out = payload_.data();
        for (UINT32 row = 0; row < video_.height; ++row) {
            std::memcpy(out + row * luma, base + (offset_y_ + row) * row_pitch + x_luma, luma);
        }
        out += luma * video_.height;
        const BYTE* uv = base + row_pitch * plane_rows;
        for (size_t row = 0; row < chroma_rows; ++row) {
            std::memcpy(out + row * chroma, uv + (offset_y_ / 2 + row) * row_pitch + x_uv, chroma);
        }
    }

    void copy(IMFSample* sample) {
        ComPtr<IMFMediaBuffer> buffer;
        check(sample->GetBufferByIndex(0, &buffer), "reading a decoded frame");
        // A GPU surface is as tall as its texture, which may exceed the frame size.
        UINT32 plane_rows = frame_height_;
        ComPtr<IMFDXGIBuffer> surface;
        if (SUCCEEDED(buffer.As(&surface))) {
            ComPtr<ID3D11Texture2D> texture;
            if (SUCCEEDED(surface->GetResource(IID_PPV_ARGS(&texture)))) {
                D3D11_TEXTURE2D_DESC desc = {};
                texture->GetDesc(&desc);
                if (desc.Height >= frame_height_) plane_rows = desc.Height;
            }
        }
        ComPtr<IMF2DBuffer2> buffer2;
        if (SUCCEEDED(buffer.As(&buffer2))) {
            BYTE* scan0 = nullptr;
            LONG pitch = 0;
            BYTE* start = nullptr;
            DWORD length = 0;
            check(buffer2->Lock2DSize(MF2DBuffer_LockFlags_Read, &scan0, &pitch, &start, &length), "reading a decoded frame");
            try {
                if (scan0 < start || static_cast<size_t>(scan0 - start) >= length)
                    throw HelperError("decoded frame buffer starts outside its allocation");
                const size_t available = length - static_cast<size_t>(scan0 - start);
                copy_planes(scan0, pitch, plane_rows, available);
            } catch (...) {
                buffer2->Unlock2D();
                throw;
            }
            buffer2->Unlock2D();
            return;
        }
        ComPtr<IMF2DBuffer> buffer2d;
        if (SUCCEEDED(buffer.As(&buffer2d))) {
            BYTE* scan0 = nullptr;
            LONG pitch = 0;
            check(buffer2d->Lock2D(&scan0, &pitch), "reading a decoded frame");
            try {
                copy_planes(scan0, pitch, plane_rows, 0);
            } catch (...) {
                buffer2d->Unlock2D();
                throw;
            }
            buffer2d->Unlock2D();
            return;
        }
        ComPtr<IMFMediaBuffer> contiguous;
        check(sample->ConvertToContiguousBuffer(&contiguous), "reading a decoded frame");
        BYTE* data = nullptr;
        DWORD length = 0;
        check(contiguous->Lock(&data, nullptr, &length), "reading a decoded frame");
        try {
            copy_planes(data, stride_, frame_height_, length);
        } catch (...) {
            contiguous->Unlock();
            throw;
        }
        contiguous->Unlock();
    }

    VideoInfo video_;
    Layout layout_;
    ComPtr<IMFSourceReader> reader_;
    std::vector<uint8_t> payload_;
    UINT32 frame_width_ = 0;
    UINT32 frame_height_ = 0;
    UINT32 offset_x_ = 0;
    UINT32 offset_y_ = 0;
    LONG stride_ = 0;
    bool hardware_ = false;
    std::string name_ = "Media Foundation decoder";
};

// Reads up to the first frame at or after the window start, into `frame`; false when
// the video ends first. Media Foundation seeks to a key frame at or before the target
// for most sources, and the frames before the start are decoded and dropped, so the
// window begins on the exact frame. A seek that lands past the start (it could skip
// frames of the window) is retried 5 s earlier and then from the beginning.
bool first_frame_in_window(VideoDecoder& decoder, const TimeWindow& window, double fps, DecodedFrame& frame) {
    const int64_t start_pts = rescale(window.start, kTicksPerSecond, kDecodeTimescale);
    const int64_t frame_interval = fps > 0.0 ? static_cast<int64_t>(kDecodeTimescale / fps) : 0;
    std::vector<int64_t> targets;
    for (const int64_t target : {window.start, window.start - 5 * kTicksPerSecond}) {
        if (target > 0) targets.push_back(target);
    }
    targets.push_back(0);
    bool moved = false;
    for (size_t attempt = 0; attempt < targets.size(); ++attempt) {
        const bool last = attempt + 1 == targets.size();
        if (targets[attempt] > 0 || moved) {
            if (decoder.seek(targets[attempt])) {
                moved = true;
            } else if (!last) {
                continue;
            } else if (moved) {
                throw HelperError("Windows could not seek back to the start of the video");
            }
        }
        if (!decoder.next(frame)) return false;
        // A first frame within one frame of the start cannot have skipped one of the window.
        if (!last && frame.pts > start_pts + std::max<int64_t>(frame.duration, frame_interval)) continue;
        while (frame.pts < start_pts) {
            if (!decoder.next(frame)) return false;
        }
        return true;
    }
    return false;
}

void command_probe(const Arguments& args) {
    args.only("probe", {"adapter", "software"});
    if (args.positional.empty()) throw HelperError("probe needs a file");
    Session session;
    AssetInfo info;
    try {
        const auto gpu = open_gpu(args);
        info = inspect(args.positional[0], gpu ? &*gpu : nullptr);
        if (gpu && (!info.readable || (info.video && !info.video->decodable)))
            info = inspect(args.positional[0]);
        if (info.video && info.video->decodable) {
            auto& video = *info.video;
            const Layout layout = Layout::from(video.ten_bit() ? "p010le" : "nv12");
            const auto can_read = [&](const Gpu* device) {
                try {
                    VideoDecoder decoder(args.positional[0], video, layout, device);
                    DecodedFrame frame;
                    return decoder.next(frame);
                } catch (const HelperError&) {
                    return false;
                }
            };
            video.decodable = (gpu && can_read(&*gpu)) || can_read(nullptr);
        }
    } catch (const HelperError&) {
        info = AssetInfo();
    }
    Json result = Json::object();
    result["readable"] = info.readable;
    result["duration"] = info.duration;
    result["subtitle_tracks"] = info.subtitles;
    result["video"] = info.video ? info.video->json() : Json();
    Json tracks = Json::array();
    for (const auto& audio : info.audio) tracks.push(audio.json());
    result["audio"] = info.audio.empty() ? Json() : info.audio.front().json();
    result["audio_tracks"] = tracks;
    print_json(result);
}

std::string no_decoder_message(const VideoInfo& video, const std::string& path) {
    std::string message = "Windows has no decoder for the " + video.codec + " video in " + path;
    if (video.subtype == MFVideoFormat_HEVC || video.subtype == MFVideoFormat_HEVC_ES) message += ". " + std::string(kHevcExtensionHint);
    return message;
}

void command_decode(const Arguments& args) {
    args.only("decode", {"adapter", "software", "audio", "no-audio", "no-video", "max-frames", "format",
                         "start-seconds", "duration-seconds"});
    if (args.positional.empty()) throw HelperError("decode needs a file");
    const std::string path = args.positional[0];
    const std::optional<TimeWindow> window = time_window(args);
    Session session;
    std::optional<Gpu> gpu = open_gpu(args);
    AssetInfo info = inspect(path, gpu ? &*gpu : nullptr);
    if (gpu && (!info.readable || (info.video && !info.video->decodable))) info = inspect(path);
    if (!info.readable) throw HelperError("Windows cannot read " + path);
    const long long max_frames = args.integer("max-frames", 0);
    std::vector<Json> audio_tracks;
    const std::string wav = args.text("audio");
    if (!wav.empty() && !args.flag("no-audio")) audio_tracks = decode_audio_tracks(path, info, wav, window);
    Json tracks = Json::array();
    for (const auto& item : audio_tracks) tracks.push(item);
    const Json first_audio = audio_tracks.empty() ? Json() : audio_tracks.front();
    if (args.flag("no-video")) {
        Json header = Json::object();
        header["stream"] = kStreamTag;
        header["video"] = false;
        header["audio"] = first_audio;
        header["audio_tracks"] = tracks;
        print_json(header);
        return;
    }
    if (!info.video) throw HelperError("no video track in " + path);
    const VideoInfo& video = *info.video;
    if (!video.decodable) throw HelperError(no_decoder_message(video, path));
    const Layout layout = Layout::from(args.text("format", video.ten_bit() ? "p010le" : "nv12"));

    std::unique_ptr<VideoDecoder> decoder;
    DecodedFrame frame;
    bool have_frame = false;
    // The first frame to send: the window's first, or the video's.
    const auto start = [&](VideoDecoder& reader, DecodedFrame& first) {
        return window ? first_frame_in_window(reader, *window, video.fps, first) : reader.next(first);
    };
    if (gpu) {
        // Hardware first; a driver that refuses this stream falls back to software
        // before the first frame goes out.
        try {
            decoder = std::make_unique<VideoDecoder>(path, video, layout, &*gpu);
            have_frame = start(*decoder, frame);
        } catch (const HelperError& error) {
            std::fprintf(stderr, "localsr-media: hardware decoding failed (%s); decoding in software\n", error.what());
            decoder.reset();
        }
    }
    if (!decoder) {
        decoder = std::make_unique<VideoDecoder>(path, video, layout, nullptr);
        have_frame = start(*decoder, frame);
    }
    const int64_t end_pts = window ? rescale(window->end, kTicksPerSecond, kDecodeTimescale) : 0;

    Json header = Json::object();
    Json sar = Json::array();
    sar.push(video.sar_n);
    sar.push(video.sar_d);
    header["stream"] = kStreamTag;
    header["video"] = true;
    header["width"] = video.width;
    header["height"] = video.height;
    header["sar"] = sar;
    header["format"] = layout.name;
    header["timescale"] = kDecodeTimescale;
    header["full_range"] = video.color.full_range;
    header["color"] = video.color.json();
    header["hdr"] = video.color.hdr();
    header["rotation"] = video.rotation;
    header["mirrored"] = false;
    header["transform"] = video.transform();
    header["nominal_fps"] = video.fps;
    header["frames"] = video.frames();
    header["codec"] = video.codec;
    header["audio"] = first_audio;
    header["audio_tracks"] = tracks;
    header["decoder"] = decoder->name();
    header["hardware"] = decoder->hardware();
    print_json(header);

    long long count = 0;
    while (have_frame) {
        // Frames leave the decoder in presentation order: the first past the window ends it.
        if (window && frame.pts >= end_pts) break;
        const auto& payload = decoder->payload();
        FrameHeader record;
        record.pts = frame.pts;
        record.duration = static_cast<int32_t>(std::clamp<int64_t>(frame.duration, 0, INT32_MAX));
        record.length = static_cast<uint32_t>(payload.size());
        record.write();
        write_all(payload.data(), payload.size());
        ++count;
        if (max_frames > 0 && count >= max_frames) break;
        const int64_t last_pts = frame.pts;
        try {
            have_frame = decoder->next(frame);
        } catch (const HelperError&) {
            if (!gpu) throw;
            decoder.reset();
            gpu.reset();
            decoder = std::make_unique<VideoDecoder>(path, video, layout, nullptr);
            if (!start(*decoder, frame)) throw HelperError("software decoder ended before the hardware decoder");
            for (long long i = 1; i < count; ++i) {
                if (!decoder->next(frame)) throw HelperError("software decoder ended before the hardware decoder");
            }
            if (frame.pts != last_pts) throw HelperError("hardware and software decode timestamps differ");
            have_frame = decoder->next(frame);
        }
    }
}

// MARK: - Encoding

std::vector<uint8_t> hex_bytes(const std::string& text, size_t bytes, const std::string& option) {
    if (text.size() != bytes * 2) throw HelperError("--" + option + " expects " + std::to_string(bytes) + " bytes");
    std::vector<uint8_t> result;
    for (size_t i = 0; i < text.size(); i += 2) {
        char* end = nullptr;
        const std::string pair = text.substr(i, 2);
        const long value = std::strtol(pair.c_str(), &end, 16);
        if (end != pair.c_str() + 2) throw HelperError("--" + option + " expects hexadecimal bytes");
        result.push_back(static_cast<uint8_t>(value));
    }
    return result;
}

struct VideoSettings {
    std::string codec = "h264";
    UINT32 width = 0;
    UINT32 height = 0;
    double fps = 0.0;
    std::string format = "nv12";
    ColorTags color;
    std::string hdr;
    UINT32 sar_n = 1;
    UINT32 sar_d = 1;
    double quality = 0.7;
    UINT32 bitrate = 0;
    bool no_reordering = false;
    int rotation = 0;
    std::vector<uint8_t> mastering;  // H.265 D.2.28, 24 bytes
    std::vector<uint8_t> light;      // H.265 D.2.35, 4 bytes

    bool main10() const { return format == "p010le"; }
};

// The SEI uses G, B, R, white chromaticities in units of 1/50000.
MT_CUSTOM_VIDEO_PRIMARIES mastering_primaries(const VideoSettings& settings) {
    const auto xy = [&](size_t offset) {
        return static_cast<float>(big_endian(settings.mastering, offset, 2)) / 50000.0f;
    };
    return {xy(8), xy(10), xy(0), xy(2), xy(4), xy(6), xy(12), xy(14)};
}

void set_hdr_metadata(IMFMediaType* type, const VideoSettings& settings) {
    if (settings.mastering.size() == 24) {
        const auto primaries = mastering_primaries(settings);
        check(type->SetBlob(MF_MT_CUSTOM_VIDEO_PRIMARIES,
                            reinterpret_cast<const UINT8*>(&primaries), sizeof(primaries)),
              "setting HDR10 mastering primaries");
        check(type->SetUINT32(kMaxMasteringLuminance, big_endian(settings.mastering, 16, 4) / 10000),
              "setting HDR10 maximum luminance");
        check(type->SetUINT32(kMinMasteringLuminance, big_endian(settings.mastering, 20, 4)),
              "setting HDR10 minimum luminance");
    }
    if (settings.light.size() == 4) {
        check(type->SetUINT32(kMaxContentLightLevel, big_endian(settings.light, 0, 2)), "setting HDR10 MaxCLL");
        check(type->SetUINT32(kMaxFrameAverageLightLevel, big_endian(settings.light, 2, 2)), "setting HDR10 MaxFALL");
    }
}

bool has_hdr_metadata(IMFMediaType* type, const VideoSettings& settings) {
    const auto matches = [&](const GUID& key, UINT32 expected) {
        UINT32 value = 0;
        return SUCCEEDED(type->GetUINT32(key, &value)) && value == expected;
    };
    if (settings.mastering.size() == 24) {
        MT_CUSTOM_VIDEO_PRIMARIES actual{};
        UINT32 size = 0;
        const auto expected = mastering_primaries(settings);
        if (FAILED(type->GetBlob(MF_MT_CUSTOM_VIDEO_PRIMARIES,
                                 reinterpret_cast<UINT8*>(&actual), sizeof(actual), &size)) ||
            size != sizeof(actual) ||
            std::fabs(actual.fRx - expected.fRx) > 0.00002f ||
            std::fabs(actual.fRy - expected.fRy) > 0.00002f ||
            std::fabs(actual.fGx - expected.fGx) > 0.00002f ||
            std::fabs(actual.fGy - expected.fGy) > 0.00002f ||
            std::fabs(actual.fBx - expected.fBx) > 0.00002f ||
            std::fabs(actual.fBy - expected.fBy) > 0.00002f ||
            std::fabs(actual.fWx - expected.fWx) > 0.00002f ||
            std::fabs(actual.fWy - expected.fWy) > 0.00002f ||
            !matches(kMaxMasteringLuminance, big_endian(settings.mastering, 16, 4) / 10000) ||
            !matches(kMinMasteringLuminance, big_endian(settings.mastering, 20, 4))) return false;
    }
    return settings.light.empty() ||
           (matches(kMaxContentLightLevel, big_endian(settings.light, 0, 2)) &&
            matches(kMaxFrameAverageLightLevel, big_endian(settings.light, 2, 2)));
}

// Read the committed stream back. Some MFTs accept HDR attributes but omit them
// when they encode; an HDR export must fail instead of silently losing those tags.
void verify_hdr(const std::string& path, const VideoSettings& settings) {
    const char* refusal = "Windows cannot preserve this HDR10 export with its HEVC Main 10 encoder. "
                          "Choose AV1 or select an FFmpeg you installed.";
    try {
        ComPtr<IMFSourceReader> reader = open_reader(path, nullptr, false);
        const DWORD stream = MF_SOURCE_READER_FIRST_VIDEO_STREAM;
        ComPtr<IMFMediaType> native;
        check(reader->GetNativeMediaType(stream, 0, &native), "checking the HDR video");
        if (color_tags(native.Get()).hdr() != settings.hdr ||
            MFGetAttributeUINT32(native.Get(), MF_MT_MPEG2_PROFILE, 0) != kHevcProfileMain10)
            throw HelperError(refusal);
        if (has_hdr_metadata(native.Get(), settings)) return;
        check(reader->SetCurrentMediaType(stream, nullptr,
              media_type(MFMediaType_Video, MFVideoFormat_P010).Get()), "checking HDR10 metadata");
        reader->SetStreamSelection(MF_SOURCE_READER_ALL_STREAMS, FALSE);
        reader->SetStreamSelection(stream, TRUE);
        ComPtr<IMFSample> sample;
        DWORD flags = 0;
        for (int i = 0; i < 16 && !sample && !(flags & MF_SOURCE_READERF_ENDOFSTREAM); ++i) {
            check(reader->ReadSample(stream, 0, nullptr, &flags, nullptr, &sample), "checking HDR10 metadata");
        }
        ComPtr<IMFMediaType> decoded;
        check(reader->GetCurrentMediaType(stream, &decoded), "checking HDR10 metadata");
        if (sample && has_hdr_metadata(decoded.Get(), settings)) return;
    } catch (const HelperError&) {
        throw HelperError(refusal);
    }
    throw HelperError(refusal);
}

// Why a video stream cannot be set up, in the words the app shows.
std::string encoder_refusal(const VideoSettings& settings) {
    const GUID subtype = settings.codec == "hevc" ? MFVideoFormat_HEVC : MFVideoFormat_H264;
    if (transform_count(MFT_CATEGORY_VIDEO_ENCODER, MFMediaType_Video, subtype, false, false) == 0) {
        if (settings.codec == "hevc") {
            return std::string(settings.main10() ? "Windows on this PC has no HEVC Main 10 encoder. "
                                                 : "Windows on this PC has no HEVC encoder. ") + kHevcExtensionHint;
        }
        return "Windows on this PC has no H.264 encoder (Windows N needs the Media Feature Pack). Choose AV1.";
    }
    if (settings.main10()) {
        return "Windows on this PC has no 10-bit HEVC (Main 10) encoder, which " +
               std::string(settings.hdr.empty() ? "10-bit" : "HDR") +
               " export needs. Choose AV1, or install FFmpeg and select it under Settings > Storage.";
    }
    return "Windows cannot encode " + codec_label(settings.codec) + " at " + std::to_string(settings.width) + "x" +
           std::to_string(settings.height);
}

// Pick the highest byte rate the Windows AAC encoder MFT offers for (rate, channels) not
// above the scaled wish (stereo rate per channel pair, so 5.1 gets 576 kbps = 72000 B/s).
UINT32 supported_aac_bytes_per_second(UINT32 aac_bitrate, UINT32 rate, UINT32 channels, UINT32 mask) {
    const uint64_t scaled_bps =
        channels > 2 ? static_cast<uint64_t>(aac_bitrate) * (channels / 2) : static_cast<uint64_t>(aac_bitrate);
    const UINT32 wanted_bytes = static_cast<UINT32>(std::min<uint64_t>(scaled_bps / 8, 0xFFFFFFFFu));

    ComPtr<IMFMediaType> pcm = media_type(MFMediaType_Audio, MFAudioFormat_PCM);
    pcm->SetUINT32(MF_MT_AUDIO_BITS_PER_SAMPLE, 16);
    pcm->SetUINT32(MF_MT_AUDIO_SAMPLES_PER_SECOND, rate);
    pcm->SetUINT32(MF_MT_AUDIO_NUM_CHANNELS, channels);
    pcm->SetUINT32(MF_MT_AUDIO_BLOCK_ALIGNMENT, channels * 2);
    pcm->SetUINT32(MF_MT_AUDIO_AVG_BYTES_PER_SECOND, rate * channels * 2);
    pcm->SetUINT32(MF_MT_ALL_SAMPLES_INDEPENDENT, TRUE);
    if (channels == 6) pcm->SetUINT32(MF_MT_AUDIO_CHANNEL_MASK, mask ? mask : 0x3F);

    MFT_REGISTER_TYPE_INFO out_info = {MFMediaType_Audio, MFAudioFormat_AAC};
    const UINT32 flags = MFT_ENUM_FLAG_SORTANDFILTER | MFT_ENUM_FLAG_SYNCMFT | MFT_ENUM_FLAG_ASYNCMFT |
                         MFT_ENUM_FLAG_HARDWARE;
    IMFActivate** found = nullptr;
    UINT32 count = 0;
    std::vector<UINT32> accepted;
    if (SUCCEEDED(mf.TEnumEx(MFT_CATEGORY_AUDIO_ENCODER, flags, nullptr, &out_info, &found, &count))) {
        for (UINT32 i = 0; i < count && accepted.empty(); ++i) {
            ComPtr<IMFTransform> transform;
            if (SUCCEEDED(found[i]->ActivateObject(IID_PPV_ARGS(&transform))) &&
                SUCCEEDED(transform->SetInputType(0, pcm.Get(), 0))) {
                for (DWORD idx = 0;; ++idx) {
                    ComPtr<IMFMediaType> avail;
                    const HRESULT hr = transform->GetOutputAvailableType(0, idx, &avail);
                    if (hr == MF_E_NO_MORE_TYPES || FAILED(hr)) break;
                    GUID sub = GUID{};
                    avail->GetGUID(MF_MT_SUBTYPE, &sub);
                    if (sub != MFAudioFormat_AAC) continue;
                    if (MFGetAttributeUINT32(avail.Get(), MF_MT_AUDIO_SAMPLES_PER_SECOND, 0) != rate) continue;
                    if (MFGetAttributeUINT32(avail.Get(), MF_MT_AUDIO_NUM_CHANNELS, 0) != channels) continue;
                    if (MFGetAttributeUINT32(avail.Get(), MF_MT_AAC_PAYLOAD_TYPE, 0) != 0) continue;
                    const UINT32 avg = MFGetAttributeUINT32(avail.Get(), MF_MT_AUDIO_AVG_BYTES_PER_SECOND, 0);
                    if (avg > 0) accepted.push_back(avg);
                }
            }
            found[i]->ShutdownObject();
        }
        for (UINT32 i = 0; i < count; ++i) found[i]->Release();
        CoTaskMemFree(found);
    }
    if (accepted.empty()) {
        if (channels == 6) {
            accepted = {40000u, 48000u, 56000u, 64000u, 72000u};
        } else {
            accepted = {12000u, 16000u, 20000u, 24000u};
        }
    }
    std::sort(accepted.begin(), accepted.end());
    UINT32 best = accepted.front();
    for (UINT32 candidate : accepted) {
        if (candidate <= wanted_bytes) best = candidate;
    }
    return best;
}

class AudioFeed {
public:
    AudioFeed(IMFSinkWriter* writer, const std::string& wav, UINT32 aac_bitrate) : reader_(wav) {
        if ((reader_.rate != 44100 && reader_.rate != 48000) ||
            (reader_.channels != 1 && reader_.channels != 2 && reader_.channels != 6)) {
            throw HelperError("Windows' AAC encoder takes 44.1 or 48 kHz audio with 1, 2 or 6 channels; " + wav +
                              " has " + std::to_string(reader_.rate) + " Hz and " + std::to_string(reader_.channels) +
                              " channels");
        }
        const UINT32 bytes_per_second =
            supported_aac_bytes_per_second(aac_bitrate, reader_.rate, reader_.channels, reader_.mask);
        ComPtr<IMFMediaType> aac = media_type(MFMediaType_Audio, MFAudioFormat_AAC);
        aac->SetUINT32(MF_MT_AUDIO_BITS_PER_SAMPLE, 16);
        aac->SetUINT32(MF_MT_AUDIO_SAMPLES_PER_SECOND, reader_.rate);
        aac->SetUINT32(MF_MT_AUDIO_NUM_CHANNELS, reader_.channels);
        aac->SetUINT32(MF_MT_AUDIO_AVG_BYTES_PER_SECOND, bytes_per_second);
        aac->SetUINT32(MF_MT_AAC_PAYLOAD_TYPE, 0);
        check(writer->AddStream(aac.Get(), &stream_), "adding the AAC track for " + wav);
        ComPtr<IMFMediaType> pcm = media_type(MFMediaType_Audio, MFAudioFormat_PCM);
        pcm->SetUINT32(MF_MT_AUDIO_BITS_PER_SAMPLE, 16);
        pcm->SetUINT32(MF_MT_AUDIO_SAMPLES_PER_SECOND, reader_.rate);
        pcm->SetUINT32(MF_MT_AUDIO_NUM_CHANNELS, reader_.channels);
        pcm->SetUINT32(MF_MT_AUDIO_BLOCK_ALIGNMENT, reader_.channels * 2);
        pcm->SetUINT32(MF_MT_AUDIO_AVG_BYTES_PER_SECOND, reader_.rate * reader_.channels * 2);
        pcm->SetUINT32(MF_MT_ALL_SAMPLES_INDEPENDENT, TRUE);
        if (reader_.channels == 6) {
            // LocalSR's 5.1 WAVs are in WAVE order: L R C LFE BL BR.
            pcm->SetUINT32(MF_MT_AUDIO_CHANNEL_MASK, reader_.mask ? reader_.mask : 0x3F);
        }
        check(writer->SetInputMediaType(stream_, pcm.Get(), nullptr), "setting up AAC for " + wav);
    }

    // Write PCM until the track reaches `until` (100 ns), or to its end when negative.
    void feed(IMFSinkWriter* writer, int64_t until) {
        while (!done_ && (until < 0 || next_time() < until)) {
            std::vector<uint8_t> bytes = reader_.next(1024);
            if (bytes.empty()) {
                done_ = true;
                break;
            }
            ComPtr<IMFMediaBuffer> buffer;
            check(mf.CreateMemoryBuffer(static_cast<DWORD>(bytes.size()), &buffer), "MFCreateMemoryBuffer");
            BYTE* data = nullptr;
            check(buffer->Lock(&data, nullptr, nullptr), "filling an audio buffer");
            std::memcpy(data, bytes.data(), bytes.size());
            buffer->Unlock();
            buffer->SetCurrentLength(static_cast<DWORD>(bytes.size()));
            ComPtr<IMFSample> sample;
            check(mf.CreateSample(&sample), "MFCreateSample");
            sample->AddBuffer(buffer.Get());
            const int64_t start = next_time();
            frames_ += bytes.size() / reader_.block();
            sample->SetSampleTime(start);
            sample->SetSampleDuration(next_time() - start);
            check(writer->WriteSample(stream_, sample.Get()), "AAC encode");
        }
    }

    int64_t next_time() const { return rescale(static_cast<int64_t>(frames_), reader_.rate, kTicksPerSecond); }

    std::optional<DWORD> track_id(IMFSinkWriter* writer) const {
        ComPtr<IMFStreamSink> sink;
        DWORD id = 0;
        if (SUCCEEDED(writer->GetServiceForStream(stream_, GUID{}, IID_PPV_ARGS(&sink))) &&
            SUCCEEDED(sink->GetIdentifier(&id))) return id;
        return std::nullopt;
    }

private:
    WavReader reader_;
    DWORD stream_ = 0;
    uint64_t frames_ = 0;
    bool done_ = false;
};

// One AAC track per WAV, in order: the same tracks for `encode` and `mux`.
std::vector<std::unique_ptr<AudioFeed>> open_soundtracks(IMFSinkWriter* writer, const std::vector<std::string>& wavs,
                                                         UINT32 aac_bitrate) {
    std::vector<std::unique_ptr<AudioFeed>> tracks;
    for (const auto& wav : wavs) tracks.push_back(std::make_unique<AudioFeed>(writer, wav, aac_bitrate));
    return tracks;
}

// The AAC tracks' sink identifiers in the order they were added, for order_mp4_audio.
std::vector<uint32_t> soundtrack_ids(IMFSinkWriter* writer, const std::vector<std::unique_ptr<AudioFeed>>& tracks) {
    std::vector<uint32_t> ids;
    if (tracks.size() > 1) {
        for (const auto& track : tracks) {
            if (const auto id = track->track_id(writer)) ids.push_back(*id);
        }
    }
    return ids;
}

class Encoder {
public:
    Encoder(const std::string& path, const VideoSettings& settings, const std::vector<std::string>& wavs,
            UINT32 aac_bitrate, const Gpu* gpu)
        : settings_(settings), layout_(Layout::from(settings.format)), path_(path) {
        if (settings.codec != "h264" && settings.codec != "hevc") {
            throw HelperError("Windows encodes h264 or hevc, not " + settings.codec);
        }
        if (settings.main10() && settings.codec != "hevc") {
            throw HelperError("Windows needs a HEVC Main 10 encoder for 10-bit export. Choose HEVC or AV1.");
        }
        if (!settings.hdr.empty() && !settings.main10()) {
            throw HelperError("HDR export needs HEVC with p010le frames");
        }
        const std::wstring wide = widen(path);
        DeleteFileW(wide.c_str());
        ComPtr<IMFAttributes> attrs = attributes(3);
        attrs->SetGUID(MF_TRANSCODE_CONTAINERTYPE, MFTranscodeContainerType_MPEG4);
        // Keep standard MP4 finalization. MF_MPEG4SINK_MOOV_BEFORE_MDAT requires
        // remuxing during Finalize, which can fail with E_ACCESSDENIED on the
        // URL-created write-only stream. Finished local previews can seek to moov.
        if (gpu != nullptr) {
            attrs->SetUINT32(MF_READWRITE_ENABLE_HARDWARE_TRANSFORMS, TRUE);
            attrs->SetUnknown(MF_SINK_WRITER_D3D_MANAGER, gpu->manager.Get());
        }
        check(mf.CreateSinkWriterFromURL(wide.c_str(), nullptr, attrs.Get(), &writer_), "creating " + path);

        const auto rate = frame_rate(settings.fps);
        const GUID subtype = settings.codec == "hevc" ? MFVideoFormat_HEVC : MFVideoFormat_H264;
        ComPtr<IMFMediaType> output = media_type(MFMediaType_Video, subtype);
        MFSetAttributeSize(output.Get(), MF_MT_FRAME_SIZE, settings.width, settings.height);
        MFSetAttributeRatio(output.Get(), MF_MT_FRAME_RATE, rate.first, rate.second);
        MFSetAttributeRatio(output.Get(), MF_MT_PIXEL_ASPECT_RATIO, settings.sar_n, settings.sar_d);
        output->SetUINT32(MF_MT_INTERLACE_MODE, MFVideoInterlace_Progressive);
        // A target for encoders without constant-quality mode: about 0.12 bits per pixel
        // per frame at the default quality, like the macOS helper's fallback.
        const double fps = settings.fps > 0 ? settings.fps : 30.0;
        const double bits = settings.bitrate > 0
                                ? static_cast<double>(settings.bitrate)
                                : std::max(500'000.0, static_cast<double>(settings.width) * settings.height * fps *
                                                          (0.04 + 0.12 * std::clamp(settings.quality, 0.0, 1.0)));
        output->SetUINT32(MF_MT_AVG_BITRATE, static_cast<UINT32>(std::min(bits, 4.0e9)));
        output->SetUINT32(MF_MT_MPEG2_PROFILE, settings.codec == "hevc"
                                                   ? (settings.main10() ? kHevcProfileMain10 : kHevcProfileMain)
                                                   : kH264ProfileHigh);
        apply_color(output.Get(), settings.color, settings.hdr);
        if (settings.rotation % 360 != 0) {
            output->SetUINT32(MF_MT_VIDEO_ROTATION, static_cast<UINT32>(((settings.rotation % 360) + 360) % 360));
        }
        if (!settings.hdr.empty()) set_hdr_metadata(output.Get(), settings);
        if (FAILED(writer_->AddStream(output.Get(), &video_stream_))) throw HelperError(encoder_refusal(settings));

        ComPtr<IMFMediaType> input = media_type(MFMediaType_Video, layout_.subtype);
        MFSetAttributeSize(input.Get(), MF_MT_FRAME_SIZE, settings.width, settings.height);
        MFSetAttributeRatio(input.Get(), MF_MT_FRAME_RATE, rate.first, rate.second);
        MFSetAttributeRatio(input.Get(), MF_MT_PIXEL_ASPECT_RATIO, settings.sar_n, settings.sar_d);
        input->SetUINT32(MF_MT_INTERLACE_MODE, MFVideoInterlace_Progressive);
        input->SetUINT32(MF_MT_DEFAULT_STRIDE, static_cast<UINT32>(layout_.luma_row(settings.width)));
        apply_color(input.Get(), settings.color, settings.hdr);
        if (!settings.hdr.empty()) set_hdr_metadata(input.Get(), settings);

        // Encoder properties go in before the encoder is configured (ICodecAPI names).
        ComPtr<IMFAttributes> encoding = attributes(4);
        if (settings.bitrate == 0) {
            encoding->SetUINT32(kRateControlMode, kRateControlQuality);
            encoding->SetUINT32(kCommonQuality, static_cast<UINT32>(std::clamp<long long>(
                                                    std::llround(settings.quality * 100.0), 1, 100)));
        }
        if (settings.no_reordering) encoding->SetUINT32(kDefaultBPictureCount, 0);
        encoding->SetUINT32(kGopSize, static_cast<UINT32>(std::max<long long>(1, std::llround(fps * 2.0))));
        if (FAILED(writer_->SetInputMediaType(video_stream_, input.Get(), encoding.Get()))) {
            throw HelperError(encoder_refusal(settings));
        }
        audio_ = open_soundtracks(writer_.Get(), wavs, aac_bitrate);

        const HRESULT started = writer_->BeginWriting();
        if (FAILED(started)) {
            throw HelperError("cannot start " + codec_label(settings.codec) + " at " + std::to_string(settings.width) +
                              "x" + std::to_string(settings.height) + " @ " + std::to_string(fps) + " fps (HRESULT " +
                              hr_text(started) + "): " + encoder_refusal(settings));
        }
        identify();
        expected_ = layout_.payload(settings.width, settings.height);
    }

    size_t expected() const { return expected_; }
    bool hardware() const { return hardware_; }
    const std::string& name() const { return name_; }
    const std::string& rate_control() const { return rate_control_; }
    long long frames() const { return frames_; }

    void write(int64_t start, int64_t duration, const uint8_t* payload, size_t size) {
        if (size != expected_) {
            throw HelperError("frame " + std::to_string(frames_) + " has " + std::to_string(size) + " bytes, expected " +
                              std::to_string(expected_));
        }
        for (auto& audio : audio_) audio->feed(writer_.Get(), start + kTicksPerSecond / 2);
        ComPtr<IMFMediaBuffer> buffer;
        check(mf.CreateMemoryBuffer(static_cast<DWORD>(size), &buffer), "MFCreateMemoryBuffer");
        BYTE* data = nullptr;
        check(buffer->Lock(&data, nullptr, nullptr), "filling a frame buffer");
        std::memcpy(data, payload, size);
        buffer->Unlock();
        buffer->SetCurrentLength(static_cast<DWORD>(size));
        ComPtr<IMFSample> sample;
        check(mf.CreateSample(&sample), "MFCreateSample");
        sample->AddBuffer(buffer.Get());
        sample->SetSampleTime(start);
        sample->SetSampleDuration(duration);
        const HRESULT hr = writer_->WriteSample(video_stream_, sample.Get());
        if (FAILED(hr)) {
            throw HelperError(codec_label(settings_.codec) + " encode failed at frame " + std::to_string(frames_) +
                              ", " + std::to_string(settings_.width) + "x" + std::to_string(settings_.height) +
                              " (HRESULT " + hr_text(hr) + ")");
        }
        ++frames_;
    }

    void finish() {
        if (frames_ == 0) throw HelperError("no frames were received");
        for (auto& audio : audio_) audio->feed(writer_.Get(), -1);
        const std::vector<uint32_t> audio_ids = soundtrack_ids(writer_.Get(), audio_);
        const HRESULT hr = writer_->Finalize();
        if (FAILED(hr)) throw HelperError("finishing " + path_ + " failed (HRESULT " + hr_text(hr) + ")");
        writer_.Reset();
        const bool bt709 = settings_.codec == "h264" && settings_.color.bt709();
        if (bt709 || audio_.size() > 1) {
            const auto range = bt709 ? std::optional<bool>(settings_.color.full_range) : std::nullopt;
            check(write_mp4_metadata(std::filesystem::path(widen(path_)), range, audio_.size() > 1, audio_ids) ? S_OK : E_FAIL,
                  "finishing " + path_);
        }
        if (!settings_.hdr.empty()) verify_hdr(path_, settings_);
    }

private:
    void identify() {
        ComPtr<IMFSinkWriterEx> extended;
        if (FAILED(writer_.As(&extended))) return;
        for (DWORD index = 0;; ++index) {
            GUID category = GUID{};
            ComPtr<IMFTransform> transform;
            if (FAILED(extended->GetTransformForStream(video_stream_, index, &category, &transform))) break;
            if (category != MFT_CATEGORY_VIDEO_ENCODER) continue;
            hardware_ = transform_is_hardware(transform.Get());
            name_ = transform_name(transform.Get(), hardware_);
            ComPtr<ICodecAPI> api;
            VARIANT value;
            VariantInit(&value);
            if (SUCCEEDED(transform->QueryInterface(kCodecApiInterface,
                                                    reinterpret_cast<void**>(api.ReleaseAndGetAddressOf()))) &&
                SUCCEEDED(api->GetValue(&kRateControlMode, &value)) &&
                value.vt == VT_UI4) {
                rate_control_ = value.ulVal == kRateControlQuality ? "quality" : "bitrate";
            }
            VariantClear(&value);
        }
    }

    VideoSettings settings_;
    Layout layout_;
    std::string path_;
    ComPtr<IMFSinkWriter> writer_;
    DWORD video_stream_ = 0;
    std::vector<std::unique_ptr<AudioFeed>> audio_;
    size_t expected_ = 0;
    long long frames_ = 0;
    bool hardware_ = false;
    std::string name_ = "Media Foundation encoder";
    std::string rate_control_ = "unknown";
};

std::unique_ptr<Encoder> open_encoder(const std::string& path, const VideoSettings& settings,
                                      const std::vector<std::string>& wavs, UINT32 aac_bitrate,
                                      const Gpu* gpu) {
    if (gpu) {
        try {
            return std::make_unique<Encoder>(path, settings, wavs, aac_bitrate, gpu);
        } catch (const HelperError& error) {
            std::fprintf(stderr, "localsr-media: hardware encoding failed (%s); encoding in software\n", error.what());
        }
    }
    return std::make_unique<Encoder>(path, settings, wavs, aac_bitrate, nullptr);
}

void validate_codec(const std::string& codec, const std::string& container) {
    if (codec == "prores" || codec == "prores_hq") {
        throw HelperError("Apple ProRes is not provided by Windows system codecs. Choose HEVC, H.264 or AV1.");
    }
    if (codec != "h264" && codec != "hevc") throw HelperError("encode needs --codec h264 or hevc");
    if (!container.empty() && container != "mp4") {
        throw HelperError("Windows system codecs write H.264 and HEVC into MP4. Choose MP4, or select an FFmpeg "
                          "you installed for MKV or MOV.");
    }
}

void command_encode(const Arguments& args) {
    args.only("encode", {"adapter", "software", "output", "codec", "container", "hdr", "quality", "bitrate",
                         "no-reordering", "rotation", "aac-bitrate", "mastering-display", "content-light", "audio"});
    const std::string output = args.text("output");
    if (output.empty()) throw HelperError("encode needs --output");
    VideoSettings settings;
    settings.codec = args.text("codec");
    validate_codec(settings.codec, args.text("container"));
    settings.hdr = args.text("hdr");
    if (!settings.hdr.empty() && settings.hdr != "HLG" && settings.hdr != "PQ") throw HelperError("--hdr must be HLG or PQ");
    if (!settings.hdr.empty() && settings.codec != "hevc") throw HelperError("HDR export needs HEVC");
    settings.quality = args.number("quality", 0.7);
    settings.bitrate = static_cast<UINT32>(std::clamp<long long>(args.integer("bitrate", 0), 0, 0xFFFFFFFFLL));
    settings.no_reordering = args.flag("no-reordering");
    settings.rotation = static_cast<int>(args.integer("rotation", 0));
    const UINT32 aac_bitrate = static_cast<UINT32>(std::clamp<long long>(args.integer("aac-bitrate", 192000), 0, 1 << 30));
    if (!settings.hdr.empty() && args.options.count("mastering-display"))
        settings.mastering = hex_bytes(args.text("mastering-display"), 24, "mastering-display");
    if (!settings.hdr.empty() && args.options.count("content-light"))
        settings.light = hex_bytes(args.text("content-light"), 4, "content-light");

    const Json header = Json::parse(read_line());
    const Json* tag = header.find("stream");
    if (tag == nullptr || tag->text() != kStreamTag) throw HelperError("unexpected stream header");
    const Json* width = header.find("width");
    const Json* height = header.find("height");
    if (width == nullptr || height == nullptr || width->integer() <= 0 || height->integer() <= 0) {
        throw HelperError("stream header needs width and height");
    }
    settings.width = static_cast<UINT32>(width->integer());
    settings.height = static_cast<UINT32>(height->integer());
    if (const Json* sar = header.find("sar")) {
        if (sar->items().size() == 2 && sar->items()[0].integer() > 0 && sar->items()[1].integer() > 0) {
            settings.sar_n = static_cast<UINT32>(sar->items()[0].integer());
            settings.sar_d = static_cast<UINT32>(sar->items()[1].integer());
        }
    }
    if (const Json* color = header.find("color")) {
        if (const Json* item = color->find("primaries")) settings.color.primaries = item->text();
        if (const Json* item = color->find("transfer")) settings.color.transfer = item->text();
        if (const Json* item = color->find("matrix")) settings.color.matrix = item->text();
    }
    if (const Json* full = header.find("full_range")) settings.color.full_range = full->boolean();
    settings.format = header.find("format") ? header.find("format")->text("nv12") : "nv12";
    Layout::from(settings.format);
    const Json* timescale_value = header.find("timescale");
    const int64_t timescale = std::max<int64_t>(1, timescale_value ? timescale_value->integer(90000) : 90000);
    settings.fps = header.find("fps") ? header.find("fps")->number(0.0) : 0.0;
    if (!settings.hdr.empty() && settings.format != "p010le") throw HelperError("HDR export needs p010le frames");

    Session session;
    std::optional<Gpu> gpu = open_gpu(args);
    const std::vector<std::string> wavs = args.values.count("audio") ? args.values.at("audio") : std::vector<std::string>();
    auto encoder = open_encoder(output, settings, wavs, aac_bitrate, gpu ? &*gpu : nullptr);
    std::vector<uint8_t> payload(encoder->expected());
    std::optional<int64_t> origin;
    const int64_t default_duration = rescale(1, static_cast<int64_t>(std::llround((settings.fps > 0 ? settings.fps : 30.0) * 1000.0)),
                                             kTicksPerSecond * 1000);
    while (auto record = FrameHeader::read()) {
        if (record->length != encoder->expected()) {
            throw HelperError("frame " + std::to_string(encoder->frames()) + " has " + std::to_string(record->length) +
                              " bytes, expected " + std::to_string(encoder->expected()));
        }
        if (read_exactly(payload.data(), payload.size()) != payload.size()) {
            throw HelperError("truncated frame " + std::to_string(encoder->frames()));
        }
        // The file starts at the first frame's timestamp, as AVAssetWriter's session does.
        if (!origin) origin = record->pts;
        const int64_t start = rescale(record->pts - *origin, timescale, kTicksPerSecond);
        const int64_t duration = record->duration > 0 ? rescale(record->duration, timescale, kTicksPerSecond) : default_duration;
        try {
            encoder->write(start, duration, payload.data(), payload.size());
        } catch (const HelperError&) {
            if (!gpu || encoder->frames() != 0) throw;
            encoder.reset();
            gpu.reset();
            encoder = open_encoder(output, settings, wavs, aac_bitrate, nullptr);
            encoder->write(start, duration, payload.data(), payload.size());
        }
    }
    encoder->finish();
    Json result = Json::object();
    result["frames"] = encoder->frames();
    result["output"] = output;
    result["codec"] = settings.codec;
    result["hdr"] = settings.hdr;
    result["encoder"] = encoder->name();
    result["hardware"] = encoder->hardware();
    result["rate_control"] = encoder->rate_control();
    print_json(result);
}

// Add AAC soundtracks to a picture `encode` already wrote, as `encode` would have
// with the same WAVs. Each WAV is encoded exactly as `encode` encodes it, into a
// soundtrack-only MP4 beside the output; the output is then the picture file with
// that media data appended and the soundtrack tracks added to its movie header. The
// picture's own bytes, sample table, timing and sample description (parameter sets,
// colour, HDR10 mastering display and content light level) stay as they are, and no
// video decoder or encoder runs (so this also works for HEVC without the HEVC Video
// Extensions).
void command_mux(const Arguments& args) {
    args.only("mux", {"video", "output", "container", "audio", "aac-bitrate"});
    const std::string video = args.text("video");
    const std::string output = args.text("output");
    if (video.empty() || output.empty()) throw HelperError("mux needs --video and --output");
    const std::string container = args.text("container", "mp4");
    if (container != "mp4") {
        throw HelperError("Windows system codecs write H.264 and HEVC into MP4. Choose MP4, or select an FFmpeg "
                          "you installed for MKV or MOV.");
    }
    const UINT32 aac_bitrate = static_cast<UINT32>(std::clamp<long long>(args.integer("aac-bitrate", 192000), 0, 1 << 30));
    if (!args.values.count("audio")) throw HelperError("mux needs --audio");
    const std::vector<std::string> wavs = args.values.at("audio");

    std::ifstream picture(std::filesystem::path(widen(video)), std::ios::binary);
    if (!picture) throw HelperError("cannot read " + video);
    const auto picture_boxes = file_boxes(picture);
    // The Media Foundation sink writes moov after the media data: everything before
    // it keeps its offsets, so the picture's chunk offsets stay valid.
    if (picture_boxes.empty() || std::memcmp(picture_boxes.back().type, "moov", 4) != 0 ||
        std::count_if(picture_boxes.begin(), picture_boxes.end(),
                      [](const FileBox& box) { return std::memcmp(box.type, "moov", 4) == 0; }) != 1) {
        throw HelperError(video + " is not an MP4 movie with its header at the end");
    }
    std::vector<uint8_t> movie;
    const auto movie_offset = read_mp4_movie(picture, movie);
    if (!movie_offset || static_cast<uint64_t>(*movie_offset) != picture_boxes.back().offset) {
        throw HelperError(video + " has no readable movie header");
    }
    picture.close();

    const std::wstring wide = widen(output);
    const std::wstring soundtrack_path = wide + L".soundtrack.mp4";
    struct Remove {
        std::wstring path;
        ~Remove() { DeleteFileW(path.c_str()); }
    } remove_soundtrack{soundtrack_path};
    DeleteFileW(wide.c_str());
    {
        Session session;
        ComPtr<IMFAttributes> attrs = attributes(1);
        attrs->SetGUID(MF_TRANSCODE_CONTAINERTYPE, MFTranscodeContainerType_MPEG4);
        ComPtr<IMFSinkWriter> writer;
        check(mf.CreateSinkWriterFromURL(soundtrack_path.c_str(), nullptr, attrs.Get(), &writer),
              "creating the soundtrack for " + output);
        auto audio = open_soundtracks(writer.Get(), wavs, aac_bitrate);
        check(writer->BeginWriting(), "starting the soundtrack for " + output);
        for (auto& track : audio) track->feed(writer.Get(), -1);
        const std::vector<uint32_t> audio_ids = soundtrack_ids(writer.Get(), audio);
        const HRESULT finished = writer->Finalize();
        if (FAILED(finished)) throw HelperError("finishing the soundtrack failed (HRESULT " + hr_text(finished) + ")");
        writer.Reset();
        if (audio.size() > 1 &&
            !rewrite_mp4_movie(std::filesystem::path(soundtrack_path),
                               [&](std::vector<uint8_t>& sound) { order_mp4_audio(sound, audio_ids); return true; })) {
            throw HelperError("ordering the soundtracks for " + output + " failed");
        }
    }

    std::ifstream sound(std::filesystem::path(soundtrack_path), std::ios::binary);
    const auto sound_boxes = file_boxes(sound);
    std::vector<uint8_t> sound_movie;
    if (!read_mp4_movie(sound, sound_movie)) throw HelperError("the soundtrack has no movie header");
    const auto tracks = mp4_audio_tracks(sound_movie);
    if (tracks.size() != wavs.size()) throw HelperError("the soundtrack has " + std::to_string(tracks.size()) + " tracks");

    if (!CopyFileW(widen(video).c_str(), wide.c_str(), FALSE)) {
        throw HelperError("copying " + video + " failed (error " + std::to_string(GetLastError()) + ")");
    }
    std::error_code error;
    std::filesystem::resize_file(std::filesystem::path(wide), static_cast<uint64_t>(*movie_offset), error);
    if (error) throw HelperError("preparing " + output + " failed: " + error.message());
    std::fstream out(std::filesystem::path(wide), std::ios::binary | std::ios::in | std::ios::out);
    out.seekp(0, std::ios::end);
    // Where each of the soundtrack file's media data boxes lands in the output.
    std::vector<std::pair<FileBox, uint64_t>> media;
    for (const auto& box : sound_boxes) {
        if (std::memcmp(box.type, "mdat", 4) != 0) continue;
        media.emplace_back(box, static_cast<uint64_t>(out.tellp()));
        copy_bytes(sound, box.offset, box.size, out);
    }
    const auto shift = [&](uint64_t offset) {
        for (const auto& [box, at] : media) {
            if (offset >= box.offset && offset < box.offset + box.size) return offset - box.offset + at;
        }
        throw HelperError("a soundtrack chunk lies outside its media data");
    };

    const auto moov = find_mp4_box(movie, 0, movie.size(), "moov");
    const auto mvhd = moov ? find_mp4_box(movie, moov->offset + 8, moov->end, "mvhd") : std::nullopt;
    const auto sound_moov = find_mp4_box(sound_movie, 0, sound_movie.size(), "moov");
    const auto sound_mvhd = sound_moov ? find_mp4_box(sound_movie, sound_moov->offset + 8, sound_moov->end, "mvhd") : std::nullopt;
    if (!mvhd || !sound_mvhd || mvhd->end - mvhd->offset < 108) throw HelperError("damaged movie header");
    const Timing timing = header_timing(movie, *mvhd);
    const uint32_t sound_scale = header_timing(sound_movie, *sound_mvhd).timescale;
    if (timing.timescale == 0 || sound_scale == 0) throw HelperError("damaged movie timescale");
    const size_t next_id_at = mvhd->end - 4;
    uint32_t next_id = big_endian(movie, next_id_at, 4);
    uint64_t duration = read_field(movie, timing.duration, timing.width);
    std::vector<uint8_t> added;
    for (const auto& track : tracks) {
        uint64_t length = 0;
        const std::vector<uint8_t> source(sound_movie.begin() + track.track.offset, sound_movie.begin() + track.track.end);
        const auto moved = moved_audio_track(source, next_id++, sound_scale, timing.timescale, shift, length);
        added.insert(added.end(), moved.begin(), moved.end());
        duration = std::max(duration, length);
    }
    if (timing.width == 4 && duration > UINT32_MAX) throw HelperError("the soundtrack is too long for this movie header");
    put_big_endian(movie, timing.duration, duration, timing.width);
    put_big_endian(movie, next_id_at, next_id, 4);
    // The new tracks follow the picture's last track.
    size_t insert_at = moov->offset + 8;
    for (size_t offset = moov->offset + 8; const auto trak = find_mp4_box(movie, offset, moov->end, "trak");) {
        insert_at = trak->end;
        offset = trak->end;
    }
    if (!replace_mp4_box(movie, {*moov}, Mp4Box{insert_at, insert_at}, added)) throw HelperError("the movie header is too large");
    out.seekp(0, std::ios::end);
    out.write(reinterpret_cast<const char*>(movie.data()), static_cast<std::streamsize>(movie.size()));
    out.close();
    if (!out) throw HelperError("writing " + output + " failed");
    Json result = Json::object();
    result["output"] = output;
    result["audio_tracks"] = static_cast<long long>(tracks.size());
    print_json(result);
}

// MARK: - Probes

std::wstring temporary_file(const wchar_t* suffix) {
    wchar_t directory[MAX_PATH + 1];
    const DWORD length = GetTempPathW(MAX_PATH + 1, directory);
    if (length == 0 || length > MAX_PATH) throw HelperError("no temporary folder");
    wchar_t name[64];
    std::swprintf(name, std::size(name), L"localsr-media-%lu-%llu%ls", GetCurrentProcessId(),
                  static_cast<unsigned long long>(GetTickCount64()), suffix);
    static unsigned counter = 0;
    return std::wstring(directory) + std::to_wstring(++counter) + L"-" + name;
}

class TemporaryFile {
public:
    explicit TemporaryFile(const wchar_t* suffix) : path_(temporary_file(suffix)) {}
    ~TemporaryFile() { DeleteFileW(path_.c_str()); }
    TemporaryFile(const TemporaryFile&) = delete;
    TemporaryFile& operator=(const TemporaryFile&) = delete;
    std::string utf8() const { return narrow(path_.c_str()); }

private:
    std::wstring path_;
};

std::vector<uint8_t> test_frame(UINT32 width, UINT32 height, const Layout& layout, int index) {
    std::vector<uint8_t> payload(layout.payload(width, height));
    if (layout.bytes_per_sample == 1) {
        for (UINT32 y = 0; y < height; ++y) {
            for (UINT32 x = 0; x < width; ++x) {
                payload[y * width + x] = static_cast<uint8_t>(32 + (x * 180) / std::max<UINT32>(1, width - 1) + index);
            }
        }
        std::fill(payload.begin() + static_cast<std::ptrdiff_t>(width) * height, payload.end(), uint8_t{128});
    } else {
        auto* samples = reinterpret_cast<uint16_t*>(payload.data());
        std::fill(samples, samples + payload.size() / 2, static_cast<uint16_t>(512 << 6));
    }
    return payload;
}

// Encode a few frames exactly as an export would; the encoder, or the reason it refused.
struct EncodeTrial {
    bool ok = false;
    bool hardware = false;
    std::string encoder;
    std::string reason;
};

EncodeTrial try_encode(const VideoSettings& settings, const Gpu* gpu, const std::string& path, int frames) {
    EncodeTrial trial;
    try {
        Encoder encoder(path, settings, {}, 0, gpu);
        const Layout layout = Layout::from(settings.format);
        const int64_t step = rescale(1, static_cast<int64_t>(std::llround((settings.fps > 0 ? settings.fps : 30.0) * 1000)),
                                     kTicksPerSecond * 1000);
        for (int i = 0; i < frames; ++i) {
            const auto payload = test_frame(settings.width, settings.height, layout, i);
            encoder.write(i * step, step, payload.data(), payload.size());
        }
        encoder.finish();
        trial.ok = true;
        trial.hardware = encoder.hardware();
        trial.encoder = encoder.name();
    } catch (const std::exception& error) {
        trial.reason = error.what();
    }
    return trial;
}

bool probe_aac(UINT32 rate, UINT32 channels) {
    if (transform_count(MFT_CATEGORY_AUDIO_ENCODER, MFMediaType_Audio, MFAudioFormat_AAC, false, false) == 0)
        return false;
    try {
        TemporaryFile wav(L".wav");
        {
            WavWriter pcm(wav.utf8(), rate, channels, channels == 6 ? 0x3Fu : 0u);
            std::vector<uint8_t> silence(static_cast<size_t>(rate / 5) * channels * 2, 0);
            pcm.write(silence.data(), silence.size());
            pcm.finish();
        }
        TemporaryFile mp4(L".m4a");
        {
            auto attrs = attributes(1);
            attrs->SetGUID(MF_TRANSCODE_CONTAINERTYPE, MFTranscodeContainerType_MPEG4);
            ComPtr<IMFSinkWriter> writer;
            check(mf.CreateSinkWriterFromURL(widen(mp4.utf8()).c_str(), nullptr, attrs.Get(), &writer),
                  "creating the AAC test file");
            AudioFeed audio(writer.Get(), wav.utf8(), 192000);
            check(writer->BeginWriting(), "starting the AAC test");
            audio.feed(writer.Get(), -1);
            check(writer->Finalize(), "finishing the AAC test");
        }
        const AssetInfo info = inspect(mp4.utf8());
        return info.readable && info.audio.size() == 1 && info.audio[0].decodable &&
               info.audio[0].sample_rate == rate;
    } catch (const HelperError&) {
        return false;
    }
}

void command_canencode(const Arguments& args) {
    args.only("canencode", {"adapter", "software", "codec", "audio-rate", "audio-channels", "width", "height", "fps",
                            "color", "hdr", "bit-depth"});
    Session session;
    Json result = Json::object();
    result["prores"] = false;
    const std::string codec = args.text("codec");
    if (args.options.count("audio-rate")) {
        // Media Foundation's AAC encoder: 44.1 or 48 kHz, mono, stereo or 5.1.
        const long long rate = args.integer("audio-rate", 0);
        const long long channels = args.integer("audio-channels", 2);
        bool ok = (rate == 44100 || rate == 48000) && (channels == 1 || channels == 2 || channels == 6) &&
                  probe_aac(static_cast<UINT32>(rate), static_cast<UINT32>(channels));
        result["aac"] = ok;
        print_json(result);
        return;
    }
    std::optional<Gpu> gpu = open_gpu(args);
    VideoSettings settings;
    settings.width = static_cast<UINT32>(args.integer("width", 1920));
    settings.height = static_cast<UINT32>(args.integer("height", 1080));
    settings.fps = args.number("fps", 0.0);
    const std::string names = args.text("color", "bt709,bt709,bt709");
    std::vector<std::string> parts;
    size_t begin = 0;
    while (true) {
        const size_t comma = names.find(',', begin);
        parts.push_back(names.substr(begin, comma == std::string::npos ? std::string::npos : comma - begin));
        if (comma == std::string::npos) break;
        begin = comma + 1;
    }
    if (parts.size() == 3) {
        settings.color.primaries = parts[0];
        settings.color.transfer = parts[1];
        settings.color.matrix = parts[2];
    }
    settings.hdr = args.text("hdr");
    if (!settings.hdr.empty() || args.integer("bit-depth", 8) == 10) settings.format = "p010le";
    if (settings.hdr == "PQ") {
        settings.mastering = hex_bytes("21349baa199608fc8a4839083d1340420098968000000032", 24, "mastering-display");
        settings.light = hex_bytes("03e80190", 4, "content-light");
    }
    std::vector<std::string> codecs;
    if (codec == "h264" || codec == "hevc") {
        codecs.push_back(codec);
    } else if (codec.empty()) {
        codecs = {"h264", "hevc"};
    }
    for (const auto& name : codecs) {
        settings.codec = name;
        bool ok = false;
        if (settings.main10() && name != "hevc") {
            ok = false;
        } else {
            TemporaryFile file(L".mp4");
            EncodeTrial trial = try_encode(settings, gpu ? &*gpu : nullptr, file.utf8(), 4);
            if (!trial.ok && gpu) trial = try_encode(settings, nullptr, file.utf8(), 4);
            ok = trial.ok;
            result[name + "_hardware"] = trial.hardware;
            if (trial.ok) {
                result[name + "_encoder"] = trial.encoder;
            } else {
                result[name + "_reason"] = trial.reason;
            }
        }
        result[name] = ok;
    }
    if (!settings.hdr.empty()) result["hdr"] = result.find("hevc") ? result["hevc"].boolean() : false;
    result["adapter"] = gpu ? gpu->adapter.json() : Json();
    print_json(result);
}

Json registered(const GUID& category, const GUID& major, std::initializer_list<std::pair<const char*, GUID>> formats,
                bool input) {
    Json result = Json::object();
    for (const auto& format : formats) {
        result[format.first] = transform_count(category, major, format.second, input, false) > 0;
    }
    return result;
}

// Encode a short H.264 clip and decode it again: the helper counts only if both work.
void command_selftest(const Arguments& args) {
    args.only("selftest", {"adapter", "software"});
    const auto started = std::chrono::steady_clock::now();
    Json result = Json::object();
    try {
        Session session;
        std::optional<Gpu> gpu = open_gpu(args);
        result["adapter"] = gpu ? gpu->adapter.json() : Json();
        result["decoders"] = registered(MFT_CATEGORY_VIDEO_DECODER, MFMediaType_Video,
                                        {{"h264", MFVideoFormat_H264}, {"hevc", MFVideoFormat_HEVC}}, true);
        result["decoders"]["aac"] =
            transform_count(MFT_CATEGORY_AUDIO_DECODER, MFMediaType_Audio, MFAudioFormat_AAC, true, false) > 0;
        result["encoders"] = registered(MFT_CATEGORY_VIDEO_ENCODER, MFMediaType_Video,
                                        {{"h264", MFVideoFormat_H264}, {"hevc", MFVideoFormat_HEVC}}, false);
        result["encoders"]["aac"] =
            transform_count(MFT_CATEGORY_AUDIO_ENCODER, MFMediaType_Audio, MFAudioFormat_AAC, false, false) > 0;

        VideoSettings settings;
        settings.width = 256;
        settings.height = 144;
        settings.fps = 30.0;
        settings.color = ColorTags{"bt709", "bt709", "bt709", false};
        settings.no_reordering = true;
        constexpr int kFrames = 8;
        TemporaryFile file(L".mp4");
        EncodeTrial trial = try_encode(settings, gpu ? &*gpu : nullptr, file.utf8(), kFrames);
        if (!trial.ok && gpu) trial = try_encode(settings, nullptr, file.utf8(), kFrames);
        if (!trial.ok) throw HelperError("H.264 encoding failed: " + trial.reason);
        Json encode = Json::object();
        encode["codec"] = "h264";
        encode["encoder"] = trial.encoder;
        encode["hardware"] = trial.hardware;
        result["encode"] = encode;

        const AssetInfo info = inspect(file.utf8());
        if (!info.video || !info.video->decodable) throw HelperError("the H.264 test clip cannot be decoded");
        if (info.video->width != settings.width || info.video->height != settings.height) {
            throw HelperError("the H.264 test clip came back at " + std::to_string(info.video->width) + "x" +
                              std::to_string(info.video->height));
        }
        const Layout layout = Layout::from("nv12");
        const auto reference = test_frame(settings.width, settings.height, layout, 0);
        int frames = 0;
        bool hardware = false;
        double mean_error = 0.0;
        auto decode_with = [&](const Gpu* device) {
            VideoDecoder decoder(file.utf8(), *info.video, layout, device);
            hardware = decoder.hardware();
            DecodedFrame frame;
            frames = 0;
            while (decoder.next(frame)) {
                if (frames == 0) {
                    const auto& payload = decoder.payload();
                    double total = 0.0;
                    const size_t luma = static_cast<size_t>(settings.width) * settings.height;
                    for (size_t i = 0; i < luma; ++i) total += std::abs(int(payload[i]) - int(reference[i]));
                    mean_error = total / static_cast<double>(luma);
                }
                ++frames;
            }
        };
        bool decoded = false;
        if (gpu) {
            try {
                decode_with(&*gpu);
                decoded = frames == kFrames;
            } catch (const HelperError&) {
                decoded = false;
            }
        }
        if (!decoded) decode_with(nullptr);
        if (frames != kFrames) {
            throw HelperError("decoding the H.264 test clip gave " + std::to_string(frames) + " of " +
                              std::to_string(kFrames) + " frames");
        }
        if (mean_error > 6.0) throw HelperError("the decoded H.264 test clip differs from what was encoded");
        Json decode = Json::object();
        decode["frames"] = frames;
        decode["hardware"] = hardware;
        decode["mean_error"] = mean_error;
        result["decode"] = decode;
        result["ok"] = true;
    } catch (const std::exception& error) {
        result["ok"] = false;
        result["reason"] = std::string(error.what());
    }
    result["seconds"] = std::chrono::duration<double>(std::chrono::steady_clock::now() - started).count();
    print_json(result);
    if (!result["ok"].boolean()) throw HelperError(result["reason"].text());
}

void command_version() {
    Json result = Json::object();
    result["helper"] = "localsr-media";
    result["version"] = kHelperVersion;
    result["platform"] = "Windows";
    result["stream"] = kStreamTag;
    print_json(result);
}

}  // namespace

int wmain(int argc, wchar_t** argv) {
    // No error dialogs from a helper that runs without a window.
    SetErrorMode(SEM_FAILCRITICALERRORS | SEM_NOOPENFILEERRORBOX);
    SetDefaultDllDirectories(LOAD_LIBRARY_SEARCH_SYSTEM32);
    _setmode(_fileno(stdin), _O_BINARY);
    _setmode(_fileno(stdout), _O_BINARY);
    try {
        if (argc < 2) throw HelperError("usage: localsr-media version|selftest|probe|decode|canencode|encode|mux ...");
        const std::string command = narrow(argv[1]);
        const Arguments args(argc, argv, 2);
        if (command == "version") {
            args.only("version", {});
            command_version();
        } else if (command == "selftest") {
            command_selftest(args);
        } else if (command == "probe") {
            command_probe(args);
        } else if (command == "decode") {
            command_decode(args);
        } else if (command == "encode") {
            command_encode(args);
        } else if (command == "mux") {
            command_mux(args);
        } else if (command == "canencode") {
            command_canencode(args);
        } else {
            throw HelperError("unknown command " + command);
        }
    } catch (const std::exception& error) {
        std::fprintf(stderr, "localsr-media: %s\n", error.what());
        std::fflush(stderr);
        return 1;
    }
    std::fflush(stdout);
    return 0;
}
