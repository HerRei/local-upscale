//! Versioned rules from the guide's paired measurements.
use super::*;

const JSON: &str = include_str!("../../resources/autopilot-rules.json");

#[derive(Deserialize)]
pub(super) struct Rules {
    version: String,
    rules: Vec<Rule>,
}

#[derive(Deserialize)]
struct Rule {
    live: bool,
    #[serde(flatten)]
    rule: RuleKind,
    #[serde(rename = "evidence")]
    _evidence: Evidence,
}

#[derive(Deserialize)]
struct Evidence {
    #[serde(rename = "n")]
    _n: u32,
    #[serde(rename = "kinds")]
    _kinds: Option<u32>,
    #[serde(rename = "medians")]
    _medians: BTreeMap<String, f64>,
    #[serde(rename = "source")]
    _source: String,
}

#[derive(Deserialize)]
#[serde(tag = "id", rename_all = "snake_case")]
enum RuleKind {
    ScaleGuard {
        trigger: ScaleTrigger,
        action: ScaleAction,
    },
    BlurNeedsNoNoise {
        trigger: BlurTrigger,
        action: BlurAction,
    },
    NoiseStrength {
        trigger: FindingTrigger,
        action: StrengthAction,
    },
    JpegStrength {
        trigger: FindingTrigger,
        action: StrengthAction,
    },
    ColourBwOnly {
        trigger: ColourTrigger,
        action: SuggestAction,
    },
    LowlightStrength {
        trigger: FindingTrigger,
        action: StrengthAction,
    },
    TextUpscalerPolicy {
        trigger: TextTrigger,
        action: StrengthAction,
    },
    NoDehaloFromHalos {
        trigger: FindingTrigger,
        action: SuggestAction,
    },
    StabiliseLevels {
        trigger: ShakeTrigger,
        action: ShakeAction,
    },
    TemporalDenoiseOnNoise {
        trigger: NoiseTrigger,
        action: NoiseAction,
    },
    LowlightNotUi {
        trigger: ContentTrigger,
        action: SuggestAction,
    },
    UpscalerDamagedSwinir {
        #[serde(rename = "trigger")]
        _trigger: DamagedTrigger,
        #[serde(rename = "action")]
        _action: ModelAction,
    },
}

#[derive(Deserialize)]
struct ScaleTrigger {
    upscale_reason: String,
    long_side_below: u32,
}
#[derive(Deserialize)]
struct ScaleAction {
    scale: u32,
}
#[derive(Deserialize)]
struct BlurTrigger {
    blur_levels: Vec<String>,
    noise_level: String,
    deblur_kind: String,
    deblur_levels: Vec<String>,
}
#[derive(Deserialize)]
struct BlurAction {
    strength: f64,
    soft_step: String,
    soft_strength: f64,
}

#[derive(Clone, Copy, Debug, PartialEq)]
pub(super) enum BlurDecision {
    None,
    Deblur(f64),
    Sharpen(f64),
}
#[derive(Deserialize)]
struct FindingTrigger {
    finding: String,
}
#[derive(Deserialize)]
struct StrengthAction {
    strength: f64,
}
#[derive(Deserialize)]
struct ColourTrigger {
    finding: String,
    allowed_tones: Vec<String>,
}
#[derive(Deserialize)]
struct TextTrigger {
    finding: String,
    exclude_details: Vec<String>,
}
#[derive(Deserialize)]
struct SuggestAction {
    suggest: bool,
}
#[derive(Deserialize)]
struct ShakeTrigger {
    finding: String,
    exclude_content: Vec<String>,
}
#[derive(Deserialize)]
struct ShakeAction {
    light_from: f64,
    medium_from: f64,
    strong_from: f64,
}
#[derive(Deserialize)]
struct NoiseTrigger {
    noise_level: String,
    blockiness_level_to_exclude: String,
}
#[derive(Deserialize)]
struct NoiseAction {
    strength: u32,
}
#[derive(Deserialize)]
struct ContentTrigger {
    content: Vec<String>,
}
#[derive(Deserialize)]
struct DamagedTrigger {
    #[serde(rename = "fix_fired")]
    _fix_fired: bool,
}
#[derive(Deserialize)]
struct ModelAction {
    #[serde(rename = "model_id")]
    _model_id: String,
}

pub(super) fn bundled() -> &'static Rules {
    static RULES: LazyLock<Rules> = LazyLock::new(|| {
        serde_json::from_str(JSON).expect("bundled autopilot-rules.json must be valid")
    });
    &RULES
}

impl Rules {
    pub(super) fn version(&self) -> &str {
        &self.version
    }

    fn live(&self) -> impl Iterator<Item = &RuleKind> {
        self.rules
            .iter()
            .filter(|row| row.live)
            .map(|row| &row.rule)
    }

