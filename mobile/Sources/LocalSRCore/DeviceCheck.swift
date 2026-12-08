public struct DeviceMeasurement {
    public var loadMs: Double
    public var tileMs: Double
    public var psnrVsCPU: Double
    public var psnrDownsampleVsInput: Double
    public var hasNaN: Bool
    public var isConstant: Bool
    public var placementAllNPU: Bool
    public var timedOut: Bool

    public init(loadMs: Double, tileMs: Double, psnrVsCPU: Double, psnrDownsampleVsInput: Double, hasNaN: Bool = false, isConstant: Bool = false, placementAllNPU: Bool = true, timedOut: Bool = false) {
        self.loadMs = loadMs
        self.tileMs = tileMs
        self.psnrVsCPU = psnrVsCPU
        self.psnrDownsampleVsInput = psnrDownsampleVsInput
        self.hasNaN = hasNaN
        self.isConstant = isConstant
        self.placementAllNPU = placementAllNPU
        self.timedOut = timedOut
    }
}

public struct DeviceVerdict: Codable, Sendable {
    public let unit: ComputeUnit
    public let reason: String
    public let tileMs: Double?
    public let variant: ModelVariant?
    public init(unit: ComputeUnit, reason: String, tileMs: Double? = nil, variant: ModelVariant? = nil) {
        self.unit = unit
        self.reason = reason
        self.tileMs = tileMs
        self.variant = variant
    }

    public func withVariant(_ variant: ModelVariant) -> DeviceVerdict {
        DeviceVerdict(unit: unit, reason: reason, tileMs: tileMs, variant: variant)
    }
}

/// Device performance tier used to decide whether Best runs Photo M or Photo S.
public enum DevicePerformanceTier: String, Codable, CaseIterable, Sendable {
    case high
    case standard
    case compact

    /// Classifies the device from a measured probe run by normalizing its tile time to a Photo S equivalent.
    public static func classify(unit: ComputeUnit, tileMs: Double, variant: ModelVariant) -> DevicePerformanceTier {
        if unit == .cpu || !tileMs.isFinite || tileMs <= 0.0 {
            return .compact
        }
        let photoSEquivalentMs = tileMs / variant.relativeComputeCost
        if photoSEquivalentMs <= 35.0 {
            return .high
        }
        if photoSEquivalentMs <= 100.0 {
            return .standard
        }
        return .compact
    }

    /// Decides whether Best should use Photo M or Photo S from measured verdicts.
    public static func chooseBestVariant(photoS: DeviceVerdict?, photoM: DeviceVerdict?, preferPhotoM: Bool = false) -> ModelVariant {
        if preferPhotoM {
            return .photoM
        }
        if let m = photoM, let ms = m.tileMs, classify(unit: m.unit, tileMs: ms, variant: .photoM) == .high {
            return .photoM
        }
        if let s = photoS, let ms = s.tileMs, classify(unit: s.unit, tileMs: ms, variant: .photoS) == .high {
            if let m = photoM, m.unit == .cpu {
                return .photoS
            }
            return .photoM
        }
        return .photoS
    }

    /// Conservative pre-probe estimate from an Apple hardware identifier (e.g. `iPhone18,1`) and RAM size.
    /// Replaced automatically once any model runs its live device check.
    public static func estimateFromAppleModel(_ identifier: String, physicalMemoryBytes: Int64) -> DevicePerformanceTier {
        if identifier.hasPrefix("simulator-") {
            return .compact
        }
        if identifier.hasPrefix("Mac") {
            return .high
        }
        if identifier.hasPrefix("iPhone") {
            if let major = majorNumber(after: "iPhone", in: identifier) {
                if major >= 14 { return .high }     // iPhone 13 (A15) and newer
                if major == 13 { return .standard } // iPhone 12 (A14)
                return .compact                     // iPhone 11 / SE 2 (A13)
            }
        }
        if identifier.hasPrefix("iPad") {
            if let major = majorNumber(after: "iPad", in: identifier) {
                if major >= 13 { return .high }
                if major >= 11 { return .standard }
                return .compact
            }
        }
        let sixGB: Int64 = 5_500_000_000
        return physicalMemoryBytes >= sixGB ? .standard : .compact
    }

    private static func majorNumber(after prefix: String, in text: String) -> Int? {
        let rest = String(text.dropFirst(prefix.count))
        let parts = rest.components(separatedBy: ",")
        guard let first = parts.first else { return nil }
        return Int(first)
    }

    public var bestVariant: ModelVariant {
        self == .high ? .photoM : .photoS
    }
}

public enum DeviceCheck {
    public static func passes(_ m: DeviceMeasurement?) -> Bool {
        guard let m = m else { return false }
        return !m.timedOut && !m.hasNaN && !m.isConstant && m.psnrVsCPU >= 45 && m.psnrDownsampleVsInput >= 26 && m.tileMs > 0 && m.tileMs.isFinite
    }
    public static func decide(cpu: DeviceMeasurement?, gpu: DeviceMeasurement?, npu: DeviceMeasurement?) -> DeviceVerdict? {
        let gpuPass = passes(gpu)
        let npuName = ComputeUnit.npu.platformDisplayName
        if let n = npu {
            if n.timedOut || n.loadMs > 15000 {
                if gpuPass, let g = gpu { return DeviceVerdict(unit: .gpu, reason: "The \(npuName) took too long to load; using the GPU for now and trying again later.", tileMs: g.tileMs) }
                if passes(cpu), let c = cpu { return DeviceVerdict(unit: .cpu, reason: "The \(npuName) took too long to load and the GPU failed the check; using the CPU for now.", tileMs: c.tileMs) }
                return nil
            }
            if n.placementAllNPU && passes(n) {
                if let g = gpu, gpuPass && n.tileMs >= 1.3 * g.tileMs {
                    return DeviceVerdict(unit: .gpu, reason: "The GPU passed the check and is at least 1.3 times faster than the \(npuName) here.", tileMs: g.tileMs)
                }
                return DeviceVerdict(unit: .npu, reason: "Runs entirely on the \(npuName), and its results passed the check.", tileMs: n.tileMs)
            }
        }
        if gpuPass, let g = gpu { return DeviceVerdict(unit: .gpu, reason: "The \(npuName) isn't available or failed the check; the GPU passed.", tileMs: g.tileMs) }
        if passes(cpu), let c = cpu { return DeviceVerdict(unit: .cpu, reason: "The \(npuName) and the GPU aren't available or failed the check; using the CPU.", tileMs: c.tileMs) }
        return nil
    }
    public static func cacheKey(deviceModel: String, osVersion: String, appBuild: String, modelKey: ModelKey) -> String {
        return "\(deviceModel.count):\(deviceModel)\(osVersion.count):\(osVersion)\(appBuild.count):\(appBuild)\(modelKey.rawValue.count):\(modelKey.rawValue)"
    }
    public static func cacheKey(deviceModel: String, osVersion: String, appBuild: String, variant: ModelVariant) -> String {
        return "\(deviceModel.count):\(deviceModel)\(osVersion.count):\(osVersion)\(appBuild.count):\(appBuild)\(variant.rawValue.count):\(variant.rawValue)"
    }
}
