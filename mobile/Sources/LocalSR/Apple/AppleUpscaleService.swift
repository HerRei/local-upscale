#if !SKIP
import Foundation
import Dispatch
import CoreGraphics
import LocalSRCore
import ImageIO
import os
#if os(iOS)
import UIKit
#endif

/// iOS (and macOS-host) implementation of `UpscaleService`: Core ML engine, ImageIO codec, PhotoKit.
///
/// One engine is kept loaded (the model/unit of the last `prepare`); `prepare` and `upscale` are serialized,
/// so jobs never share the engine's buffers concurrently.
public final class AppleUpscaleService: UpscaleService, @unchecked Sendable {
    public enum ServiceError: LocalizedError, CustomStringConvertible {
        public var errorDescription: String? { description }
        case cancelled
        case gpuUnavailable
        public var description: String { self == .cancelled ? "Cancelled" : "GPU unavailable" }
    }

    /// Details of the last `upscale` for logs and tests.
    public struct JobStats {
        public var tiles: Int
        public var decodeSeconds: Double
        public var tilesSeconds: Double
        public var encodeSeconds: Double
        public var gainMapNote: String
    }

    // Calibrate from on-device benchmark measurements; preserve the current estimate for now.
    private static let fullScaleMemoryFactor = 2.5

    struct GateDecision {
        let required: UInt64
        let available: UInt64
        let allowed: Bool
        let scale: Int
    }

    private let defaults: UserDefaults
    private let deviceCheck: AppleDeviceCheck
    private let cacheRoot: URL
    private let mutex = AsyncMutex()
    private let state = NSLock()
    private var engine = CoreMLEngine()
    private var verdicts: [ModelKey: DeviceVerdict] = [:]
    private var resolvedVariants: [ModelKey: ModelVariant] = [:]
    private var reports: [ModelKey: AppleDeviceCheck.Report] = [:]
    private var stats: JobStats?
    private var cpuFallbackVariants: Set<ModelVariant> = []

