// localsr-media: LocalSR's bridge to the codecs that ship with macOS.
//
// LocalSR's own media runtime deliberately contains no H.264, HEVC or AAC code.
// macOS does, with Apple's licences, behind AVFoundation. This small program
// reads such files with AVAssetReader and writes them with AVAssetWriter, and
// exchanges raw frames with the LocalSR worker over pipes, so no codec code is
// ever loaded into LocalSR itself.
//
//   localsr-media version
//   localsr-media probe <file>
//   localsr-media decode <file> [--audio out.wav] [--max-frames N] [--no-video]
//                        [--start-seconds S --duration-seconds S]
//   localsr-media canencode [--width N --height N]
//   localsr-media encode --output out.mp4 --codec h264|hevc|prores|prores_hq [--quality 0..1]
//                        [--container mp4|mov] [--bitrate N] [--hdr HLG|PQ]
//                        [--mastering-display HEX24 [--content-light HEX4]]
//                        [--audio in.wav] [--aac-bitrate N] [--rotation DEG] < frames
//   localsr-media mux --video in.mp4 --output out.mp4 [--container mp4|mov]
//                     [--audio in.wav ...] [--aac-bitrate N]
//
// Frame stream (both directions): one JSON header line, then for each frame a
// 16-byte little-endian record (pts int64, duration int32, payload uint32) and
// the payload: tightly packed nv12 (8-bit), p010le or p210le (10-bit) planes.

import AVFoundation
import CoreMedia
import CoreVideo
import Foundation
import VideoToolbox

let helperVersion = 5
let streamTag = "localsr-media/1"

// MARK: - Process helpers

struct HelperError: Error, CustomStringConvertible {
    let description: String
    init(_ description: String) { self.description = description }
}

/// localizedDescription hides the VideoToolbox/OSStatus cause (and disk-full codes).
/// Preserve the complete NSError chain so a failed real-Mac export is diagnosable.
func errorDetails(_ error: Error?) -> String {
    guard let error else { return "unknown error" }
    let ns = error as NSError
    var detail = "\(ns.domain) (\(ns.code)): \(ns.localizedDescription)"
    if let reason = ns.localizedFailureReason { detail += "; \(reason)" }
    if let underlying = ns.userInfo[NSUnderlyingErrorKey] as? Error {
        detail += "; caused by \(errorDetails(underlying))"
    }
    return detail
}

func fail(_ message: String) -> Never {
    FileHandle.standardError.write(Data((message + "\n").utf8))
    exit(1)
}

func writeAll(_ descriptor: Int32, _ pointer: UnsafeRawPointer, _ count: Int) throws {
    var written = 0
    while written < count {
        let result = write(descriptor, pointer.advanced(by: written), count - written)
        if result < 0 {
            if errno == EINTR { continue }
            throw HelperError("write failed: \(String(cString: strerror(errno)))")
        }
        written += result
    }
}

func writeAll(_ descriptor: Int32, _ data: Data) throws {
    try data.withUnsafeBytes { buffer in
        if let base = buffer.baseAddress { try writeAll(descriptor, base, buffer.count) }
    }
}

/// Read exactly `count` bytes, or fewer only at end of input.
func readExactly(_ descriptor: Int32, into pointer: UnsafeMutableRawPointer, count: Int) throws -> Int {
    var total = 0
    while total < count {
        let result = read(descriptor, pointer.advanced(by: total), count - total)
        if result < 0 {
            if errno == EINTR { continue }
            throw HelperError("read failed: \(String(cString: strerror(errno)))")
        }
        if result == 0 { break }
        total += result
    }
    return total
}

func readLine(_ descriptor: Int32) throws -> String {
    var bytes: [UInt8] = []
    var byte: UInt8 = 0
    while true {
        let result = try readExactly(descriptor, into: &byte, count: 1)
        if result == 0 || byte == 0x0A { break }
        bytes.append(byte)
        if bytes.count > 65536 { throw HelperError("stream header is too long") }
    }
    guard let line = String(bytes: bytes, encoding: .utf8) else {
        throw HelperError("stream header is not UTF-8")
    }
    return line
}

func jsonData(_ object: Any) throws -> Data {
    try JSONSerialization.data(withJSONObject: object, options: [.sortedKeys])
}

func orNull(_ value: Any?) -> Any { value ?? NSNull() }

func printJSON(_ object: Any) throws {
    var data = try jsonData(object)
    data.append(0x0A)
    try writeAll(STDOUT_FILENO, data)
}

/// Run an async AVFoundation call from this synchronous command-line tool.
func awaitResult<T>(_ body: @escaping () async throws -> T) throws -> T {
    let semaphore = DispatchSemaphore(value: 0)
    var outcome: Result<T, Error>?
    Task {
        do { outcome = .success(try await body()) } catch { outcome = .failure(error) }
        semaphore.signal()
    }
    semaphore.wait()
    return try outcome!.get()
}

struct Arguments {
    var positional: [String] = []
    var options: [String: String] = [:]
    var values: [String: [String]] = [:]
    var flags: Set<String> = []

    init(_ raw: ArraySlice<String>) throws {
        var iterator = raw.makeIterator()
        while let item = iterator.next() {
            guard item.hasPrefix("--") else {
                positional.append(item)
                continue
            }
            let name = String(item.dropFirst(2))
            if ["no-video", "no-audio", "no-reordering"].contains(name) {
                flags.insert(name)
            } else if let value = iterator.next() {
                options[name] = value
                values[name, default: []].append(value)
            } else {
                throw HelperError("missing value for --\(name)")
            }
        }
    }

    func int(_ name: String, default value: Int) throws -> Int {
        guard let text = options[name] else { return value }
        guard let number = Int(text) else { throw HelperError("--\(name) expects an integer") }
        return number
    }

    func double(_ name: String, default value: Double) throws -> Double {
        guard let text = options[name] else { return value }
        guard let number = Double(text) else { throw HelperError("--\(name) expects a number") }
        return number
    }
}

// MARK: - Colour and format descriptions

/// FFmpeg's names for the colour tags CoreMedia uses, so LocalSR can tag its
/// lossless intermediate exactly like the source.
let primariesNames: [String: String] = [
    kCMFormatDescriptionColorPrimaries_ITU_R_709_2 as String: "bt709",
    kCMFormatDescriptionColorPrimaries_ITU_R_2020 as String: "bt2020",
    kCMFormatDescriptionColorPrimaries_EBU_3213 as String: "bt470bg",
    kCMFormatDescriptionColorPrimaries_SMPTE_C as String: "smpte170m",
    kCMFormatDescriptionColorPrimaries_P3_D65 as String: "smpte432",
    kCMFormatDescriptionColorPrimaries_DCI_P3 as String: "smpte431",
]
let transferNames: [String: String] = [
    kCMFormatDescriptionTransferFunction_ITU_R_709_2 as String: "bt709",
    kCMFormatDescriptionTransferFunction_ITU_R_2020 as String: "bt2020-10",
    kCMFormatDescriptionTransferFunction_ITU_R_2100_HLG as String: "arib-std-b67",
    kCMFormatDescriptionTransferFunction_SMPTE_ST_2084_PQ as String: "smpte2084",
    kCMFormatDescriptionTransferFunction_SMPTE_240M_1995 as String: "smpte240m",
    kCMFormatDescriptionTransferFunction_sRGB as String: "iec61966-2-1",
    kCMFormatDescriptionTransferFunction_Linear as String: "linear",
    kCMFormatDescriptionTransferFunction_SMPTE_ST_428_1 as String: "smpte428",
]
let matrixNames: [String: String] = [
    kCMFormatDescriptionYCbCrMatrix_ITU_R_709_2 as String: "bt709",
    kCMFormatDescriptionYCbCrMatrix_ITU_R_2020 as String: "bt2020nc",
    kCMFormatDescriptionYCbCrMatrix_ITU_R_601_4 as String: "smpte170m",
    kCMFormatDescriptionYCbCrMatrix_SMPTE_240M_1995 as String: "smpte240m",
]

/// H.273 code points, for tags CoreMedia only knows by number ("YCbCrMatrix#5").
let primariesCodes = [1: "bt709", 4: "bt470m", 5: "bt470bg", 6: "smpte170m", 7: "smpte240m", 8: "film", 9: "bt2020", 10: "smpte428", 11: "smpte431", 12: "smpte432"]
let transferCodes = [1: "bt709", 4: "gamma22", 5: "gamma28", 6: "smpte170m", 7: "smpte240m", 8: "linear", 11: "iec61966-2-4", 13: "iec61966-2-1", 14: "bt2020-10", 15: "bt2020-12", 16: "smpte2084", 17: "smpte428", 18: "arib-std-b67"]
let matrixCodes = [0: "rgb", 1: "bt709", 4: "fcc", 5: "bt470bg", 6: "smpte170m", 7: "smpte240m", 8: "ycgco", 9: "bt2020nc", 10: "bt2020c"]

func lookup(_ table: [String: String], codes: [Int: String], _ value: CFPropertyList?) -> String {
    guard let text = value as? String else { return "" }
    if let name = table[text] { return name }
    if let hash = text.lastIndex(of: "#"), let code = Int(text[text.index(after: hash)...]) {
        return codes[code] ?? ""
    }
    return ""
}

