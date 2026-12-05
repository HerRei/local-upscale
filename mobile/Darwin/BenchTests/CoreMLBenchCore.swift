import Foundation
import CoreML
import CoreGraphics
import ImageIO
#if canImport(Darwin)
import Darwin
#endif

// Core ML measurement code shared by the on-device XCTest (ModelBenchTests.swift) and the Mac command-line
// runner (tools/mac_bench/main.swift, compiled together with this file). It follows the app's own path
// (CoreMLEngine: FP16 planar input [1,3,384,384], FP16 output [1,3,1536,1536] written into caller-owned
// buffers via outputBackings), so the numbers match what the app sees. Nothing here depends on the app.

enum BenchUnit: String, CaseIterable, Codable, Sendable {
    case ane = "CPU_AND_NE"
    case gpu = "CPU_AND_GPU"
    case cpu = "CPU_ONLY"

    var computeUnits: MLComputeUnits {
        switch self {
        case .ane: return .cpuAndNeuralEngine
        case .gpu: return .cpuAndGPU
        case .cpu: return .cpuOnly
        }
    }
}

struct BenchPlacement: Codable, Sendable {
    /// Operations that have a device usage (consts and the like have none).
    var opsWithUsage = 0
    /// Operation counts by preferred device: "ane", "gpu", "cpu".
    var counts: [String: Int] = [:]
    /// Share of the estimated cost by preferred device (sums to 1).
    var costShares: [String: Double] = [:]
    /// Operations that do not prefer the Neural Engine, as "device:operator" -> count.
    var offAneOps: [String: Int] = [:]
    /// Preferred device of every pixel_shuffle operation.
    var pixelShuffle: [String] = []
    var error: String?
}

struct BenchRun: Codable, Sendable {
    var model: String
    var units: String
    var runs: Int
    var warmup: Int
    var loadMs: Double = 0
    var tileMsMedian: Double = 0
    var tileMsMin: Double = 0
    var tileMsP90: Double = 0
    var tileMsMax: Double = 0
    var msPerMegapixel: Double = 0
    /// PSNR of this run's first output against the CPU_ONLY output of the same model (FP16 vs FP16).
    var psnrVsCPU: Double?
    /// PSNR against an externally supplied FP32 reference (the Mac runner passes the PyTorch output).
    var psnrVsReference: Double?
    var outputBackingsUsed = true
    var thermalBefore = ""
    var thermalAfter = ""
    /// os_proc_available_memory() in bytes (iOS only; nil elsewhere).
    var availableBeforeLoad: Int?
    var availableAfterLoad: Int?
    var availableAfterPredict: Int?
    /// Resident footprint (phys_footprint) in MB: before load, after load, after the timed runs, and the
    /// kernel's peak for the process so far. Includes our own two 14 MB output buffers.
    var footprintBeforeMB: Double = 0
    var footprintAfterLoadMB: Double = 0
    var footprintAfterPredictMB: Double = 0
    var footprintPeakMB: Double = 0
    var placement: BenchPlacement?
    var error: String?
}

enum CoreMLBench {
    static let side = 384
    static let outSide = 1536
    static let megapixelsPerTile = Double(side * side) / 1_000_000

    // MARK: Input

