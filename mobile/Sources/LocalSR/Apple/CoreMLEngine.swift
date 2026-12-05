#if !SKIP
import Foundation
import CoreML
import Accelerate
import LocalSRCore

/// Core ML implementation of `SREngine`.
///
/// Model: precompiled `.mlmodelc`, FP16 input `image` [1,3,384,384] -> FP16 output `out` [1,3,1536,1536].
/// The input and output tensors live in buffers owned by the engine and are reused for every tile
/// (the input array wraps `inputBuffer`, the output uses `MLPredictionOptions.outputBackings`).
/// An engine runs one prediction at a time; create one engine per concurrent job.
public final class CoreMLEngine: SREngine, @unchecked Sendable {
    public static let window = 384
    public static let outputSize = 1536
    static let inputName = "image"
    static let outputName = "out"

    public enum EngineError: LocalizedError, CustomStringConvertible {
        public var errorDescription: String? { description }
        case notLoaded
        case badTile(Int)
        case badOutput(String)
        public var description: String {
            switch self {
            case .notLoaded: return "Model not loaded"
            case .badTile(let n): return "Unexpected tile length: \(n) floats"
            case .badOutput(let why): return "Unexpected model output: \(why)"
            }
        }
    }

    public private(set) var loadedModel: ModelKey?
    public private(set) var loadedVariant: ModelVariant?
    public private(set) var loadedUnit: ComputeUnit?
    public private(set) var loadedTabletModel: TabletModelID?
    private var model: MLModel?

    private let inputCount: Int
    private let outputCount: Int
    private let modelWindow: Int
    private let modelOutputSize: Int
    private let inputBuffer: UnsafeMutablePointer<Float16>
    /// Two output buffers used alternately, so that the caller can still read the previous tile while the
    /// next one is predicted (the view of tile n stays valid until tile n + 2 is predicted).
    private let outputBuffers: [UnsafeMutablePointer<Float16>]
    private let inputArray: MLMultiArray
    private let outputArrays: [MLMultiArray]
    private var phase = 0
    private let provider: MLDictionaryFeatureProvider
    private var useOutputBackings = true
    /// Keeps the latest two predictions (and so the memory behind `TileOutputView`) alive.
    private var results: [MLFeatureProvider?] = [nil, nil]

    public convenience init() { self.init(window: Self.window, modelScale: 4) }

    public init(window: Int, modelScale: Int) {
        precondition(window > 0 && (modelScale == 1 || modelScale == 4))
        let w = window, o = window * modelScale
        modelWindow = w
        modelOutputSize = o
        inputCount = 3 * w * w
        outputCount = 3 * o * o
        inputBuffer = UnsafeMutablePointer<Float16>.allocate(capacity: 3 * w * w)
        inputBuffer.initialize(repeating: 0, count: 3 * w * w)
        outputBuffers = (0..<2).map { _ in
            let p = UnsafeMutablePointer<Float16>.allocate(capacity: 3 * o * o)
            p.initialize(repeating: 0, count: 3 * o * o)
            return p
        }
        inputArray = try! MLMultiArray(dataPointer: inputBuffer, shape: [1, 3, NSNumber(value: w), NSNumber(value: w)], dataType: .float16, strides: [NSNumber(value: 3 * w * w), NSNumber(value: w * w), NSNumber(value: w), 1], deallocator: nil)
        outputArrays = outputBuffers.map { buffer in
            try! MLMultiArray(dataPointer: buffer, shape: [1, 3, NSNumber(value: o), NSNumber(value: o)], dataType: .float16, strides: [NSNumber(value: 3 * o * o), NSNumber(value: o * o), NSNumber(value: o), 1], deallocator: nil)
        }
        provider = try! MLDictionaryFeatureProvider(dictionary: [CoreMLEngine.inputName: MLFeatureValue(multiArray: inputArray)])
    }

    deinit {
        inputBuffer.deallocate()
        for buffer in outputBuffers { buffer.deallocate() }
    }

    // MARK: Loading

    static func configuration(for unit: ComputeUnit) -> MLModelConfiguration {
        let config = MLModelConfiguration()
        switch unit {
        case .npu: config.computeUnits = .cpuAndNeuralEngine
        case .gpu: config.computeUnits = .cpuAndGPU
        case .cpu: config.computeUnits = .cpuOnly
        }
        return config
    }

    public func load(model key: ModelKey, unit: ComputeUnit) throws {
        try load(variant: key.defaultVariant, model: key, unit: unit)
    }

    /// Async variant (Core ML loads on its own queue, so a caller can put a timeout around it).
    public func loadAsync(model key: ModelKey, unit: ComputeUnit) async throws {
        try await loadAsync(variant: key.defaultVariant, model: key, unit: unit)
    }

    public func load(variant: ModelVariant, model key: ModelKey? = nil, unit: ComputeUnit) throws {
        precondition(modelWindow == Self.window && modelOutputSize == Self.outputSize)
        let url = try AppleResources.variantURL(variant)
        let loaded = try MLModel(contentsOf: url, configuration: Self.configuration(for: unit))
        adopt(loaded, key, variant, unit)
    }

    public func loadAsync(variant: ModelVariant, model key: ModelKey? = nil, unit: ComputeUnit) async throws {
        precondition(modelWindow == Self.window && modelOutputSize == Self.outputSize)
        let url = try AppleResources.variantURL(variant)
        let loaded = try await MLModel.load(contentsOf: url, configuration: Self.configuration(for: unit))
        adopt(loaded, key, variant, unit)
    }