/// FFmpeg colour tag names to AVFoundation / CoreMedia constants for encoding.
/// AVFoundation uses AVVideoTransferFunction_ITU_R_709_2 for BT.601 / SMPTE 170M
/// (same curve; see AVVideoSettings.h SD colorimetry) and AVVideoYCbCrMatrix_ITU_R_601_4
/// for both smpte170m and bt470bg (identical BT.601 Y'CbCr coefficients).
let encodePrimaries: [String: String] = [
    "bt709": AVVideoColorPrimaries_ITU_R_709_2,
    "bt2020": AVVideoColorPrimaries_ITU_R_2020,
    "bt470bg": AVVideoColorPrimaries_EBU_3213,
    "smpte170m": AVVideoColorPrimaries_SMPTE_C,
    "smpte432": AVVideoColorPrimaries_P3_D65,
    "smpte431": kCMFormatDescriptionColorPrimaries_DCI_P3 as String,
]
let encodeTransfers: [String: String] = [
    "bt709": AVVideoTransferFunction_ITU_R_709_2,
    "smpte170m": AVVideoTransferFunction_ITU_R_709_2,
    "bt2020-10": kCMFormatDescriptionTransferFunction_ITU_R_2020 as String,
    "bt2020-12": kCMFormatDescriptionTransferFunction_ITU_R_2020 as String,
    "arib-std-b67": AVVideoTransferFunction_ITU_R_2100_HLG,
    "smpte2084": AVVideoTransferFunction_SMPTE_ST_2084_PQ,
    "smpte240m": AVVideoTransferFunction_SMPTE_240M_1995,
    "iec61966-2-1": kCMFormatDescriptionTransferFunction_sRGB as String,
    "linear": AVVideoTransferFunction_Linear,
    "smpte428": kCMFormatDescriptionTransferFunction_SMPTE_ST_428_1 as String,
]
let encodeMatrices: [String: String] = [
    "bt709": AVVideoYCbCrMatrix_ITU_R_709_2,
    "bt2020nc": AVVideoYCbCrMatrix_ITU_R_2020,
    "smpte170m": AVVideoYCbCrMatrix_ITU_R_601_4,
    "bt470bg": AVVideoYCbCrMatrix_ITU_R_601_4,
    "bt601": AVVideoYCbCrMatrix_ITU_R_601_4,
    "smpte240m": AVVideoYCbCrMatrix_SMPTE_240M_1995,
]

struct ColorTags {
    var primaries = ""
    var transfer = ""
    var matrix = ""
    var fullRange = false

    var json: [String: Any] {
        ["primaries": primaries, "transfer": transfer, "matrix": matrix]
    }

    var hdr: String {
        switch transfer {
        case "arib-std-b67": return "HLG"
        case "smpte2084": return "PQ"
        default: return ""
        }
    }
}

func colorTags(from description: CMFormatDescription) -> ColorTags {
    var tags = ColorTags()
    tags.primaries = lookup(
        primariesNames, codes: primariesCodes,
        CMFormatDescriptionGetExtension(description, extensionKey: kCMFormatDescriptionExtension_ColorPrimaries))
    tags.transfer = lookup(
        transferNames, codes: transferCodes,
        CMFormatDescriptionGetExtension(description, extensionKey: kCMFormatDescriptionExtension_TransferFunction))
    tags.matrix = lookup(
        matrixNames, codes: matrixCodes,
        CMFormatDescriptionGetExtension(description, extensionKey: kCMFormatDescriptionExtension_YCbCrMatrix))
    if let full = CMFormatDescriptionGetExtension(description, extensionKey: kCMFormatDescriptionExtension_FullRangeVideo) as? Bool {
        tags.fullRange = full
    }
    return tags
}

struct PixelAspectRatio: Equatable {
    var horizontal = 1
    var vertical = 1

    var isSquare: Bool { horizontal == vertical }
    var json: [Int] { [horizontal, vertical] }
}

func pixelAspectRatio(from description: CMFormatDescription) -> PixelAspectRatio {
    guard
        let dict = CMFormatDescriptionGetExtension(
            description, extensionKey: kCMFormatDescriptionExtension_PixelAspectRatio) as? [String: Any],
        let horizontal = (dict[kCMFormatDescriptionKey_PixelAspectRatioHorizontalSpacing as String] as? NSNumber)?.intValue,
        let vertical = (dict[kCMFormatDescriptionKey_PixelAspectRatioVerticalSpacing as String] as? NSNumber)?.intValue,
        horizontal > 0, vertical > 0
    else { return PixelAspectRatio() }
    return PixelAspectRatio(horizontal: horizontal, vertical: vertical)
}

func fourCC(_ code: FourCharCode) -> String {
    let bytes = [
        UInt8((code >> 24) & 0xFF), UInt8((code >> 16) & 0xFF), UInt8((code >> 8) & 0xFF), UInt8(code & 0xFF),
    ]
    return String(bytes: bytes, encoding: .ascii)?.trimmingCharacters(in: .whitespaces) ?? "????"
}

/// Luma bit depth from an HEVC decoder configuration record, 8 when unknown.
func hevcBitDepth(_ description: CMFormatDescription) -> Int {
    guard
        let atoms = CMFormatDescriptionGetExtension(
            description, extensionKey: kCMFormatDescriptionExtension_SampleDescriptionExtensionAtoms) as? [String: Any],
        let record = atoms["hvcC"] as? Data, record.count > 18
    else { return 8 }
    return Int(record[17] & 0x07) + 8
}

func rotationDegrees(_ transform: CGAffineTransform) -> (degrees: Int, mirrored: Bool) {
    let determinant = transform.a * transform.d - transform.b * transform.c
    let angle = atan2(transform.b, transform.a) * 180 / .pi
    var degrees = Int((angle + 360).rounded()) % 360
    if determinant < 0 {
        // A reflection: describe it as a rotation plus a horizontal mirror.
        degrees = Int((atan2(-transform.b, -transform.a) * 180 / .pi + 540).rounded()) % 360
        return (degrees, true)
    }
    return (degrees, false)
}

// MARK: - Asset inspection

struct VideoTrackInfo {
    let track: AVAssetTrack
    let description: CMFormatDescription
    let codec: String
    let width: Int
    let height: Int
    let sar: PixelAspectRatio
    let color: ColorTags
    let bitDepth: Int
    let rotation: Int
    let mirrored: Bool
    let transform: CGAffineTransform
    let nominalFrameRate: Double
    let timescale: Int32
    let duration: Double
    let decodable: Bool

    var tenBit: Bool { bitDepth > 8 || !color.hdr.isEmpty }

    var json: [String: Any] {
        [
            "codec": codec, "width": width, "height": height, "sar": sar.json, "bit_depth": bitDepth,
            "color": color.json, "full_range": color.fullRange, "hdr": color.hdr,
            "rotation": rotation, "mirrored": mirrored, "nominal_fps": nominalFrameRate,
            "transform": [transform.a, transform.b, transform.c, transform.d],
            "timescale": Int(timescale), "duration": duration, "decodable": decodable,
            "frames": nominalFrameRate > 0 ? Int((duration * nominalFrameRate).rounded()) : 0,
        ]
    }
}

struct AudioTrackInfo {
    let track: AVAssetTrack
    let codec: String
    let sampleRate: Double
    let channels: Int
    let language: String
    let decodable: Bool

    var json: [String: Any] {
        var item: [String: Any] = [
            "codec": codec, "sample_rate": sampleRate, "channels": channels, "decodable": decodable,
        ]
        if !language.isEmpty { item["language"] = language }
        return item
    }
}

struct AssetInfo {
    let asset: AVURLAsset
    let readable: Bool
    let duration: Double
    let video: VideoTrackInfo?
    let audioTracks: [AudioTrackInfo]
    let subtitleTracks: Int

    var audio: AudioTrackInfo? { audioTracks.first }
}

func inspect(_ path: String) throws -> AssetInfo {
    let url = URL(fileURLWithPath: path)
    guard FileManager.default.isReadableFile(atPath: path) else { throw HelperError("cannot read \(path)") }
    let asset = AVURLAsset(url: url, options: [AVURLAssetPreferPreciseDurationAndTimingKey: true])
    let (readable, duration, tracks) = try awaitResult { try await asset.load(.isReadable, .duration, .tracks) }
    guard readable else {
        return AssetInfo(asset: asset, readable: false, duration: 0, video: nil, audioTracks: [], subtitleTracks: 0)
    }
    var video: VideoTrackInfo?
    if let track = tracks.first(where: { $0.mediaType == .video }) {
        let (descriptions, size, transform, frameRate, timescale, range, decodable) = try awaitResult {
            try await track.load(
                .formatDescriptions, .naturalSize, .preferredTransform, .nominalFrameRate, .naturalTimeScale,
                .timeRange, .isDecodable)
        }
        if let description = descriptions.first {
            let dimensions = CMVideoFormatDescriptionGetDimensions(description)
            let codec = fourCC(CMFormatDescriptionGetMediaSubType(description))
            let color = colorTags(from: description)
            var depth = 8
            if ["hvc1", "hev1"].contains(codec) {
                depth = hevcBitDepth(description)
            } else if codec.hasPrefix("ap") || codec == "icod" {
                depth = 10
            }
            let (degrees, mirrored) = rotationDegrees(transform)
            video = VideoTrackInfo(
                track: track, description: description, codec: codec,
                width: Int(dimensions.width > 0 ? dimensions.width : Int32(size.width)),
                height: Int(dimensions.height > 0 ? dimensions.height : Int32(size.height)),
                sar: pixelAspectRatio(from: description),
                color: color, bitDepth: depth, rotation: degrees, mirrored: mirrored, transform: transform,
                nominalFrameRate: Double(frameRate), timescale: timescale,
                duration: CMTIME_IS_NUMERIC(range.duration) ? CMTimeGetSeconds(range.duration) : 0,
                decodable: decodable)
        }
    }
    var audioTracks: [AudioTrackInfo] = []
    for track in tracks where track.mediaType == .audio {
        let (descriptions, decodable, language) = try awaitResult {
            try await track.load(.formatDescriptions, .isDecodable, .languageCode)
        }
        if let description = descriptions.first {
            let basic = CMAudioFormatDescriptionGetStreamBasicDescription(description)?.pointee
            let codec = fourCC(CMFormatDescriptionGetMediaSubType(description))
            audioTracks.append(AudioTrackInfo(
                track: track, codec: codec == "aac" ? "aac" : codec,
                sampleRate: basic?.mSampleRate ?? 0, channels: Int(basic?.mChannelsPerFrame ?? 0),
                language: language ?? "", decodable: decodable))
        }
    }
    let subtitles = tracks.filter { $0.mediaType == .subtitle || $0.mediaType == .closedCaption }.count
    return AssetInfo(
        asset: asset, readable: true, duration: CMTIME_IS_NUMERIC(duration) ? CMTimeGetSeconds(duration) : 0,
        video: video, audioTracks: audioTracks, subtitleTracks: subtitles)
}