    pub(super) fn scale(&self, found: &AutopilotFinding, side: u32, scale: u32) -> u32 {
        self.live()
            .find_map(|rule| match rule {
                RuleKind::ScaleGuard { trigger, action }
                    if scale == 2
                        && found.evidence.get("reason").and_then(Value::as_str)
                            == Some(&trigger.upscale_reason)
                        && side < trigger.long_side_below =>
                {
                    Some(action.scale)
                }
                _ => None,
            })
            .unwrap_or(scale)
    }

    pub(super) fn blur_decision(&self, blur: &str, kind: &str, noise: &str) -> BlurDecision {
        for rule in self.live() {
            if let RuleKind::BlurNeedsNoNoise { trigger, action } = rule {
                if !trigger.blur_levels.iter().any(|level| level == blur)
                    || trigger.noise_level != noise
                {
                    return BlurDecision::None;
                }
                if kind == trigger.deblur_kind
                    && trigger.deblur_levels.iter().any(|level| level == blur)
                {
                    return BlurDecision::Deblur(action.strength);
                }
                if action.soft_step == "sharpen" {
                    return BlurDecision::Sharpen(action.soft_strength);
                }
                return BlurDecision::None;
            }
        }
        BlurDecision::Deblur(if blur == "strong" { 1.0 } else { 0.7 })
    }

    pub(super) fn noise_strength(&self) -> Option<f64> {
        self.live().find_map(|rule| match rule {
            RuleKind::NoiseStrength { trigger, action } if trigger.finding == "noise" => {
                Some(action.strength)
            }
            _ => None,
        })
    }

    pub(super) fn jpeg_strength(&self) -> Option<f64> {
        self.live().find_map(|rule| match rule {
            RuleKind::JpegStrength { trigger, action } if trigger.finding == "jpeg" => {
                Some(action.strength)
            }
            _ => None,
        })
    }

    pub(super) fn offers_colour(&self, monochrome: bool, tone: &str) -> bool {
        if !monochrome {
            return false;
        }
        for rule in self.live() {
            if let RuleKind::ColourBwOnly { trigger, action } = rule {
                if trigger.finding == "monochrome" {
                    return action.suggest && trigger.allowed_tones.iter().any(|t| t == tone);
                }
            }
        }
        true
    }

    pub(super) fn lowlight_strength(&self, level: &str) -> f64 {
        self.live()
            .find_map(|rule| match rule {
                RuleKind::LowlightStrength { trigger, action } if trigger.finding == "lowlight" => {
                    Some(action.strength)
                }
                _ => None,
            })
            .unwrap_or(if level == "strong" { 0.7 } else { 0.5 })
    }

    pub(super) fn text_strength(&self, upscaler_detail: &str) -> Option<f64> {
        for rule in self.live() {
            if let RuleKind::TextUpscalerPolicy { trigger, action } = rule {
                if trigger.finding == "text" {
                    return (!trigger
                        .exclude_details
                        .iter()
                        .any(|detail| detail == upscaler_detail))
                    .then_some(action.strength);
                }
            }
        }
        Some(1.0)
    }

    pub(super) fn suggests_dehalo(&self, finding: &str) -> bool {
        !self.live().any(|rule| {
            matches!(
                rule, RuleKind::NoDehaloFromHalos { trigger, action }
                    if trigger.finding == finding && !action.suggest
            )
        })
    }

    pub(super) fn suggests_lowlight(&self, content: &str, subkind: &str) -> bool {
        !self.live().any(|rule| {
            matches!(
                rule, RuleKind::LowlightNotUi { trigger, action } if !action.suggest
                    && trigger.content.iter().any(|kind| kind == content || kind == subkind)
            )
        })
    }

    pub(super) fn stabilise<'a>(
        &self,
        found: &'a AutopilotFinding,
        content: &str,
    ) -> Option<&'a str> {
        for rule in self.live() {
            if let RuleKind::StabiliseLevels { trigger, action } = rule {
                if trigger.finding != found.defect
                    || trigger.exclude_content.iter().any(|kind| kind == content)
                {
                    return None;
                }
                let ratio = found.evidence.get("jitter_ratio")?.as_f64()?;
                return if ratio >= action.strong_from {
                    Some("strong")
                } else if ratio >= action.medium_from {
                    Some("medium")
                } else if ratio >= action.light_from {
                    Some("light")
                } else {
                    None
                };
            }
        }
        Some(
            found
                .evidence
                .get("smoothing")
                .and_then(Value::as_str)
                .unwrap_or("medium"),
        )
    }

    pub(super) fn temporal_denoise(&self, noise: &str, blockiness: &str) -> Option<u32> {
        self.live().find_map(|rule| match rule {
            RuleKind::TemporalDenoiseOnNoise { trigger, action }
                if noise == trigger.noise_level
                    && blockiness != trigger.blockiness_level_to_exclude =>
            {
                Some(action.strength)
            }
            _ => None,
        })
    }
}