    /// Decodes a PNG the way the app decodes its probe: 8-bit sRGB, value / 255, planar CHW.
    static func loadTile(png url: URL) throws -> [Float16] {
        guard let source = CGImageSourceCreateWithURL(url as CFURL, nil),
              let image = CGImageSourceCreateImageAtIndex(source, 0, nil) else {
            throw NSError(domain: "Bench", code: 1, userInfo: [NSLocalizedDescriptionKey: "cannot decode \(url.path)"])
        }
        guard image.width == side, image.height == side else {
            throw NSError(domain: "Bench", code: 2, userInfo: [NSLocalizedDescriptionKey: "tile must be \(side)x\(side), got \(image.width)x\(image.height)"])
        }
        var rgba = [UInt8](repeating: 0, count: side * side * 4)
        let space = CGColorSpace(name: CGColorSpace.sRGB)!
        let drawn = rgba.withUnsafeMutableBytes { raw -> Bool in
            guard let context = CGContext(data: raw.baseAddress, width: side, height: side, bitsPerComponent: 8, bytesPerRow: side * 4, space: space, bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else { return false }
            context.draw(image, in: CGRect(x: 0, y: 0, width: side, height: side))
            return true
        }
        guard drawn else { throw NSError(domain: "Bench", code: 3, userInfo: [NSLocalizedDescriptionKey: "no bitmap context"]) }
        var planar = [Float16](repeating: 0, count: 3 * side * side)
        for i in 0..<(side * side) {
            for c in 0..<3 { planar[c * side * side + i] = Float16(Float(rgba[i * 4 + c]) / 255) }
        }
        return planar
    }

    // MARK: Memory and state

    static func footprint() -> (current: UInt64, peak: UInt64) {
        var info = task_vm_info_data_t()
        var count = mach_msg_type_number_t(MemoryLayout<task_vm_info_data_t>.size / MemoryLayout<natural_t>.size)
        let kr = withUnsafeMutablePointer(to: &info) { pointer in
            pointer.withMemoryRebound(to: integer_t.self, capacity: Int(count)) {
                task_info(mach_task_self_, task_flavor_t(TASK_VM_INFO), $0, &count)
            }
        }
        guard kr == KERN_SUCCESS else { return (0, 0) }
        return (info.phys_footprint, UInt64(max(0, info.ledger_phys_footprint_peak)))
    }

    static func megabytes(_ bytes: UInt64) -> Double { (Double(bytes) / 1_048_576 * 10).rounded() / 10 }

    static func availableMemory() -> Int? {
        #if os(iOS)
        return Int(os_proc_available_memory())
        #else
        return nil
        #endif
    }

    static func thermalName() -> String {
        switch ProcessInfo.processInfo.thermalState {
        case .nominal: return "nominal"
        case .fair: return "fair"
        case .serious: return "serious"
        case .critical: return "critical"
        @unknown default: return "unknown"
        }
    }

    // MARK: Placement

    static func placement(url: URL, unit: BenchUnit) async -> BenchPlacement {
        var result = BenchPlacement()
        do {
            let configuration = MLModelConfiguration()
            configuration.computeUnits = unit.computeUnits
            let plan = try await MLComputePlan.load(contentsOf: url, configuration: configuration)
            guard case .program(let program) = plan.modelStructure else {
                result.error = "not an ML program"
                return result
            }
            var costs: [String: Double] = [:]
            func device(_ usage: MLComputePlan.DeviceUsage) -> String {
                switch usage.preferred {
                case .neuralEngine: return "ane"
                case .gpu: return "gpu"
                case .cpu: return "cpu"
                @unknown default: return "other"
                }
            }
            func visit(_ block: MLModelStructure.Program.Block) {
                for op in block.operations {
                    if let usage = plan.deviceUsage(for: op) {
                        let name = device(usage)
                        result.opsWithUsage += 1
                        result.counts[name, default: 0] += 1
                        if let cost = plan.estimatedCost(of: op) { costs[name, default: 0] += cost.weight }
                        if name != "ane" { result.offAneOps["\(name):\(op.operatorName)", default: 0] += 1 }
                        if op.operatorName == "pixel_shuffle" { result.pixelShuffle.append(name) }
                    }
                    for inner in op.blocks { visit(inner) }
                }
            }
            for function in program.functions.values { visit(function.block) }
            let total = costs.values.reduce(0, +)
            if total > 0 { result.costShares = costs.mapValues { ($0 / total * 10000).rounded() / 10000 } }
        } catch {
            result.error = "\(error)"
        }
        return result
    }

    // MARK: Prediction

    /// One model on one compute-unit setting: load, `warmup` predictions, `runs` timed predictions.
    /// `cpuReference` is the FP16 output of the CPU_ONLY run of the same model (see `cpuOutput`).
    static func run(model name: String, url: URL, unit: BenchUnit, input: [Float16], runs: Int, warmup: Int,
                    cpuReference: [Float16]?, fp32Reference: [Float]? = nil) async -> (BenchRun, [Float16]?) {
        var report = BenchRun(model: name, units: unit.rawValue, runs: runs, warmup: warmup)
        report.thermalBefore = thermalName()
        report.availableBeforeLoad = availableMemory()
        let before = footprint()
        report.footprintBeforeMB = megabytes(before.current)
        do {
            let configuration = MLModelConfiguration()
            configuration.computeUnits = unit.computeUnits
            let t0 = DispatchTime.now().uptimeNanoseconds
            let model = try await MLModel.load(contentsOf: url, configuration: configuration)
            report.loadMs = Double(DispatchTime.now().uptimeNanoseconds - t0) / 1e6
            report.availableAfterLoad = availableMemory()
            report.footprintAfterLoadMB = megabytes(footprint().current)

            let inputCount = 3 * side * side, outputCount = 3 * outSide * outSide
            let inputBuffer = UnsafeMutablePointer<Float16>.allocate(capacity: inputCount)
            let outputBuffer = UnsafeMutablePointer<Float16>.allocate(capacity: outputCount)
            defer { inputBuffer.deallocate(); outputBuffer.deallocate() }
            input.withUnsafeBufferPointer { inputBuffer.update(from: $0.baseAddress!, count: inputCount) }
            outputBuffer.initialize(repeating: 0, count: outputCount)
            let inputArray = try MLMultiArray(dataPointer: inputBuffer, shape: [1, 3, NSNumber(value: side), NSNumber(value: side)], dataType: .float16,
                                              strides: [NSNumber(value: inputCount), NSNumber(value: side * side), NSNumber(value: side), 1], deallocator: nil)
            let outputArray = try MLMultiArray(dataPointer: outputBuffer, shape: [1, 3, NSNumber(value: outSide), NSNumber(value: outSide)], dataType: .float16,
                                               strides: [NSNumber(value: outputCount), NSNumber(value: outSide * outSide), NSNumber(value: outSide), 1], deallocator: nil)
            let provider = try MLDictionaryFeatureProvider(dictionary: ["image": MLFeatureValue(multiArray: inputArray)])
            let options = MLPredictionOptions()
            options.outputBackings = ["out": outputArray]
            var useBackings = true

            func predict() throws {
                if useBackings {
                    do { _ = try model.prediction(from: provider, options: options); return } catch { useBackings = false }
                }
                // A backend that cannot write into our buffer: let Core ML allocate the output, then copy it.
                let result = try model.prediction(from: provider)
                guard let array = result.featureValue(for: "out")?.multiArrayValue, array.dataType == .float16 else {
                    throw NSError(domain: "Bench", code: 4, userInfo: [NSLocalizedDescriptionKey: "unexpected output"])
                }
                let strides = array.strides.map { $0.intValue }
                array.withUnsafeBytes { raw in
                    let source = raw.baseAddress!.assumingMemoryBound(to: Float16.self)
                    for c in 0..<3 { for y in 0..<outSide { for x in 0..<outSide {
                        outputBuffer[(c * outSide + y) * outSide + x] = source[c * strides[1] + y * strides[2] + x * strides[3]]
                    } } }
                }
            }

            for _ in 0..<warmup { try predict() }
            var times: [Double] = []
            for _ in 0..<runs {
                let t = DispatchTime.now().uptimeNanoseconds
                try predict()
                times.append(Double(DispatchTime.now().uptimeNanoseconds - t) / 1e6)
            }
            report.outputBackingsUsed = useBackings
            report.availableAfterPredict = availableMemory()
            let after = footprint()
            report.footprintAfterPredictMB = megabytes(after.current)
            report.footprintPeakMB = megabytes(after.peak)
            report.thermalAfter = thermalName()
            times.sort()
            report.tileMsMin = times.first ?? 0
            report.tileMsMax = times.last ?? 0
            report.tileMsMedian = times.isEmpty ? 0 : (times.count % 2 == 1 ? times[times.count / 2] : (times[times.count / 2 - 1] + times[times.count / 2]) / 2)
            report.tileMsP90 = times.isEmpty ? 0 : times[min(times.count - 1, Int((Double(times.count) * 0.9).rounded(.up)) - 1)]
            report.msPerMegapixel = report.tileMsMedian / megapixelsPerTile
            let output = Array(UnsafeBufferPointer(start: outputBuffer, count: outputCount))
            if let cpuReference, cpuReference.count == outputCount { report.psnrVsCPU = psnr(output, cpuReference) }
            if let fp32Reference, fp32Reference.count == outputCount { report.psnrVsReference = psnr(output, fp32Reference) }
            return (report, output)
        } catch {
            report.error = "\(error)"
            return (report, nil)
        }
    }

    static func psnr<A: Collection, B: Collection>(_ a: A, _ b: B) -> Double where A.Element == Float16, B.Element == Float16 {
        var sum = 0.0
        for (x, y) in zip(a, b) { let d = Double(x) - Double(y); sum += d * d }
        return psnr(meanSquare: sum / Double(a.count))
    }

    static func psnr(_ a: [Float16], _ reference: [Float]) -> Double {
        var sum = 0.0
        for i in 0..<a.count { let d = Double(a[i]) - Double(reference[i]); sum += d * d }
        return psnr(meanSquare: sum / Double(a.count))
    }

    private static func psnr(meanSquare: Double) -> Double {
        // A NaN/Inf output gives a NaN mean square; report it as -1 so the JSON stays valid.
        if meanSquare.isNaN || meanSquare.isInfinite { return -1 }
        return meanSquare == 0 ? 200 : 10 * log10(1 / meanSquare)
    }
}
