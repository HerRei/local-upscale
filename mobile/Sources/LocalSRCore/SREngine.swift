public enum ComputeUnit: String, Codable, Sendable {
    case npu, gpu, cpu
}

/// Concrete compiled model artifact bundled in the app.
public enum ModelVariant: String, Codable, CaseIterable, Sendable {
    case photoM
    case photoS
    case photoXS
    case animeS

    public var fileName: String {
        switch self {
        case .photoM: return "localsr_m"
        case .photoS: return "localsr_s"
        case .photoXS: return "localsr_xs"
        case .animeS: return "localsr_anime"
        }
    }

    public var displayName: String {
        switch self {
        case .photoM: return "Photo M"
        case .photoS: return "Photo S"
        case .photoXS: return "Photo XS"
        case .animeS: return "Anime S"
        }
    }

    /// Tile overlap in input pixels (at least the receptive-field radius: 18 px for 8-block PULSE, 26 px for 12-block PULSE).
    public var halo: Int {
        switch self {
        case .photoM: return 28
        case .photoS, .photoXS, .animeS: return 20
        }
    }

    /// Approximate tile latency relative to Photo S on Apple Neural Engine (measured on M1 Pro: XS 0.77x, S 1.0x, M 2.82x).
    public var relativeComputeCost: Double {
        switch self {
        case .photoM: return 2.82
        case .photoS, .animeS: return 1.0
        case .photoXS: return 0.77
        }
    }
}

/// User-facing model choices in the phone UI. `best` automatically resolves to Photo M or Photo S by device speed.
public enum ModelKey: String, Codable, CaseIterable, Sendable {
    case best
    case fast
    case anime

    public static let photoModels: [ModelKey] = [.best, .fast]
    public static let specializedModels: [ModelKey] = [.anime]

    public var defaultVariant: ModelVariant {
        switch self {
        case .best: return .photoS
        case .fast: return .photoXS
        case .anime: return .animeS
        }
    }

    public func resolvedVariant(for tier: DevicePerformanceTier, preferPhotoM: Bool = false) -> ModelVariant {
        switch self {
        case .best:
            return (tier == .high || preferPhotoM) ? .photoM : .photoS
        case .fast:
            return .photoXS
        case .anime:
            return .animeS
        }
    }

    public var fileName: String {
        defaultVariant.fileName
    }

    public var halo: Int {
        defaultVariant.halo
    }

    public var isSpecialized: Bool {
        self == .anime
    }
}

public protocol SREngine {
    func load(model: ModelKey, unit: ComputeUnit) throws
    func run(tile: [Float]) throws -> [Float]
}