    /// - Parameters:
    ///   - defaults: where the device-check verdict is cached.
    ///   - cachesDirectory: parent of `LocalSR/<id>/` (the app's Caches directory by default).
    public init(defaults: UserDefaults = .standard, cachesDirectory: URL? = nil) {
        self.defaults = defaults
        deviceCheck = AppleDeviceCheck(defaults: defaults)
        cacheRoot = (cachesDirectory ?? FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask)[0]).appendingPathComponent("LocalSR", isDirectory: true)
        AppleBenchmark.startIfRequested()
    }

    /// The verdict chosen by the last `prepare` for `model` (for the About sheet).
    public func verdict(for model: ModelKey) -> DeviceVerdict? {
        state.withLock { verdicts[model] }
    }

    /// The last full device-check report (nil when the verdict came from the cache).
    public func report(for model: ModelKey) -> AppleDeviceCheck.Report? {
        state.withLock { reports[model] }
    }

    public var lastJobStats: JobStats? {
        state.withLock { stats }
    }

    // MARK: UpscaleService

    public func prepare(model: ModelKey) async throws -> DeviceVerdict {
        await mutex.lock()
        do {
            let verdict = try await prepareLocked(model: model)
            await mutex.unlock()
            return verdict
        } catch {
            await mutex.unlock()
            throw error
        }
    }

    public func upscale(input: URL, model: ModelKey, fullScale: Bool, progress: @escaping (Double) -> Void) async throws -> UpscaleResult {
        try await upscaleForBenchmark(input: input, model: model, fullScale: fullScale, forceFull: false, gate: nil, progress: progress)
    }

    // Internal entry point: only the benchmark can request a gate bypass.
    func upscaleForBenchmark(input: URL, model: ModelKey, fullScale: Bool, forceFull: Bool, gate: ((GateDecision) -> Void)?, progress: @escaping (Double) -> Void) async throws -> UpscaleResult {
        await mutex.lock()
        do {
            let verdict = try await prepareLocked(model: model)
            let variant = verdict.variant ?? model.defaultVariant
            let id = UUID().uuidString
            let directory = cacheRoot.appendingPathComponent(id, isDirectory: true)
            let engine = self.engine
            let cancel = CancelFlag()
            let progress = SendableProgress(progress)
            let job = Box((model: model, variant: variant, unit: verdict.unit, forceFull: forceFull, gate: gate))
            let started = Date()
            let boxed: Box<(UpscaleResult, JobStats)> = try await withTaskCancellationHandler {
                try await withCheckedThrowingContinuation { (continuation: CheckedContinuation<Box<(UpscaleResult, JobStats)>, Error>) in
                    DispatchQueue.global(qos: .userInitiated).async {
                        do {
                            let r = try Self.runPipeline(input: input, fullScale: fullScale, model: job.value.model, variant: job.value.variant, unit: job.value.unit, engine: engine, directory: directory, id: id, started: started, cancel: cancel, progress: progress, forceFull: job.value.forceFull, gate: job.value.gate)
                            continuation.resume(returning: Box(r))
                        } catch {
                            try? FileManager.default.removeItem(at: directory)
                            continuation.resume(throwing: error)
                        }
                    }
                }
            } onCancel: {
                cancel.cancel()
            }
            if Task.isCancelled {
                try? FileManager.default.removeItem(at: directory)
                throw ServiceError.cancelled
            }
            let outcome = boxed.value
            state.withLock {
                stats = outcome.1
                if verdict.unit == .gpu && outcome.0.unit == .cpu { cpuFallbackVariants.insert(variant) }
            }
            await mutex.unlock()
            return outcome.0
        } catch {
            await mutex.unlock()
            throw error
        }
    }

    static func availableMemory() -> UInt64 {
        #if os(iOS)
        return UInt64(os_proc_available_memory())
        #else
        var stats = vm_statistics64()
        var count = mach_msg_type_number_t(MemoryLayout<vm_statistics64>.size / MemoryLayout<integer_t>.size)
        let status = withUnsafeMutablePointer(to: &stats) { ptr in
            ptr.withMemoryRebound(to: integer_t.self, capacity: Int(count)) {
                host_statistics64(mach_host_self(), HOST_VM_INFO64, $0, &count)
            }
        }
        guard status == KERN_SUCCESS else { return 0 }
        return UInt64(stats.free_count + stats.inactive_count) * UInt64(getpagesize())
        #endif
    }

    public func canUseFullScale(forInput input: URL) -> Bool {
        guard let source = CGImageSourceCreateWithURL(input as CFURL, nil),
              let props = CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [String: Any],
              let width = (props[kCGImagePropertyPixelWidth as String] as? NSNumber)?.intValue,
              let height = (props[kCGImagePropertyPixelHeight as String] as? NSNumber)?.intValue,
              width > 0, height > 0 else { return false }
        let target = SizePolicy.target(width: width, height: height)
        guard target.outputScale == 2 else { return false }
        return Double(Self.availableMemory()) >= Double(target.width) * Double(target.height) * 16 * 4 * Self.fullScaleMemoryFactor
    }

    public func saveToLibrary(_ result: UpscaleResult) async throws {
        let stem = result.inputURL.deletingPathExtension().lastPathComponent
        // No scale in the name: for large photos the scale against the original is not the model's 2x.
        try await PhotoLibrarySaver.save(fileURL: result.outputURL, originalFilename: "\(stem)-LocalSR.\(result.outputURL.pathExtension)")
    }

    // MARK: Preparation

    private func resolveBestVariantAndReport() async throws -> (ModelVariant, AppleDeviceCheck.Report) {
        let preferPhotoM = defaults.bool(forKey: "preferPhotoMForBest")
        if preferPhotoM {
            let report = try await deviceCheck.verdict(for: .photoM)
            return (.photoM, report)
        }
        #if DEBUG && targetEnvironment(simulator)
        if let rawTier = defaults.string(forKey: "debugSimulatedTier"),
           let simulated = DevicePerformanceTier(rawValue: rawTier) {
            let v: ModelVariant = simulated == .high ? .photoM : .photoS
            let report = try await deviceCheck.verdict(for: v)
            return (v, report)
        }
        #endif
        let cachedM = deviceCheck.cachedVerdict(variant: .photoM)
        let cachedS = deviceCheck.cachedVerdict(variant: .photoS)
        if cachedM != nil || cachedS != nil {
            let chosen = DevicePerformanceTier.chooseBestVariant(photoS: cachedS, photoM: cachedM, preferPhotoM: false)
            let report = try await deviceCheck.verdict(for: chosen)
            if chosen == .photoM,
               let ms = report.verdict.tileMs,
               DevicePerformanceTier.classify(unit: report.verdict.unit, tileMs: ms, variant: .photoM) != .high {
                let sReport = try await deviceCheck.verdict(for: .photoS)
                return (.photoS, sReport)
            }
            return (chosen, report)
        }
        let estimated = DevicePerformanceTier.estimateFromAppleModel(
            AppleDeviceCheck.deviceModel(),
            physicalMemoryBytes: Int64(min(ProcessInfo.processInfo.physicalMemory, UInt64(Int64.max)))
        )
        if estimated == .high {
            let mReport = try await deviceCheck.verdict(for: .photoM)
            if let ms = mReport.verdict.tileMs,
               DevicePerformanceTier.classify(unit: mReport.verdict.unit, tileMs: ms, variant: .photoM) == .high {
                return (.photoM, mReport)
            }
            let sReport = try await deviceCheck.verdict(for: .photoS)
            return (.photoS, sReport)
        } else {
            let sReport = try await deviceCheck.verdict(for: .photoS)
            if let ms = sReport.verdict.tileMs,
               DevicePerformanceTier.classify(unit: sReport.verdict.unit, tileMs: ms, variant: .photoS) == .high {
                let mReport = try await deviceCheck.verdict(for: .photoM)
                if mReport.verdict.unit != .cpu {
                    return (.photoM, mReport)
                }
            }
            return (.photoS, sReport)
        }
    }

    private func prepareLocked(model: ModelKey) async throws -> DeviceVerdict {
        let variant: ModelVariant
        let report: AppleDeviceCheck.Report
        if model == .best {
            let resolved = try await resolveBestVariantAndReport()
            variant = resolved.0
            report = resolved.1
        } else {
            variant = model.defaultVariant
            report = try await deviceCheck.verdict(for: variant)
        }
        state.withLock {
            reports[model] = report
            resolvedVariants[model] = variant
        }

        if state.withLock({ cpuFallbackVariants.contains(variant) }) {
            if engine.loadedVariant != variant || engine.loadedUnit != .cpu {
                try await engine.loadAsync(variant: variant, model: model, unit: .cpu)
            }
            let fallback = DeviceVerdict(unit: .cpu, reason: "GPU unavailable during this session; using CPU.", variant: variant)
            state.withLock { verdicts[model] = fallback }
            return fallback
        }
        var verdict = report.verdict.withVariant(variant)
        if engine.loadedVariant == variant, let unit = engine.loadedUnit, verdict.unit == unit {
            state.withLock { verdicts[model] = verdict }
            return verdict
        }
        do {
            try await engine.loadAsync(variant: variant, model: model, unit: verdict.unit)
        } catch {
            // The cached unit no longer loads (OS update, driver): forget the cache and use the CPU this session.
            if verdict.unit == .cpu { throw error }
            deviceCheck.clearCache(variant: variant)
            NSLog("LocalSR: loading \(variant.rawValue) on \(verdict.unit.rawValue) failed: \(error)")
            verdict = DeviceVerdict(unit: .cpu, reason: "The \(verdict.unit.platformDisplayName) couldn't load the model this time; using the CPU.", variant: variant)
            try await engine.loadAsync(variant: variant, model: model, unit: .cpu)
        }
        let chosen = verdict
        state.withLock { verdicts[model] = chosen }
        return verdict
    }

    // MARK: Pipeline (runs on a background queue)

    private static func runPipeline(input: URL, fullScale: Bool, model: ModelKey, variant: ModelVariant, unit: ComputeUnit, engine: CoreMLEngine, directory: URL, id: String, started: Date, cancel: CancelFlag, progress: SendableProgress, forceFull: Bool, gate: ((GateDecision) -> Void)?) throws -> (UpscaleResult, JobStats) {
        let t0 = Date()
        progress.report(0)
        let decoded = try ImageIOCodec.decode(input: input)
        let source = decoded.pixels
        let policy = SizePolicy.target(width: decoded.originalWidth, height: decoded.originalHeight)
        let needed = Double(source.width) * Double(source.height) * 16 * 4 * Self.fullScaleMemoryFactor
        let available = Self.availableMemory()
        let allowed = Double(available) >= needed
        let scale = fullScale && policy.outputScale == 2 && (allowed || forceFull) ? 4 : policy.outputScale
        let fullScaleFallback = fullScale && policy.outputScale == 2 && scale < 4
        gate?(GateDecision(required: UInt64(needed), available: available, allowed: allowed, scale: scale))
        let outWidth = source.width * scale, outHeight = source.height * scale
        let tDecoded = Date()
        if cancel.isCancelled { throw ServiceError.cancelled }

        let output = PixelBuffer(width: outWidth, height: outHeight)
        let tiles = TilePlanner.plan(width: source.width, height: source.height, halo: variant.halo, scale: scale)
        let window = CoreMLEngine.window
        // Stitching tile n (CPU) overlaps with predicting tile n + 1 (NPU/GPU). The engine alternates two output
        // buffers; at most one stitch is in flight, which is what keeps tile n's buffer intact until it is done.
        let stitchQueue = DispatchQueue(label: "localsr.stitch", qos: .userInitiated)
        let inFlight = DispatchGroup()
        defer { inFlight.wait() }
        nonisolated(unsafe) let outputPointer = output.pointer
        var usedUnit = unit
        for (index, tile) in tiles.enumerated() {
            if cancel.isCancelled { throw ServiceError.cancelled }
            func predict() throws -> TileOutputView {
                try engine.predict { dst in
                    ApplePixelKernels.fillWindow(source: source.pointer, width: source.width, height: source.height, tile: tile, window: window, dst: dst)
                }
            }
            let view: TileOutputView
            do {
                #if os(iOS)
                let background = DispatchQueue.main.sync { UIApplication.shared.applicationState == .background }
                if usedUnit == .gpu && background { throw ServiceError.gpuUnavailable }
                #endif
                view = try predict()
            } catch {
                guard usedUnit == .gpu else { throw error }
                inFlight.wait()
                try engine.load(variant: variant, model: model, unit: .cpu)
                usedUnit = .cpu
                view = try predict()
            }
            inFlight.wait()
            let planned = Box(tile)
            inFlight.enter()
            stitchQueue.async {
                ApplePixelKernels.stitch(tile: planned.value, output: view, image: outputPointer, outputWidth: outWidth, outputScale: scale)
                inFlight.leave()
            }
            progress.report(0.95 * Double(index + 1) / Double(tiles.count))
        }
        inFlight.wait()
        let tTiles = Date()
        if cancel.isCancelled { throw ServiceError.cancelled }

        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        // A transparent source keeps its transparency: the mask is scaled up and the result is saved as PNG.
        var alphaInfo = CGImageAlphaInfo.noneSkipLast
        if let mask = decoded.alpha {
            try ImageIOCodec.applyAlpha(mask, width: source.width, height: source.height, to: output)
            alphaInfo = .last
        }
        let outputURL = directory.appendingPathComponent(decoded.alpha == nil ? "output.heic" : "output.png")
        let previewURL = directory.appendingPathComponent("preview.jpg")
        let encoded = try ImageIOCodec.encodeOutput(pixels: output, colorSpace: decoded.colorSpace, decoded: decoded, format: decoded.alpha == nil ? .heic : .png, to: outputURL, alphaInfo: alphaInfo)
        if cancel.isCancelled { throw ServiceError.cancelled }
        _ = try ImageIOCodec.writePreviewJPEG(pixels: output, colorSpace: decoded.colorSpace, to: previewURL, alphaInfo: alphaInfo)
        if cancel.isCancelled { throw ServiceError.cancelled }
        let tDone = Date()
        progress.report(1)

        let result = UpscaleResult(id: id, inputURL: input, outputURL: outputURL, previewURL: previewURL, width: outWidth, height: outHeight, model: model, unit: usedUnit, seconds: tDone.timeIntervalSince(t0), outputScale: scale, fullScaleFallback: fullScaleFallback)
        let stats = JobStats(tiles: tiles.count, decodeSeconds: tDecoded.timeIntervalSince(t0), tilesSeconds: tTiles.timeIntervalSince(tDecoded), encodeSeconds: tDone.timeIntervalSince(tTiles), gainMapNote: encoded.note)
        if cancel.isCancelled { throw ServiceError.cancelled }
        return (result, stats)
    }
}

extension ImageIOCodec {
    /// The phone pipeline keeps transparency (it restores the mask and saves PNG).
    static func decode(input: URL) throws -> DecodedImage { try decode(url: input, keepAlpha: true) }
}

struct Box<T>: @unchecked Sendable { let value: T; init(_ value: T) { self.value = value } }

final class CancelFlag: @unchecked Sendable {
    private let lock = NSLock()
    private var flag = false
    func cancel() { lock.lock(); flag = true; lock.unlock() }
    var isCancelled: Bool { lock.lock(); defer { lock.unlock() }; return flag }
}

final class SendableProgress: @unchecked Sendable {
    private let callback: (Double) -> Void
    init(_ callback: @escaping (Double) -> Void) { self.callback = callback }
    func report(_ value: Double) { callback(value) }
}

/// FIFO async mutex.
actor AsyncMutex {
    private var locked = false
    private var waiters: [CheckedContinuation<Void, Never>] = []
    func lock() async {
        if !locked { locked = true; return }
        await withCheckedContinuation { waiters.append($0) }
    }
    func unlock() {
        if waiters.isEmpty { locked = false } else { waiters.removeFirst().resume() }
    }
}
#endif