func probe(_ arguments: Arguments) throws {
    guard let path = arguments.positional.first else { throw HelperError("probe needs a file") }
    let info = try inspect(path)
    var result: [String: Any] = ["readable": info.readable, "duration": info.duration, "subtitle_tracks": info.subtitleTracks]
    result["video"] = orNull(info.video?.json)
    result["audio"] = orNull(info.audio?.json)
    result["audio_tracks"] = info.audioTracks.map(\.json)
    try printJSON(result)
}

// MARK: - Pixel formats

struct PixelLayout {
    let name: String
    let fourCC: OSType
    let bytesPerSample: Int

    static func forStream(_ name: String, fullRange: Bool) throws -> PixelLayout {
        switch name {
        case "nv12":
            return PixelLayout(
                name: name,
                fourCC: fullRange ? kCVPixelFormatType_420YpCbCr8BiPlanarFullRange : kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange,
                bytesPerSample: 1)
        case "p010le":
            return PixelLayout(
                name: name,
                fourCC: fullRange ? kCVPixelFormatType_420YpCbCr10BiPlanarFullRange : kCVPixelFormatType_420YpCbCr10BiPlanarVideoRange,
                bytesPerSample: 2)
        case "p210le":
            return PixelLayout(
                name: name,
                fourCC: fullRange ? kCVPixelFormatType_422YpCbCr10BiPlanarFullRange : kCVPixelFormatType_422YpCbCr10BiPlanarVideoRange,
                bytesPerSample: 2)
        default:
            throw HelperError("unsupported frame format \(name); use nv12, p010le or p210le")
        }
    }

    /// Tight row lengths and row counts of the luma and chroma planes.
    func planes(width: Int, height: Int) -> [(rowBytes: Int, rows: Int)] {
        [
            (width * bytesPerSample, height),
            (((width + 1) / 2) * 2 * bytesPerSample, name == "p210le" ? height : (height + 1) / 2),
        ]
    }

    func payloadSize(width: Int, height: Int) -> Int {
        planes(width: width, height: height).reduce(0) { $0 + $1.rowBytes * $1.rows }
    }
}

struct FrameHeader {
    var pts: Int64
    var duration: Int32
    var length: UInt32

    static let size = 16

    var data: Data {
        var buffer = Data(count: FrameHeader.size)
        buffer.withUnsafeMutableBytes { raw in
            raw.storeBytes(of: pts.littleEndian, toByteOffset: 0, as: Int64.self)
            raw.storeBytes(of: duration.littleEndian, toByteOffset: 8, as: Int32.self)
            raw.storeBytes(of: length.littleEndian, toByteOffset: 12, as: UInt32.self)
        }
        return buffer
    }

    static func read(_ descriptor: Int32) throws -> FrameHeader? {
        var bytes = [UInt8](repeating: 0, count: size)
        let count = try bytes.withUnsafeMutableBytes { try readExactly(descriptor, into: $0.baseAddress!, count: size) }
        if count == 0 { return nil }
        guard count == size else { throw HelperError("truncated frame header") }
        return bytes.withUnsafeBytes { raw in
            FrameHeader(
                pts: Int64(littleEndian: raw.load(fromByteOffset: 0, as: Int64.self)),
                duration: Int32(littleEndian: raw.load(fromByteOffset: 8, as: Int32.self)),
                length: UInt32(littleEndian: raw.load(fromByteOffset: 12, as: UInt32.self)))
        }
    }
}

// MARK: - WAV files

struct WavWriter {
    let handle: FileHandle
    let sampleRate: Int
    let channels: Int
    let bitsPerSample: Int
    /// WAVE speaker mask; nonzero writes WAVE_FORMAT_EXTENSIBLE, so readers take the
    /// channels as the layout they are rather than guessing from the count.
    let channelMask: UInt32
    var dataBytes = 0

    init(path: String, sampleRate: Int, channels: Int, bitsPerSample: Int, channelMask: UInt32 = 0) throws {
        FileManager.default.createFile(atPath: path, contents: nil)
        guard let handle = FileHandle(forWritingAtPath: path) else { throw HelperError("cannot create \(path)") }
        self.handle = handle
        self.sampleRate = sampleRate
        self.channels = channels
        self.bitsPerSample = bitsPerSample
        self.channelMask = channelMask
        try handle.write(contentsOf: header(dataBytes: 0))
    }

    func header(dataBytes: Int) -> Data {
        var data = Data()
        func append32(_ value: UInt32) { withUnsafeBytes(of: value.littleEndian) { data.append(contentsOf: $0) } }
        func append16(_ value: UInt16) { withUnsafeBytes(of: value.littleEndian) { data.append(contentsOf: $0) } }
        let blockAlign = channels * bitsPerSample / 8
        let extensible = channelMask != 0
        data.append(contentsOf: Array("RIFF".utf8))
        append32(UInt32((extensible ? 60 : 36) + dataBytes))
        data.append(contentsOf: Array("WAVEfmt ".utf8))
        append32(extensible ? 40 : 16)
        append16(extensible ? 0xFFFE : 1)
        append16(UInt16(channels))
        append32(UInt32(sampleRate))
        append32(UInt32(sampleRate * blockAlign))
        append16(UInt16(blockAlign))
        append16(UInt16(bitsPerSample))
        if extensible {
            append16(22)
            append16(UInt16(bitsPerSample))
            append32(channelMask)
            // KSDATAFORMAT_SUBTYPE_PCM
            data.append(contentsOf: [0x01, 0x00, 0x00, 0x00, 0x00, 0x00, 0x10, 0x00,
                                     0x80, 0x00, 0x00, 0xAA, 0x00, 0x38, 0x9B, 0x71])
        }
        data.append(contentsOf: Array("data".utf8))
        append32(UInt32(dataBytes))
        return data
    }

    mutating func write(_ data: Data) throws {
        try handle.write(contentsOf: data)
        dataBytes += data.count
    }

    func finish() throws {
        try handle.seek(toOffset: 0)
        try handle.write(contentsOf: header(dataBytes: dataBytes))
        try handle.close()
    }
}

let pcmOutputSettings: [String: Any] = [
    AVFormatIDKey: kAudioFormatLinearPCM,
    AVLinearPCMBitDepthKey: 16,
    AVLinearPCMIsFloatKey: false,
    AVLinearPCMIsBigEndianKey: false,
    AVLinearPCMIsNonInterleaved: false,
]

/// Surround as LocalSR's WAV files carry it, in FFmpeg's (= WAVE's) channel order:
/// 5.1 is L R C LFE Ls Rs (WAVE back pair, mask 0x3F) and 7.1 is
/// L R C LFE Rls Rrs Ls Rs (mask 0x63F). The AAC tag holds the same channels, so the
/// encoder only reorders them.
struct SurroundLayout {
    let channels: Int
    let wavTag: AudioChannelLayoutTag
    let aacTag: AudioChannelLayoutTag
    let mask: UInt32

    static let fiveOne = SurroundLayout(
        channels: 6, wavTag: kAudioChannelLayoutTag_MPEG_5_1_A, aacTag: kAudioChannelLayoutTag_AAC_5_1, mask: 0x3F)
    /// 7.1 is decoded as it is, but encoded as 5.1: Apple's AAC encoder refuses
    /// MPEG_7_1_C, and with AAC_7_1_B it dropped the rear pair (lane 499 measurement).
    static let sevenOne = SurroundLayout(
        channels: 8, wavTag: kAudioChannelLayoutTag_WAVE_7_1, aacTag: kAudioChannelLayoutTag_AAC_7_1_B, mask: 0x63F)

    /// The layout a source with `channels` keeps: 3 to 6 as 5.1, 7 or 8 as 7.1; nil for
    /// mono, stereo and more than 8 channels (mixed down to stereo as before).
    static func keeping(_ channels: Int) -> SurroundLayout? {
        if channels > 2 && channels <= 6 { return .fiveOne }
        if channels > 6 && channels <= 8 { return .sevenOne }
        return nil
    }

    /// The surround layout the AAC encoder writes for exactly these channels (5.1 only).
    static func of(_ channels: Int) -> SurroundLayout? {
        channels == 6 ? .fiveOne : nil
    }

    func layoutData(_ tag: AudioChannelLayoutTag) -> Data {
        var layout = AudioChannelLayout()
        layout.mChannelLayoutTag = tag
        return Data(bytes: &layout, count: MemoryLayout<AudioChannelLayout>.size)
    }
}

/// Decode one audio track to 16-bit PCM in a WAV file; nil when it yields no samples.
/// Surround keeps its channels as 5.1 or 7.1 (WAVE_FORMAT_EXTENSIBLE); a track the
/// reader cannot give in that layout is mixed down to stereo as before.
func decodeAudioTrack(_ audio: AudioTrackInfo, in asset: AVURLAsset, to path: String, timeRange: CMTimeRange? = nil) throws -> [String: Any]? {
    if let surround = SurroundLayout.keeping(audio.channels),
        let result = try? decodeAudioTrack(audio, in: asset, to: path, timeRange: timeRange, surround: surround) {
        return result
    }
    return try decodeAudioTrack(audio, in: asset, to: path, timeRange: timeRange, surround: nil)
}