    private func adopt(_ loaded: MLModel, _ key: ModelKey?, _ variant: ModelVariant, _ unit: ComputeUnit) {
        model = loaded
        loadedModel = key
        loadedVariant = variant
        loadedTabletModel = nil
        loadedUnit = unit
        results = [nil, nil]
        useOutputBackings = true
    }

    /// Loads a converted tablet artifact matching the window and scale of this engine.
    public func load(tabletModel key: TabletModelID, unit: ComputeUnit) throws {
        let descriptor = ModelCatalog.model(key)
        precondition(descriptor.window == modelWindow && descriptor.window * descriptor.scale == modelOutputSize)
        let url = try AppleResources.tabletModelURL(key)
        model = try MLModel(contentsOf: url, configuration: Self.configuration(for: unit))
        loadedModel = nil
        loadedTabletModel = key
        loadedUnit = unit
        results = [nil, nil]
        useOutputBackings = true
    }

    public func loadAsync(tabletModel key: TabletModelID, unit: ComputeUnit) async throws {
        let descriptor = ModelCatalog.model(key)
        precondition(descriptor.window == modelWindow && descriptor.window * descriptor.scale == modelOutputSize)
        let url = try AppleResources.tabletModelURL(key)
        let loaded = try await MLModel.load(contentsOf: url, configuration: Self.configuration(for: unit))
        model = loaded
        loadedModel = nil
        loadedTabletModel = key
        loadedUnit = unit
        results = [nil, nil]
        useOutputBackings = true
    }

    public func unload() {
        model = nil
        loadedModel = nil
        loadedVariant = nil
        loadedTabletModel = nil
        loadedUnit = nil
        results = [nil, nil]
    }

    // MARK: Prediction

    /// Runs one tile. `fill` writes the planar FP16 input into the reused input buffer.
    /// The returned view stays valid until the second next call (two alternating output buffers).
    func predict(predictionStarted: () -> Void = {}, predictionEnded: () -> Void = {}, fill: (UnsafeMutablePointer<Float16>) -> Void) throws -> TileOutputView {
        guard let model else { throw EngineError.notLoaded }
        fill(inputBuffer)
        predictionStarted()
        defer { predictionEnded() }
        phase ^= 1
        let result: MLFeatureProvider
        if useOutputBackings {
            let options = MLPredictionOptions()
            options.outputBackings = [Self.outputName: outputArrays[phase]]
            do {
                result = try model.prediction(from: provider, options: options)
            } catch {
                // A backend that cannot write into our buffer: fall back to Core ML's own output arrays.
                useOutputBackings = false
                result = try model.prediction(from: provider)
            }
        } else {
            result = try model.prediction(from: provider)
        }
        results[phase] = result
        guard let array = result.featureValue(for: Self.outputName)?.multiArrayValue else {
            throw EngineError.badOutput("no multi-array named \(Self.outputName)")
        }
        guard array.dataType == .float16, array.shape.count == 4, array.shape[1].intValue == 3, array.shape[2].intValue == modelOutputSize, array.shape[3].intValue == modelOutputSize else {
            throw EngineError.badOutput("dtype \(array.dataType.rawValue) shape \(array.shape)")
        }
        let strides = array.strides.map { $0.intValue }
        // Core ML keeps this memory alive as long as `result` is (it is stored in `results`), so the
        // pointer may outlive the closure. When our own backing was used it is simply `outputBuffers[phase]`.
        let base: UnsafePointer<Float16> = array.withUnsafeBytes { raw in
            UnsafePointer(raw.baseAddress!.assumingMemoryBound(to: Float16.self))
        }
        return TileOutputView(base: base, channelStride: strides[1], rowStride: strides[2], columnStride: strides[3])
    }

    /// `SREngine`: planar float [0,1] input and output at this engine’s model dimensions.
    public func run(tile: [Float]) throws -> [Float] {
        guard tile.count == inputCount else { throw EngineError.badTile(tile.count) }
        let view = try predict { dst in
            tile.withUnsafeBufferPointer { src in
                var s = vImage_Buffer(data: UnsafeMutableRawPointer(mutating: src.baseAddress!), height: 1, width: vImagePixelCount(inputCount), rowBytes: inputCount * 4)
                var d = vImage_Buffer(data: UnsafeMutableRawPointer(dst), height: 1, width: vImagePixelCount(inputCount), rowBytes: inputCount * 2)
                vImageConvert_PlanarFtoPlanar16F(&s, &d, vImage_Flags(kvImageNoFlags))
            }
        }
        return toFloats(view)
    }

    /// Planar float copy of a prediction.
    func toFloats(_ view: TileOutputView) -> [Float] {
        let o = modelOutputSize
        var result = [Float](repeating: 0, count: outputCount)
        result.withUnsafeMutableBufferPointer { out in
            for c in 0..<3 {
                for y in 0..<o {
                    let src = view.base + c * view.channelStride + y * view.rowStride
                    let dst = out.baseAddress! + (c * o + y) * o
                    if view.columnStride == 1 {
                        var s = vImage_Buffer(data: UnsafeMutableRawPointer(mutating: src), height: 1, width: vImagePixelCount(o), rowBytes: o * 2)
                        var d = vImage_Buffer(data: UnsafeMutableRawPointer(dst), height: 1, width: vImagePixelCount(o), rowBytes: o * 4)
                        vImageConvert_Planar16FtoPlanarF(&s, &d, vImage_Flags(kvImageNoFlags))
                    } else {
                        for x in 0..<o { dst[x] = Float(src[x * view.columnStride]) }
                    }
                }
            }
        }
        return result
    }
}
#endif
