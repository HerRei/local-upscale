import XCTest
import CoreML

/// On-device Core ML benchmark of the next-release model candidates (XS, S, M) next to today's Best and Fast.
///
/// For every model it measures CPU_AND_NE and CPU_AND_GPU: ms per 384x384 tile, ms per input megapixel,
/// the MLComputePlan placement, PSNR against the model's own CPU_ONLY output, and memory around load and
/// prediction (os_proc_available_memory). The result is one JSON document, delivered as a test attachment
/// (survives in the .xcresult), printed on one stdout line starting with LOCALSR_BENCH_JSON, and written to
/// the app container's Documents folder.
///
/// Skipped on the simulator, where Core ML runs on the CPU only. The candidate models live in this test
/// bundle only (Models/ios-candidates, produced by tools/export_models.py --set candidates), together with
/// copies of Best and Fast. The bundle is a UI-testing bundle, so the tests run in a plain runner app (no
/// host app: a hosted bundle cannot be built for a generic device here). Settings (xcodebuild passes variables
/// with the TEST_RUNNER_ prefix): BENCH_RUNS (default 30 timed tiles), BENCH_WARMUP (default 5).
final class ModelBenchTests: XCTestCase {
    private struct Report: Encodable {
        var schema = 1
        var date: String
        var deviceIdentifier: String
        var operatingSystem: String
        var physicalMemoryMB: Int
        var lowPowerMode: Bool
        var thermalStateAtStart: String
        var tileMegapixels: Double
        var input: String
        var runsPerCell: Int
        var warmup: Int
        var results: [BenchRun]
    }

    private static func machineIdentifier() -> String {
        var system = utsname()
        uname(&system)
        return withUnsafePointer(to: &system.machine) {
            $0.withMemoryRebound(to: CChar.self, capacity: Int(_SYS_NAMELEN)) { String(cString: $0) }
        }
    }

    private func setting(_ name: String, default value: Int) -> Int {
        ProcessInfo.processInfo.environment[name].flatMap(Int.init).map { max(1, $0) } ?? value
    }

    func testCoreMLBenchmark() async throws {
        #if targetEnvironment(simulator)
        throw XCTSkip("Core ML runs on the CPU only in the simulator; run this benchmark on a real iPhone.")
        #else
        let bundle = Bundle(for: ModelBenchTests.self)
        let runs = setting("BENCH_RUNS", default: 30)
        let warmup = setting("BENCH_WARMUP", default: 5)

        var models: [(name: String, url: URL)] = []
        let candidateFolder = bundle.url(forResource: "ios-candidates", withExtension: nil)
        for name in ["xs", "s", "m", "anime"] {
            if let url = bundle.url(forResource: "localsr_\(name)", withExtension: "mlmodelc") {
                models.append((name, url))
            } else if let url = candidateFolder?.appendingPathComponent("localsr_\(name).mlmodelc"), FileManager.default.fileExists(atPath: url.path) {
                models.append((name, url))
            }
        }
        XCTAssertEqual(models.count, 4, "shipped models missing from the test bundle")
        for name in ["best", "fast"] {
            if let url = bundle.url(forResource: "localsr_\(name)", withExtension: "mlmodelc") { models.append((name, url)) }
        }
        try XCTSkipIf(models.isEmpty, "no models found")

        let tileURL = try XCTUnwrap(bundle.url(forResource: "bench_tile", withExtension: "png"))
        let input = try CoreMLBench.loadTile(png: tileURL)

        var results: [BenchRun] = []
        for model in models {
            let placement = await CoreMLBench.placement(url: model.url, unit: .ane)
            // One CPU_ONLY prediction is the numeric reference for the PSNR of the other units.
            let cpu = await CoreMLBench.run(model: model.name, url: model.url, unit: .cpu, input: input, runs: 1, warmup: 0, cpuReference: nil)
            for unit in [BenchUnit.ane, .gpu] {
                var (run, _) = await CoreMLBench.run(model: model.name, url: model.url, unit: unit, input: input, runs: runs, warmup: warmup, cpuReference: cpu.1)
                if unit == .ane { run.placement = placement }
                results.append(run)
                let psnr = run.psnrVsCPU.map { String(format: "%.2f", $0) } ?? "-"
                print("LOCALSR_BENCH \(model.name) \(unit.rawValue) median_ms=\(String(format: "%.2f", run.tileMsMedian)) ms_per_mp=\(String(format: "%.1f", run.msPerMegapixel)) psnr_vs_cpu=\(psnr) error=\(run.error ?? "none")")
            }
        }

        let process = ProcessInfo.processInfo
        let report = Report(date: ISO8601DateFormatter().string(from: Date()), deviceIdentifier: Self.machineIdentifier(),
                            operatingSystem: process.operatingSystemVersionString, physicalMemoryMB: Int(process.physicalMemory / 1_048_576),
                            lowPowerMode: process.isLowPowerModeEnabled, thermalStateAtStart: results.first?.thermalBefore ?? "",
                            tileMegapixels: CoreMLBench.megapixelsPerTile, input: "bench_tile.png", runsPerCell: runs, warmup: warmup, results: results)
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
        let pretty = try encoder.encode(report)
        encoder.outputFormatting = [.sortedKeys]
        let compact = try encoder.encode(report)
        print("LOCALSR_BENCH_JSON " + String(decoding: compact, as: UTF8.self))

        let fileName = "localsr-model-bench-\(report.deviceIdentifier).json"
        let attachment = XCTAttachment(data: pretty, uniformTypeIdentifier: "public.json")
        attachment.name = fileName
        attachment.lifetime = .keepAlways
        add(attachment)
        if let documents = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask).first {
            try pretty.write(to: documents.appendingPathComponent(fileName))
        }

        XCTAssertTrue(results.allSatisfy { $0.error == nil }, "some cells failed: \(results.filter { $0.error != nil }.map { "\($0.model) \($0.units): \($0.error ?? "")" })")
        #endif
    }
}