func decodeAudioTrack(
    _ audio: AudioTrackInfo, in asset: AVURLAsset, to path: String, timeRange: CMTimeRange?, surround: SurroundLayout?
) throws -> [String: Any]? {
    guard audio.decodable else { return nil }
    let reader = try AVAssetReader(asset: asset)
    if let timeRange { reader.timeRange = timeRange }
    var settings = pcmOutputSettings
    if let surround {
        settings[AVNumberOfChannelsKey] = surround.channels
        settings[AVChannelLayoutKey] = surround.layoutData(surround.wavTag)
    } else if audio.channels > 2 {
        settings[AVNumberOfChannelsKey] = 2
    }
    let output = AVAssetReaderTrackOutput(track: audio.track, outputSettings: settings)
    output.alwaysCopiesSampleData = false
    guard reader.canAdd(output) else { throw HelperError("cannot read the audio track") }
    reader.add(output)
    guard reader.startReading() else {
        throw HelperError("audio decode failed: \(reader.error?.localizedDescription ?? "unknown error")")
    }
    var writer: WavWriter?
    var sampleRate = 0
    var channels = 0
    var start = 0.0
    while let sample = output.copyNextSampleBuffer() {
        if writer == nil {
            let first = CMSampleBufferGetPresentationTimeStamp(sample)
            start = CMTIME_IS_NUMERIC(first) ? CMTimeGetSeconds(first) : 0
            guard let description = CMSampleBufferGetFormatDescription(sample),
                let basic = CMAudioFormatDescriptionGetStreamBasicDescription(description)?.pointee
            else { throw HelperError("audio decode produced no format description") }
            sampleRate = Int(basic.mSampleRate)
            channels = Int(basic.mChannelsPerFrame)
            if let surround, channels != surround.channels {
                throw HelperError("the reader gave \(channels) channels, not \(surround.channels)")
            }
            writer = try WavWriter(
                path: path, sampleRate: sampleRate, channels: channels, bitsPerSample: 16,
                channelMask: surround?.mask ?? 0)
        }
        guard let block = CMSampleBufferGetDataBuffer(sample) else { continue }
        let length = CMBlockBufferGetDataLength(block)
        var bytes = Data(count: length)
        try bytes.withUnsafeMutableBytes { raw in
            let status = CMBlockBufferCopyDataBytes(block, atOffset: 0, dataLength: length, destination: raw.baseAddress!)
            if status != kCMBlockBufferNoErr { throw HelperError("audio sample copy failed (\(status))") }
        }
        try writer!.write(bytes)
    }
    if reader.status == .failed {
        throw HelperError("audio decode failed: \(reader.error?.localizedDescription ?? "unknown error")")
    }
    guard let finished = writer else { return nil }
    try finished.finish()
    var result: [String: Any] = [
        "path": path, "sample_rate": sampleRate, "channels": channels, "bits": 16, "bytes": finished.dataBytes,
        "start": start,
    ]
    if !audio.language.isEmpty { result["language"] = audio.language }
    return result
}

func decodeAudioTracks(_ info: AssetInfo, basePath: String, timeRange: CMTimeRange? = nil) throws -> [[String: Any]] {
    var decoded: [[String: Any]] = []
    for track in info.audioTracks where track.decodable {
        let trackPath = decoded.isEmpty ? basePath : "\(basePath).\(decoded.count).wav"
        if let item = try decodeAudioTrack(track, in: info.asset, to: trackPath, timeRange: timeRange) {
            decoded.append(item)
        }
    }
    return decoded
}

// MARK: - decode

func decode(_ arguments: Arguments) throws {
    guard let path = arguments.positional.first else { throw HelperError("decode needs a file") }
    let info = try inspect(path)
    guard info.readable else { throw HelperError("macOS cannot read \(path)") }
    let maxFrames = try arguments.int("max-frames", default: 0)
    var timeRange: CMTimeRange?
    if let rawStart = arguments.options["start-seconds"],
        let rawDuration = arguments.options["duration-seconds"],
        let start = Double(rawStart), let duration = Double(rawDuration),
        start.isFinite, duration.isFinite, start >= 0, duration > 0
    {
        timeRange = CMTimeRange(
            start: CMTime(seconds: start, preferredTimescale: 1_000_000),
            duration: CMTime(seconds: duration, preferredTimescale: 1_000_000))
    }
    var audioTracks: [[String: Any]] = []
    if let wav = arguments.options["audio"], !arguments.flags.contains("no-audio") {
        audioTracks = try decodeAudioTracks(info, basePath: wav, timeRange: timeRange)
    }
    guard !arguments.flags.contains("no-video") else {
        try printJSON([
            "stream": streamTag, "video": false,
            "audio": orNull(audioTracks.first), "audio_tracks": audioTracks,
        ])
        return
    }
    guard let video = info.video else { throw HelperError("no video track in \(path)") }
    guard video.decodable else { throw HelperError("macOS has no decoder for the \(video.codec) video in \(path)") }
    let formatName = arguments.options["format"] ?? (video.tenBit ? "p010le" : "nv12")
    let layout = try PixelLayout.forStream(formatName, fullRange: video.color.fullRange)

    let reader = try AVAssetReader(asset: info.asset)
    if let timeRange { reader.timeRange = timeRange }
    let output = AVAssetReaderTrackOutput(
        track: video.track, outputSettings: [kCVPixelBufferPixelFormatTypeKey as String: layout.fourCC])
    output.alwaysCopiesSampleData = false
    guard reader.canAdd(output) else { throw HelperError("cannot read the video track") }
    reader.add(output)
    guard reader.startReading() else {
        throw HelperError("video decode failed: \(reader.error?.localizedDescription ?? "unknown error")")
    }

    let header: [String: Any] = [
        "stream": streamTag, "video": true, "width": video.width, "height": video.height,
        "sar": video.sar.json, "format": layout.name, "timescale": Int(video.timescale),
        "full_range": video.color.fullRange, "color": video.color.json, "hdr": video.color.hdr,
        "rotation": video.rotation, "mirrored": video.mirrored,
        "transform": [video.transform.a, video.transform.b, video.transform.c, video.transform.d],
        "nominal_fps": video.nominalFrameRate, "frames": video.json["frames"] ?? 0, "codec": video.codec,
        "audio": orNull(audioTracks.first), "audio_tracks": audioTracks,
    ]
    try printJSON(header)

    var payload = Data(count: layout.payloadSize(width: video.width, height: video.height))
    var frames = 0
    while let sample = output.copyNextSampleBuffer() {
        guard let pixels = CMSampleBufferGetImageBuffer(sample) else { continue }
        let pts = CMTimeConvertScale(
            CMSampleBufferGetPresentationTimeStamp(sample), timescale: video.timescale, method: .roundHalfAwayFromZero)
        let durationTime = CMSampleBufferGetDuration(sample)
        let duration =
            CMTIME_IS_NUMERIC(durationTime)
            ? CMTimeConvertScale(durationTime, timescale: video.timescale, method: .roundHalfAwayFromZero).value : 0
        let width = CVPixelBufferGetWidth(pixels)
        let height = CVPixelBufferGetHeight(pixels)
        guard width == video.width, height == video.height else {
            throw HelperError("frame size changed to \(width)x\(height); resolution changes are not supported")
        }
        CVPixelBufferLockBaseAddress(pixels, .readOnly)
        defer { CVPixelBufferUnlockBaseAddress(pixels, .readOnly) }
        var offset = 0
        for (index, plane) in layout.planes(width: width, height: height).enumerated() {
            guard let base = CVPixelBufferGetBaseAddressOfPlane(pixels, index) else {
                throw HelperError("decoded frame has no plane \(index)")
            }
            let stride = CVPixelBufferGetBytesPerRowOfPlane(pixels, index)
            payload.withUnsafeMutableBytes { raw in
                let destination = raw.baseAddress!.advanced(by: offset)
                if stride == plane.rowBytes {
                    memcpy(destination, base, plane.rowBytes * plane.rows)
                } else {
                    for row in 0..<plane.rows {
                        memcpy(destination.advanced(by: row * plane.rowBytes), base.advanced(by: row * stride), plane.rowBytes)
                    }
                }
            }
            offset += plane.rowBytes * plane.rows
        }
        try writeAll(STDOUT_FILENO, FrameHeader(pts: pts.value, duration: Int32(clamping: duration), length: UInt32(payload.count)).data)
        try writeAll(STDOUT_FILENO, payload)
        frames += 1
        if maxFrames > 0 && frames >= maxFrames {
            reader.cancelReading()
            break
        }
    }
    if reader.status == .failed {
        throw HelperError("video decode failed: \(reader.error?.localizedDescription ?? "unknown error")")
    }
}

// MARK: - encode

struct EncodeHeader {
    let width: Int
    let height: Int
    let sar: PixelAspectRatio
    let layout: PixelLayout
    let timescale: Int32
    let color: ColorTags
    let fps: Double

    init(json: [String: Any]) throws {
        guard json["stream"] as? String == streamTag else { throw HelperError("unexpected stream header") }
        guard let width = json["width"] as? Int, let height = json["height"] as? Int, width > 0, height > 0 else {
            throw HelperError("stream header needs width and height")
        }
        self.width = width
        self.height = height
        if let pair = json["sar"] as? [NSNumber], pair.count == 2,
            pair[0].intValue > 0, pair[1].intValue > 0
        {
            self.sar = PixelAspectRatio(horizontal: pair[0].intValue, vertical: pair[1].intValue)
        } else {
            self.sar = PixelAspectRatio()
        }
        var tags = ColorTags()
        if let color = json["color"] as? [String: Any] {
            tags.primaries = color["primaries"] as? String ?? ""
            tags.transfer = color["transfer"] as? String ?? ""
            tags.matrix = color["matrix"] as? String ?? ""
        }
        tags.fullRange = json["full_range"] as? Bool ?? false
        self.color = tags
        self.layout = try PixelLayout.forStream(json["format"] as? String ?? "nv12", fullRange: tags.fullRange)
        self.timescale = Int32(json["timescale"] as? Int ?? 90000)
        self.fps = json["fps"] as? Double ?? 0
    }
}

