//! Run settings › Speed (lane 397): Faster, Balanced (the default) and Finest.
//!
//! The engine applies a mode to what its Auto choices pick (`src/localsr/core/speed_modes.py`).
//! Balanced is the behaviour without a mode: the window leaves it out of the start input and
//! the host leaves it out of the job, so a Balanced job is byte for byte the message it was.

pub const FEATURE: &str = "speed_modes";

const MODES: [&str; 3] = ["faster", "balanced", "finest"];

/// Whether a saved or sent speed is one LocalSR knows (missing is Balanced).
pub fn is_known(mode: Option<&str>) -> bool {
    mode.is_none_or(|mode| MODES.contains(&mode))
}

/// The speed a job carries to the engine: Faster or Finest, None for Balanced.
pub fn job_mode(mode: Option<&str>) -> Option<String> {
    mode.filter(|mode| matches!(*mode, "faster" | "finest"))
        .map(str::to_owned)
}

/// Whether a device route always runs at one speed (ONNX Runtime GPU routes and NPUs),
/// mirroring `isFixedSpeedRoute` in `desktop/src/lib/speedModes.ts`.
pub fn is_fixed_speed_route(device_id: &str, capabilities: &crate::types::CapabilityInfo) -> bool {
    device_id.starts_with("directml:")
        || device_id.starts_with("openvino:")
        || device_id.starts_with("qnn:")
        || capabilities
            .devices
            .iter()
            .any(|device| device.id == device_id && device.device_type == "npu")
}

/// What Faster and Finest change on `device_id`, mirroring `speedModeEffects` in
/// `desktop/src/lib/speedModes.ts`.
pub fn effects_for_device(
    device_id: &str,
    capabilities: &crate::types::CapabilityInfo,
) -> crate::types::SpeedModeEffects {
    if device_id == "cpu" || is_fixed_speed_route(device_id, capabilities) {
        return crate::types::SpeedModeEffects {
            faster: false,
            finest: false,
        };
    }
    capabilities
        .devices
        .iter()
        .find(|device| device.id == device_id)
        .and_then(|device| device.speed_modes)
        .unwrap_or(crate::types::SpeedModeEffects {
            faster: true,
            finest: true,
        })
}

/// The speed a job carries on `device_id`: Faster or Finest only when that route supports it,
/// else None (Balanced).
pub fn job_mode_for_device(
    mode: Option<&str>,
    device_id: &str,
    capabilities: &crate::types::CapabilityInfo,
) -> Option<String> {
    let effects = effects_for_device(device_id, capabilities);
    match mode {
        Some("faster") if effects.faster => Some("faster".into()),
        Some("finest") if effects.finest => Some("finest".into()),
        _ => None,
    }
}

/// Whether the engine can run this speed (Balanced runs on every engine).
pub fn engine_runs(mode: Option<&str>, engine: Option<&crate::types::EngineInfo>) -> bool {
    job_mode(mode).is_none()
        || engine.is_some_and(|engine| engine.features.iter().any(|f| f == FEATURE))
}

/// What a job sends: the speed when the engine runs it (validated before a start), else None.
pub fn for_engine(mode: Option<&str>, engine: Option<&crate::types::EngineInfo>) -> Option<String> {
    job_mode(mode).filter(|_| engine_runs(mode, engine))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn engine(features: &[&str]) -> crate::types::EngineInfo {
        crate::types::EngineInfo {
            protocol_version: 1,
            minimum_protocol_version: 1,
            engine_id: "localsr.pytorch-spandrel".into(),
            engine_version: "0.8.0".into(),
            features: features.iter().map(|f| (*f).to_owned()).collect(),
            model_formats: Vec::new(),
            video_engines: Vec::new(),
        }
    }

    #[test]
    fn balanced_never_reaches_the_job() {
        assert_eq!(job_mode(None), None);
        assert_eq!(job_mode(Some("balanced")), None);
        assert_eq!(job_mode(Some("turbo")), None);
        assert_eq!(job_mode(Some("faster")).as_deref(), Some("faster"));
        assert_eq!(job_mode(Some("finest")).as_deref(), Some("finest"));
    }

    #[test]
    fn only_the_three_speeds_are_known() {
        assert!(is_known(None));
        for mode in ["faster", "balanced", "finest"] {
            assert!(is_known(Some(mode)));
        }
        assert!(!is_known(Some("fast")));
        assert!(!is_known(Some("")));
    }

    #[test]
    fn an_engine_without_the_feature_runs_only_balanced() {
        let old = engine(&["image"]);
        let new = engine(&["image", FEATURE]);
        assert!(engine_runs(None, Some(&old)));
        assert!(engine_runs(Some("balanced"), Some(&old)));
        assert!(!engine_runs(Some("faster"), Some(&old)));
        assert!(!engine_runs(Some("finest"), None));
        assert!(engine_runs(Some("finest"), Some(&new)));
        assert_eq!(for_engine(Some("finest"), Some(&old)), None);
        assert_eq!(for_engine(Some("balanced"), Some(&new)), None);
        assert_eq!(
            for_engine(Some("finest"), Some(&new)).as_deref(),
            Some("finest")
        );
    }
}
