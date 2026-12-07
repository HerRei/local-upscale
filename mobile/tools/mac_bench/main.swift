import Foundation

// Mac command-line runner for the Core ML measurements. Build and run (see docs/model-candidates-2026-11.md):
//   swiftc -O -o <bin> Darwin/BenchTests/CoreMLBenchCore.swift tools/mac_bench/main.swift
//   <bin> --input tile.png --out result.json --runs 30 --warmup 5 \
//         [--units ane,gpu] [--no-cpu-ref] --model name=path/to/model.mlmodelc[=reference.f32] ...
// --no-cpu-ref skips the CPU_ONLY pass, so that the process peak footprint reflects one model on one unit.
// reference.f32 is the PyTorch FP32 output as raw little-endian float32, planar [3,1536,1536].

var models: [(name: String, url: URL, reference: [Float]?)] = []
var inputPath = "", outPath = ""
var runs = 30, warmup = 5
var units: [BenchUnit] = [.ane, .gpu]
var withCPUReference = true
var arguments = CommandLine.arguments.dropFirst().makeIterator()
while let flag = arguments.next() {
    switch flag {
    case "--input": inputPath = arguments.next() ?? ""
    case "--out": outPath = arguments.next() ?? ""
    case "--runs": runs = Int(arguments.next() ?? "") ?? runs
    case "--warmup": warmup = Int(arguments.next() ?? "") ?? warmup
    case "--units":
        units = (arguments.next() ?? "").split(separator: ",").map { $0 == "ane" ? BenchUnit.ane : .gpu }
    case "--no-cpu-ref": withCPUReference = false
    case "--model":
        let parts = (arguments.next() ?? "").components(separatedBy: "=")
        guard parts.count >= 2 else { fatalError("--model name=path[=reference.f32]") }
        var reference: [Float]?
        if parts.count >= 3 {
            let data = try Data(contentsOf: URL(fileURLWithPath: parts[2]))
            reference = data.withUnsafeBytes { Array($0.bindMemory(to: Float.self)) }
        }
        models.append((parts[0], URL(fileURLWithPath: parts[1]), reference))
    default: fatalError("unknown argument \(flag)")
    }
}
guard !models.isEmpty, !inputPath.isEmpty, !outPath.isEmpty else { fatalError("need --input, --out and at least one --model") }

let input = try CoreMLBench.loadTile(png: URL(fileURLWithPath: inputPath))
var results: [BenchRun] = []
for model in models {
    // Placement of the CPU_AND_NE configuration is the same for both rows of the model.
    let placement = await CoreMLBench.placement(url: model.url, unit: .ane)
    let cpuOutput = withCPUReference
        ? await CoreMLBench.run(model: model.name, url: model.url, unit: .cpu, input: input, runs: 1, warmup: 0, cpuReference: nil).1
        : nil
    for unit in units {
        var (run, _) = await CoreMLBench.run(model: model.name, url: model.url, unit: unit, input: input, runs: runs, warmup: warmup,
                                              cpuReference: cpuOutput, fp32Reference: model.reference)
        if unit == .ane { run.placement = placement }
        results.append(run)
        print("\(model.name) \(unit.rawValue): median \(String(format: "%.2f", run.tileMsMedian)) ms/tile, \(String(format: "%.1f", run.msPerMegapixel)) ms/MP, psnr_ref \(run.psnrVsReference.map { String(format: "%.2f", $0) } ?? "-"), error \(run.error ?? "none")")
    }
}
let encoder = JSONEncoder()
encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
try encoder.encode(results).write(to: URL(fileURLWithPath: outPath))