func colorProperties(_ tags: ColorTags, hdr: String) -> [String: Any]? {
    if hdr == "HLG" || hdr == "PQ" {
        return [
            AVVideoColorPrimariesKey: AVVideoColorPrimaries_ITU_R_2020,
            AVVideoTransferFunctionKey: hdr == "HLG" ? AVVideoTransferFunction_ITU_R_2100_HLG : AVVideoTransferFunction_SMPTE_ST_2084_PQ,
            AVVideoYCbCrMatrixKey: AVVideoYCbCrMatrix_ITU_R_2020,
        ]
    }
    var properties: [String: Any] = [:]
    if let primaries = encodePrimaries[tags.primaries] {
        properties[AVVideoColorPrimariesKey] = primaries
    }
    if let transfer = encodeTransfers[tags.transfer] {
        properties[AVVideoTransferFunctionKey] = transfer
    }
    if let matrix = encodeMatrices[tags.matrix] {
        properties[AVVideoYCbCrMatrixKey] = matrix
    }
    return properties.isEmpty ? nil : properties
}

func attachColor(_ buffer: CVPixelBuffer, _ properties: [String: Any]?) {
    guard let properties else { return }
    if let primaries = properties[AVVideoColorPrimariesKey] {
        CVBufferSetAttachment(buffer, kCVImageBufferColorPrimariesKey, primaries as CFTypeRef, .shouldPropagate)
    }
    if let transfer = properties[AVVideoTransferFunctionKey] {
        CVBufferSetAttachment(buffer, kCVImageBufferTransferFunctionKey, transfer as CFTypeRef, .shouldPropagate)
    }
    if let matrix = properties[AVVideoYCbCrMatrixKey] {
        CVBufferSetAttachment(buffer, kCVImageBufferYCbCrMatrixKey, matrix as CFTypeRef, .shouldPropagate)
    }
}

/// Frames from stdin into the video input; runs inside the writer's ready callback.
final class VideoFeed {
    let header: EncodeHeader
    let input: AVAssetWriterInput
    let adaptor: AVAssetWriterInputPixelBufferAdaptor
    let colors: [String: Any]?
    let codec: String
    let planes: [(rowBytes: Int, rows: Int)]
    let expected: Int
    var payload: Data
    var pending: FrameHeader?
    var frames = 0
    var lastEnd = CMTime.zero
    var error: HelperError?
    var finished = false

    init(header: EncodeHeader, input: AVAssetWriterInput, adaptor: AVAssetWriterInputPixelBufferAdaptor,
         colors: [String: Any]?, codec: String, first: FrameHeader) {
        self.header = header
        self.input = input
        self.adaptor = adaptor
        self.colors = colors
        self.codec = codec
        planes = header.layout.planes(width: header.width, height: header.height)
        expected = header.layout.payloadSize(width: header.width, height: header.height)
        payload = Data(count: expected)
        pending = first
    }

    /// Append frames while the input wants them. Returns true once the feed is over.
    func pump(writer: AVAssetWriter) -> Bool {
        if finished { return false }
        while input.isReadyForMoreMediaData {
            do {
                guard let frame = try pending ?? FrameHeader.read(STDIN_FILENO) else { return finish() }
                pending = nil
                try append(frame, writer: writer)
            } catch {
                self.error = error as? HelperError ?? HelperError("\(error)")
                return finish()
            }
        }
        return false
    }

    private func finish() -> Bool {
        finished = true
        input.markAsFinished()
        return true
    }

    private func append(_ frame: FrameHeader, writer: AVAssetWriter) throws {
        guard Int(frame.length) == expected else {
            throw HelperError("frame \(frames) has \(frame.length) bytes, expected \(expected)")
        }
        let got = try payload.withUnsafeMutableBytes { try readExactly(STDIN_FILENO, into: $0.baseAddress!, count: expected) }
        guard got == expected else { throw HelperError("truncated frame \(frames)") }
        guard let pool = adaptor.pixelBufferPool else { throw HelperError("no pixel buffer pool") }
        var buffer: CVPixelBuffer?
        guard CVPixelBufferPoolCreatePixelBuffer(nil, pool, &buffer) == kCVReturnSuccess, let pixels = buffer else {
            throw HelperError("cannot allocate a pixel buffer")
        }
        CVPixelBufferLockBaseAddress(pixels, [])
        var offset = 0
        for (index, plane) in planes.enumerated() {
            guard let base = CVPixelBufferGetBaseAddressOfPlane(pixels, index) else {
                CVPixelBufferUnlockBaseAddress(pixels, [])
                throw HelperError("pixel buffer has no plane \(index)")
            }
            let stride = CVPixelBufferGetBytesPerRowOfPlane(pixels, index)
            payload.withUnsafeBytes { raw in
                let source = raw.baseAddress!.advanced(by: offset)
                if stride == plane.rowBytes {
                    memcpy(base, source, plane.rowBytes * plane.rows)
                } else {
                    for row in 0..<plane.rows {
                        memcpy(base.advanced(by: row * stride), source.advanced(by: row * plane.rowBytes), plane.rowBytes)
                    }
                }
            }
            offset += plane.rowBytes * plane.rows
        }
        CVPixelBufferUnlockBaseAddress(pixels, [])
        attachColor(pixels, colors)
        if !header.sar.isSquare {
            CVBufferSetAttachment(
                pixels,
                kCVImageBufferPixelAspectRatioKey,
                [
                    kCVImageBufferPixelAspectRatioHorizontalSpacingKey: header.sar.horizontal,
                    kCVImageBufferPixelAspectRatioVerticalSpacingKey: header.sar.vertical,
                ] as CFDictionary,
                .shouldPropagate)
        }
        let pts = CMTime(value: frame.pts, timescale: header.timescale)
        guard adaptor.append(pixels, withPresentationTime: pts) else {
            throw HelperError("\(codec.uppercased()) encode failed at frame \(frames), pts \(frame.pts)/\(header.timescale), \(header.width)x\(header.height) @ \(header.fps) fps: \(errorDetails(writer.error))")
        }
        let duration = frame.duration > 0 ? CMTime(value: Int64(frame.duration), timescale: header.timescale)
            : (header.fps > 0 ? CMTime(seconds: 1 / header.fps, preferredTimescale: header.timescale) : .zero)
        lastEnd = CMTimeAdd(pts, duration)
        frames += 1
    }
}

/// The highest AAC bit rate the system encoder accepts for this sample rate and
/// channel count, not above the wanted one. A rate it does not accept makes the
/// whole export fail with "Cannot Encode Media" (an 11 kHz mono track takes far
/// less than the default). Falls back to the wanted rate when the encoder cannot
/// be asked.
func supportedAACBitRate(_ wanted: Int, sampleRate: Double, channels: Int) -> Int {
    var pcm = AudioStreamBasicDescription(
        mSampleRate: sampleRate, mFormatID: kAudioFormatLinearPCM,
        mFormatFlags: kAudioFormatFlagIsSignedInteger | kAudioFormatFlagIsPacked,
        mBytesPerPacket: UInt32(2 * channels), mFramesPerPacket: 1, mBytesPerFrame: UInt32(2 * channels),
        mChannelsPerFrame: UInt32(channels), mBitsPerChannel: 16, mReserved: 0)
    var aac = AudioStreamBasicDescription()
    aac.mSampleRate = sampleRate
    aac.mFormatID = kAudioFormatMPEG4AAC
    aac.mChannelsPerFrame = UInt32(channels)
    var converter: AudioConverterRef?
    guard AudioConverterNew(&pcm, &aac, &converter) == noErr, let converter else { return wanted }
    defer { AudioConverterDispose(converter) }
    var size: UInt32 = 0
    guard
        AudioConverterGetPropertyInfo(converter, kAudioConverterApplicableEncodeBitRates, &size, nil) == noErr,
        size > 0
    else { return wanted }
    var ranges = [AudioValueRange](repeating: AudioValueRange(), count: Int(size) / MemoryLayout<AudioValueRange>.size)
    guard AudioConverterGetProperty(converter, kAudioConverterApplicableEncodeBitRates, &size, &ranges) == noErr
    else { return wanted }
    let accepted = ranges.map { Int($0.mMaximum) }.filter { $0 > 0 && $0 <= wanted }
    if let best = accepted.max() { return best }
    return ranges.map { Int($0.mMinimum) }.filter { $0 > 0 }.min() ?? wanted
}

/// Apple's hardware/CoreAudio AAC encoder accepts sample rates up to 48 kHz; higher
/// rates (such as 88.2 or 96 kHz PCM from recorders) are resampled to 48 kHz.
let maxAACSampleRate = 48_000.0

/// Build AAC output settings for `sampleRate` and `channels` using an encoder-accepted bit rate.
func aacOutputSettings(sampleRate: Double, channels: Int, aacBitRate: Int) -> [String: Any] {
    var layout = AudioChannelLayout()
    layout.mChannelLayoutTag = channels == 1 ? kAudioChannelLayoutTag_Mono : kAudioChannelLayoutTag_Stereo
    var layoutData = Data(bytes: &layout, count: MemoryLayout<AudioChannelLayout>.size)
    var wanted = aacBitRate
    if let surround = SurroundLayout.of(channels) {
        layoutData = surround.layoutData(surround.aacTag)
        wanted = aacBitRate * channels / 2  // the stereo rate per channel pair
    }
    let bitRate = supportedAACBitRate(wanted, sampleRate: sampleRate, channels: channels)
    return [
        AVFormatIDKey: kAudioFormatMPEG4AAC, AVSampleRateKey: sampleRate,
        AVNumberOfChannelsKey: channels, AVEncoderBitRateKey: bitRate, AVChannelLayoutKey: layoutData,
    ]
}

/// Resolve an AAC sample rate and output settings that `writer` accepts, clamping rates
/// above 48 kHz (and any other rate the encoder rejects) to 48 kHz while keeping accepted
/// rates <= 48 kHz unchanged.
func resolvedAACSettings(
    for writer: AVAssetWriter, sourceRate: Double, channels: Int, aacBitRate: Int
) -> (sampleRate: Double, settings: [String: Any])? {
    var sampleRate = sourceRate > maxAACSampleRate || sourceRate <= 0 ? maxAACSampleRate : sourceRate
    var aac = aacOutputSettings(sampleRate: sampleRate, channels: channels, aacBitRate: aacBitRate)
    if !writer.canApply(outputSettings: aac, forMediaType: .audio) && sampleRate != maxAACSampleRate {
        sampleRate = maxAACSampleRate
        aac = aacOutputSettings(sampleRate: sampleRate, channels: channels, aacBitRate: aacBitRate)
    }
    guard writer.canApply(outputSettings: aac, forMediaType: .audio) else { return nil }
    return (sampleRate, aac)
}

/// PCM from a WAV file into the AAC input; runs inside the writer's ready callback.
final class AudioFeeder {
    let reader: AVAssetReader
    let output: AVAssetReaderTrackOutput
    let input: AVAssetWriterInput
    var fedUntil = CMTime.zero
    var error: HelperError?
    var finished = false
    /// Set for 5.1/7.1: each buffer is labelled with the layout the file's channel order is,
    /// so the encoder reorders the channels without mixing them.
    let surround: SurroundLayout?
    var labelled: CMAudioFormatDescription?

    init(wav: String, writer: AVAssetWriter, aacBitRate: Int) throws {
        let asset = AVURLAsset(url: URL(fileURLWithPath: wav))
        let tracks = try awaitResult { try await asset.loadTracks(withMediaType: .audio) }
        guard let track = tracks.first else { throw HelperError("no audio in \(wav)") }
        let descriptions = try awaitResult { try await track.load(.formatDescriptions) }
        guard let description = descriptions.first,
            let basic = CMAudioFormatDescriptionGetStreamBasicDescription(description)?.pointee
        else { throw HelperError("cannot read the audio format of \(wav)") }
        let fileChannels = Int(basic.mChannelsPerFrame)
        // LocalSR's WAVs are mono, stereo or 5.1 here; any other count goes as stereo.
        let channels = SurroundLayout.of(fileChannels) != nil ? fileChannels : min(2, fileChannels)
        surround = SurroundLayout.of(channels)
        guard let resolved = resolvedAACSettings(
            for: writer, sourceRate: basic.mSampleRate, channels: channels, aacBitRate: aacBitRate)
        else { throw HelperError("AAC settings rejected") }
        reader = try AVAssetReader(asset: asset)
        var settings = pcmOutputSettings
        // Surround is read as the file has it; relabelled() then names its layout.
        if surround == nil { settings[AVNumberOfChannelsKey] = channels }
        if resolved.sampleRate != basic.mSampleRate {
            settings[AVSampleRateKey] = resolved.sampleRate
        }
        output = AVAssetReaderTrackOutput(track: track, outputSettings: settings)
        reader.add(output)
        input = AVAssetWriterInput(mediaType: .audio, outputSettings: resolved.settings)
        input.expectsMediaDataInRealTime = false
        guard writer.canAdd(input) else { throw HelperError("cannot add the audio track") }
        writer.add(input)
        guard reader.startReading() else {
            throw HelperError("cannot read \(wav): \(reader.error?.localizedDescription ?? "unknown error")")
        }
    }

    /// Append samples while the input wants them. Returns true once the feed is over.
    func pump(writer: AVAssetWriter) -> Bool {
        if finished { return false }
        while input.isReadyForMoreMediaData {
            guard let sample = output.copyNextSampleBuffer() else {
                if reader.status == .failed {
                    error = HelperError("audio read failed: \(reader.error?.localizedDescription ?? "")")
                }
                finished = true
                input.markAsFinished()
                return true
            }
            guard let fed = relabelled(sample), input.append(fed) else {
                error = HelperError("AAC encode failed: \(errorDetails(writer.error))")
                finished = true
                input.markAsFinished()
                return true
            }
            fedUntil = CMTimeAdd(CMSampleBufferGetPresentationTimeStamp(sample), CMSampleBufferGetDuration(sample))
        }
        return false
    }
}

extension AudioFeeder {
    /// `sample` with the surround layout attached (unchanged for mono and stereo).
    func relabelled(_ sample: CMSampleBuffer) -> CMSampleBuffer? {
        guard let surround else { return sample }
        if labelled == nil {
            guard let description = CMSampleBufferGetFormatDescription(sample),
                var basic = CMAudioFormatDescriptionGetStreamBasicDescription(description)?.pointee
            else { return nil }
            var layout = AudioChannelLayout()
            layout.mChannelLayoutTag = surround.wavTag
            var created: CMAudioFormatDescription?
            guard CMAudioFormatDescriptionCreate(
                allocator: kCFAllocatorDefault, asbd: &basic, layoutSize: MemoryLayout<AudioChannelLayout>.size,
                layout: &layout, magicCookieSize: 0, magicCookie: nil, extensions: nil,
                formatDescriptionOut: &created) == noErr
            else { return nil }
            labelled = created
        }
        guard let format = labelled, let block = CMSampleBufferGetDataBuffer(sample) else { return nil }
        var copy: CMSampleBuffer?
        guard CMAudioSampleBufferCreateReadyWithPacketDescriptions(
            allocator: kCFAllocatorDefault, dataBuffer: block, formatDescription: format,
            sampleCount: CMSampleBufferGetNumSamples(sample),
            presentationTimeStamp: CMSampleBufferGetPresentationTimeStamp(sample),
            packetDescriptions: nil, sampleBufferOut: &copy) == noErr
        else { return nil }
        return copy
    }
}

/// The one place that builds the video output settings, so `canencode` asks the encoder
/// exactly what an export will ask.
func videoOutputSettings(
    codecName: String, width: Int, height: Int, fps: Double, colors: [String: Any]?,
    quality: Double, bitrate: Int, main10: Bool = false, sar: PixelAspectRatio = PixelAspectRatio()
) -> [String: Any] {
    let codec: AVVideoCodecType = ["h264": .h264, "hevc": .hevc, "prores": .proRes422, "prores_hq": .proRes422HQ][codecName]!
    var compression: [String: Any] = [:]
    // ProRes sets its own data rate: it takes neither a quality nor a bitrate.
    if !codecName.hasPrefix("prores") {
        if bitrate > 0 {
            compression[AVVideoAverageBitRateKey] = bitrate
        } else {
            compression[AVVideoQualityKey] = max(0.0, min(1.0, quality))
        }
    }
    if fps > 0 { compression[AVVideoExpectedSourceFrameRateKey] = fps }
    if main10 { compression[AVVideoProfileLevelKey] = kVTProfileLevel_HEVC_Main10_AutoLevel as String }
    var settings: [String: Any] = [
        AVVideoCodecKey: codec, AVVideoWidthKey: width, AVVideoHeightKey: height,
        AVVideoCompressionPropertiesKey: compression,
    ]
    // AVVideoColorPropertiesKey requires all three keys (primaries, transfer, matrix);
    // when only a subset is known, attachColor still propagates those on each pixel buffer.
    if let colors, colors.count == 3 { settings[AVVideoColorPropertiesKey] = colors }
    if !sar.isSquare {
        settings[AVVideoPixelAspectRatioKey] = [
            AVVideoPixelAspectRatioHorizontalSpacingKey: sar.horizontal,
            AVVideoPixelAspectRatioVerticalSpacingKey: sar.vertical,
        ]
    }
    return settings
}

/// `bytes` bytes written as hexadecimal digits.
func hexData(_ text: String, bytes: Int, option: String) throws -> Data {
    var data = Data()
    var digits = text.makeIterator()
    while let high = digits.next() {
        guard let low = digits.next(), let byte = UInt8(String([high, low]), radix: 16) else {
            throw HelperError("--\(option) expects hexadecimal bytes")
        }
        data.append(byte)
    }
    guard data.count == bytes else { throw HelperError("--\(option) expects \(bytes) bytes") }
    return data
}

func encode(_ arguments: Arguments) throws {
    guard let outputPath = arguments.options["output"] else { throw HelperError("encode needs --output") }
    guard let codecName = arguments.options["codec"], ["h264", "hevc", "prores", "prores_hq"].contains(codecName) else {
        throw HelperError("encode needs --codec h264, hevc, prores or prores_hq")
    }
    // The container is named explicitly because LocalSR writes to a temporary file
    // whose extension says nothing; without it the extension decides, as before.
    let containerName = arguments.options["container"] ?? ""
    guard ["", "mp4", "mov"].contains(containerName) else { throw HelperError("--container must be mp4 or mov") }
    let hdr = arguments.options["hdr"] ?? ""
    guard ["", "HLG", "PQ"].contains(hdr) else { throw HelperError("--hdr must be HLG or PQ") }
    if !hdr.isEmpty && codecName != "hevc" { throw HelperError("HDR export needs HEVC") }
    let quality = try arguments.double("quality", default: 0.7)
    let bitrate = try arguments.int("bitrate", default: 0)
    let aacBitRate = try arguments.int("aac-bitrate", default: 192_000)
    let rotation = try arguments.int("rotation", default: 0)

    let headerLine = try readLine(STDIN_FILENO)
    guard let headerObject = try JSONSerialization.jsonObject(with: Data(headerLine.utf8)) as? [String: Any] else {
        throw HelperError("stream header is not a JSON object")
    }
    let header = try EncodeHeader(json: headerObject)
    if !hdr.isEmpty && header.layout.name != "p010le" { throw HelperError("HDR export needs p010le frames") }

    let url = URL(fileURLWithPath: outputPath)
    try? FileManager.default.removeItem(at: url)
    let fileType: AVFileType = (containerName.isEmpty ? url.pathExtension.lowercased() : containerName) == "mov" ? .mov : .mp4
    if codecName.hasPrefix("prores") && fileType != .mov { throw HelperError("ProRes is written into MOV") }
    let writer = try AVAssetWriter(outputURL: url, fileType: fileType)
    writer.shouldOptimizeForNetworkUse = true

    let colors = colorProperties(header.color, hdr: hdr)
    let main10 = codecName == "hevc" && header.layout.name == "p010le"
    var settings = videoOutputSettings(
        codecName: codecName, width: header.width, height: header.height, fps: header.fps,
        colors: colors, quality: quality, bitrate: bitrate, main10: main10, sar: header.sar)
    if !writer.canApply(outputSettings: settings, forMediaType: .video) && bitrate == 0 && !codecName.hasPrefix("prores") {
        // Constant-quality encoding is not available on every encoder; fall back to
        // a bitrate of about 0.12 bits per pixel per frame, like the FFmpeg route.
        let fps = header.fps > 0 ? header.fps : 30
        settings = videoOutputSettings(
            codecName: codecName, width: header.width, height: header.height, fps: header.fps,
            colors: colors, quality: quality,
            bitrate: max(500_000, Int(Double(header.width * header.height) * fps * 0.12)),
            main10: main10, sar: header.sar)
    }
    if arguments.flags.contains("no-reordering") {
        var compression = settings[AVVideoCompressionPropertiesKey] as? [String: Any] ?? [:]
        compression[AVVideoAllowFrameReorderingKey] = false
        settings[AVVideoCompressionPropertiesKey] = compression
    }
    // HDR10 static metadata: the mastering display colour volume and content light level
    // SEI payloads (big-endian, H.265 D.2.28 and D.2.35), which VideoToolbox inserts.
    if !hdr.isEmpty, let mastering = arguments.options["mastering-display"] {
        var compression = settings[AVVideoCompressionPropertiesKey] as? [String: Any] ?? [:]
        compression[kVTCompressionPropertyKey_MasteringDisplayColorVolume as String] =
            try hexData(mastering, bytes: 24, option: "mastering-display")
        if let light = arguments.options["content-light"] {
            compression[kVTCompressionPropertyKey_ContentLightLevelInfo as String] =
                try hexData(light, bytes: 4, option: "content-light")
        }
        settings[AVVideoCompressionPropertiesKey] = compression
    }
    guard writer.canApply(outputSettings: settings, forMediaType: .video) else {
        throw HelperError("macOS cannot encode \(codecName.uppercased())\(hdr.isEmpty ? "" : " \(hdr)") at \(header.width)x\(header.height)")
    }
    let input = AVAssetWriterInput(mediaType: .video, outputSettings: settings)
    input.expectsMediaDataInRealTime = false
    if rotation != 0 { input.transform = CGAffineTransform(rotationAngle: CGFloat(rotation) * .pi / 180) }
    let adaptor = AVAssetWriterInputPixelBufferAdaptor(
        assetWriterInput: input,
        sourcePixelBufferAttributes: [
            kCVPixelBufferPixelFormatTypeKey as String: header.layout.fourCC,
            kCVPixelBufferWidthKey as String: header.width, kCVPixelBufferHeightKey as String: header.height,
        ])
    guard writer.canAdd(input) else { throw HelperError("cannot add the video track") }
    writer.add(input)

    var audios: [AudioFeeder] = []
    for wav in arguments.values["audio"] ?? [] {
        audios.append(try AudioFeeder(wav: wav, writer: writer, aacBitRate: aacBitRate))
    }
    guard writer.startWriting() else {
        throw HelperError("cannot start \(codecName.uppercased()) at \(header.width)x\(header.height) @ \(header.fps) fps, timescale \(header.timescale): \(errorDetails(writer.error))")
    }
    // The session starts at the first frame's timestamp, so read that one here.
    guard let first = try FrameHeader.read(STDIN_FILENO) else { throw HelperError("no frames were received") }
    writer.startSession(atSourceTime: CMTime(value: first.pts, timescale: header.timescale))

    let video = VideoFeed(header: header, input: input, adaptor: adaptor, colors: colors, codec: codecName, first: first)
    let group = DispatchGroup()
    group.enter()
    input.requestMediaDataWhenReady(on: DispatchQueue(label: "localsr.media.video")) {
        if video.pump(writer: writer) { group.leave() }
    }
    for (index, audio) in audios.enumerated() {
        group.enter()
        audio.input.requestMediaDataWhenReady(on: DispatchQueue(label: "localsr.media.audio.\(index)")) {
            if audio.pump(writer: writer) { group.leave() }
        }
    }
    group.wait()
    if let error = video.error ?? audios.compactMap(\.error).first { throw error }
    var end = video.lastEnd
    for audio in audios where CMTimeCompare(audio.fedUntil, end) > 0 {
        end = audio.fedUntil
    }
    writer.endSession(atSourceTime: end)
    let semaphore = DispatchSemaphore(value: 0)
    writer.finishWriting { semaphore.signal() }
    semaphore.wait()
    guard writer.status == .completed else {
        throw HelperError("finishing \(outputPath) failed: \(errorDetails(writer.error))")
    }
    try printJSON(["frames": video.frames, "output": outputPath, "codec": codecName, "hdr": hdr])
}

// MARK: - mux

/// Compressed video samples from a file, unchanged, into the writer's passthrough input.
final class SampleCopy {
    let output: AVAssetReaderTrackOutput
    let input: AVAssetWriterInput
    /// The reader moves a reordered stream's samples later so that no decode time is
    /// negative; this moves them back, so the first picture shows at the session start.
    let shift: CMTime
    var pending: CMSampleBuffer?
    var frames = 0
    var error: HelperError?
    var finished = false

    init(output: AVAssetReaderTrackOutput, input: AVAssetWriterInput, first: CMSampleBuffer, shift: CMTime) {
        self.output = output
        self.input = input
        self.shift = shift
        pending = first
    }

    /// Append samples while the input wants them. Returns true once the copy is over.
    func pump(writer: AVAssetWriter) -> Bool {
        if finished { return false }
        while input.isReadyForMoreMediaData {
            guard let sample = pending ?? output.copyNextSampleBuffer() else {
                finished = true
                input.markAsFinished()
                return true
            }
            pending = nil
            // Buffers without samples only mark the reader's own edits.
            if CMSampleBufferGetNumSamples(sample) == 0 { continue }
            guard let moved = moved(sample), input.append(moved) else {
                error = HelperError("video copy failed at sample \(frames): \(errorDetails(writer.error))")
                finished = true
                input.markAsFinished()
                return true
            }
            frames += 1
        }
        return false
    }

    private func moved(_ sample: CMSampleBuffer) -> CMSampleBuffer? {
        if CMTimeCompare(shift, .zero) == 0 { return sample }
        var count: CMItemCount = 0
        guard CMSampleBufferGetSampleTimingInfoArray(sample, entryCount: 0, arrayToFill: nil, entriesNeededOut: &count) == noErr
        else { return nil }
        var timing = [CMSampleTimingInfo](repeating: CMSampleTimingInfo(), count: count)
        guard CMSampleBufferGetSampleTimingInfoArray(sample, entryCount: count, arrayToFill: &timing, entriesNeededOut: &count) == noErr
        else { return nil }
        for index in timing.indices {
            timing[index].presentationTimeStamp = CMTimeSubtract(timing[index].presentationTimeStamp, shift)
            if timing[index].decodeTimeStamp.isValid {
                timing[index].decodeTimeStamp = CMTimeSubtract(timing[index].decodeTimeStamp, shift)
            }
        }
        var copy: CMSampleBuffer?
        guard CMSampleBufferCreateCopyWithNewTiming(
            allocator: nil, sampleBuffer: sample, sampleTimingEntryCount: count,
            sampleTimingArray: &timing, sampleBufferOut: &copy) == noErr
        else { return nil }
        return copy
    }
}

/// The soundtracks of an export whose picture was encoded first: the video samples of
/// `--video` are copied unchanged and each PCM WAV is encoded to AAC exactly as `encode`
/// does, so LocalSR can decide the trimmed sound window after the last frame.
func mux(_ arguments: Arguments) throws {
    guard let outputPath = arguments.options["output"] else { throw HelperError("mux needs --output") }
    guard let videoPath = arguments.options["video"] else { throw HelperError("mux needs --video") }
    let containerName = arguments.options["container"] ?? ""
    guard ["", "mp4", "mov"].contains(containerName) else { throw HelperError("--container must be mp4 or mov") }
    let aacBitRate = try arguments.int("aac-bitrate", default: 192_000)
    let url = URL(fileURLWithPath: outputPath)
    let fileType: AVFileType = (containerName.isEmpty ? url.pathExtension.lowercased() : containerName) == "mov" ? .mov : .mp4

    // The picture was written by `encode` into the same container, under a temporary
    // name whose extension says nothing.
    let asset = AVURLAsset(
        url: URL(fileURLWithPath: videoPath),
        options: [AVURLAssetOverrideMIMETypeKey: fileType == .mov ? "video/quicktime" : "video/mp4"])
    let tracks = try awaitResult { try await asset.loadTracks(withMediaType: .video) }
    guard let track = tracks.first else { throw HelperError("no video in \(videoPath)") }
    let descriptions = try awaitResult { try await track.load(.formatDescriptions) }
    let transform = try awaitResult { try await track.load(.preferredTransform) }
    let range = try awaitResult { try await track.load(.timeRange) }
    let reader = try AVAssetReader(asset: asset)
    let output = AVAssetReaderTrackOutput(track: track, outputSettings: nil)
    output.alwaysCopiesSampleData = false
    guard reader.canAdd(output) else { throw HelperError("cannot read the video samples") }
    reader.add(output)

    try? FileManager.default.removeItem(at: url)
    let writer = try AVAssetWriter(outputURL: url, fileType: fileType)
    writer.shouldOptimizeForNetworkUse = true
    let input = AVAssetWriterInput(mediaType: .video, outputSettings: nil, sourceFormatHint: descriptions.first)
    input.expectsMediaDataInRealTime = false
    input.transform = transform
    guard writer.canAdd(input) else { throw HelperError("cannot add the video track") }
    writer.add(input)
    var audios: [AudioFeeder] = []
    for wav in arguments.values["audio"] ?? [] {
        audios.append(try AudioFeeder(wav: wav, writer: writer, aacBitRate: aacBitRate))
    }
    guard reader.startReading() else {
        throw HelperError("cannot read \(videoPath): \(reader.error?.localizedDescription ?? "unknown error")")
    }
    guard writer.startWriting() else {
        throw HelperError("cannot start the soundtrack mux: \(errorDetails(writer.error))")
    }
    var first: CMSampleBuffer?
    repeat { first = output.copyNextSampleBuffer() } while first.map({ CMSampleBufferGetNumSamples($0) == 0 }) ?? false
    guard let first else { throw HelperError("no video samples in \(videoPath)") }
    writer.startSession(atSourceTime: range.start)

    let start = CMSampleBufferGetPresentationTimeStamp(first)
    let shift = start.isValid && CMTimeCompare(start, range.start) > 0 ? CMTimeSubtract(start, range.start) : .zero
    let video = SampleCopy(output: output, input: input, first: first, shift: shift)
    let group = DispatchGroup()
    group.enter()
    input.requestMediaDataWhenReady(on: DispatchQueue(label: "localsr.media.video")) {
        if video.pump(writer: writer) { group.leave() }
    }
    for (index, audio) in audios.enumerated() {
        group.enter()
        audio.input.requestMediaDataWhenReady(on: DispatchQueue(label: "localsr.media.audio.\(index)")) {
            if audio.pump(writer: writer) { group.leave() }
        }
    }
    group.wait()
    if reader.status == .failed {
        throw HelperError("video read failed: \(reader.error?.localizedDescription ?? "unknown error")")
    }
    if let error = video.error ?? audios.compactMap(\.error).first { throw error }
    var end = range.end
    for audio in audios where CMTimeCompare(audio.fedUntil, end) > 0 {
        end = audio.fedUntil
    }
    writer.endSession(atSourceTime: end)
    let semaphore = DispatchSemaphore(value: 0)
    writer.finishWriting { semaphore.signal() }
    semaphore.wait()
    guard writer.status == .completed else {
        throw HelperError("finishing \(outputPath) failed: \(errorDetails(writer.error))")
    }
    try printJSON(["frames": video.frames, "output": outputPath])
}

// MARK: - canencode

/// Test the same AVAssetWriter configuration as an export, including committing a frame.
func canEncode(_ arguments: Arguments) throws {
    let width = try arguments.int("width", default: 1920)
    let height = try arguments.int("height", default: 1080)
    let codecName = arguments.options["codec"] ?? "prores"
    guard ["h264", "hevc", "prores", "prores_hq"].contains(codecName) else {
        throw HelperError("unknown video encoder")
    }
    let fileType: AVFileType = codecName.hasPrefix("prores") ? .mov : .mp4
    let url = FileManager.default.temporaryDirectory.appendingPathComponent("localsr-probe-\(UUID().uuidString).\(fileType == .mov ? "mov" : "mp4")")
    defer { try? FileManager.default.removeItem(at: url) }
    let writer = try AVAssetWriter(outputURL: url, fileType: fileType)
    if let audioRate = arguments.options["audio-rate"].flatMap(Double.init), audioRate > 0 {
        let requested = try arguments.int("audio-channels", default: 2)
        // 1, 2 or 6 (5.1) channels; for 8 the answer is no, other counts are asked as stereo.
        if requested == 8 {
            try printJSON(["aac": false])
            return
        }
        let audioChannels = SurroundLayout.of(requested) != nil ? requested : max(1, min(2, requested))
        let aacBitRate = try arguments.int("aac-bitrate", default: 192_000)
        try printJSON(["aac": resolvedAACSettings(
            for: writer, sourceRate: audioRate, channels: audioChannels, aacBitRate: aacBitRate) != nil])
        return
    }
    let fps = Double(arguments.options["fps"] ?? "") ?? 0
    let names = (arguments.options["color"] ?? "bt709,bt709,bt709").split(separator: ",", omittingEmptySubsequences: false).map(String.init)
    var tags = ColorTags()
    if names.count == 3 { (tags.primaries, tags.transfer, tags.matrix) = (names[0], names[1], names[2]) }
    let hdr = arguments.options["hdr"] ?? ""
    let main10 = codecName == "hevc" && (!hdr.isEmpty || arguments.options["bit-depth"] == "10")
    let colors = colorProperties(tags, hdr: hdr)
    var settings = videoOutputSettings(
        codecName: codecName, width: width, height: height, fps: fps,
        colors: colors, quality: 0.7, bitrate: 0, main10: main10)
    if !writer.canApply(outputSettings: settings, forMediaType: .video) && !codecName.hasPrefix("prores") {
        settings = videoOutputSettings(
            codecName: codecName, width: width, height: height, fps: fps,
            colors: colors, quality: 0.7,
            bitrate: max(500_000, Int(Double(width * height) * (fps > 0 ? fps : 30) * 0.12)),
            main10: main10)
    }
    let resultKey = codecName.hasPrefix("prores") ? "prores" : codecName
    func answer(_ ok: Bool) throws { try printJSON([resultKey: ok]) }
    if codecName == "h264" && (!hdr.isEmpty || arguments.options["bit-depth"] == "10") {
        try answer(false)
        return
    }
    guard width > 0, height > 0, writer.canApply(outputSettings: settings, forMediaType: .video) else {
        try answer(false)
        return
    }
    let input = AVAssetWriterInput(mediaType: .video, outputSettings: settings)
    let pixelFormat = codecName == "prores_hq" ? kCVPixelFormatType_422YpCbCr10BiPlanarVideoRange :
        main10 ? kCVPixelFormatType_420YpCbCr10BiPlanarVideoRange : kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange
    let adaptor = AVAssetWriterInputPixelBufferAdaptor(
        assetWriterInput: input,
        sourcePixelBufferAttributes: [
            kCVPixelBufferPixelFormatTypeKey as String: pixelFormat,
            kCVPixelBufferWidthKey as String: width, kCVPixelBufferHeightKey as String: height,
        ])
    guard writer.canAdd(input) else { try answer(false); return }
    writer.add(input)
    guard writer.startWriting() else { try answer(false); return }
    writer.startSession(atSourceTime: .zero)
    var pixel: CVPixelBuffer?
    guard let pool = adaptor.pixelBufferPool,
          CVPixelBufferPoolCreatePixelBuffer(nil, pool, &pixel) == kCVReturnSuccess,
          let pixel else {
        writer.cancelWriting()
        try answer(false)
        return
    }
    CVPixelBufferLockBaseAddress(pixel, [])
    for plane in 0..<CVPixelBufferGetPlaneCount(pixel) {
        if let address = CVPixelBufferGetBaseAddressOfPlane(pixel, plane) {
            memset(address, plane == 0 ? 64 : 128,
                   CVPixelBufferGetBytesPerRowOfPlane(pixel, plane) * CVPixelBufferGetHeightOfPlane(pixel, plane))
        }
    }
    CVPixelBufferUnlockBaseAddress(pixel, [])
    let deadline = Date().addingTimeInterval(5)
    while !input.isReadyForMoreMediaData && writer.status == .writing && Date() < deadline {
        Thread.sleep(forTimeInterval: 0.01)
    }
    guard input.isReadyForMoreMediaData, adaptor.append(pixel, withPresentationTime: .zero) else {
        writer.cancelWriting()
        try answer(false)
        return
    }
    input.markAsFinished()
    writer.endSession(atSourceTime: CMTime(value: 1, timescale: 30))
    let semaphore = DispatchSemaphore(value: 0)
    writer.finishWriting { semaphore.signal() }
    if semaphore.wait(timeout: .now() + 10) == .timedOut {
        writer.cancelWriting()
        try answer(false)
        return
    }
    try answer(writer.status == .completed)
}

// MARK: - main

do {
    let arguments = Array(CommandLine.arguments.dropFirst())
    guard let command = arguments.first else {
        throw HelperError("usage: localsr-media version|probe|decode|encode ...")
    }
    let parsed = try Arguments(arguments.dropFirst())
    switch command {
    case "version":
        try printJSON(["helper": "localsr-media", "version": helperVersion, "platform": "macOS", "stream": streamTag])
    case "probe":
        try probe(parsed)
    case "decode":
        try decode(parsed)
    case "encode":
        try encode(parsed)
    case "canencode":
        try canEncode(parsed)
    case "mux":
        try mux(parsed)
    default:
        throw HelperError("unknown command \(command)")
    }
} catch {
    fail("localsr-media: \(error)")
}
