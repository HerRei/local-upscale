use thiserror::Error;

pub type AppResult<T> = Result<T, AppError>;

fn format_coded_error(value: &serde_json::Value) -> String {
    if let Some(detail) = value.get("detail").and_then(serde_json::Value::as_str) {
        return detail.to_owned();
    }
    value.to_string()
}

#[derive(Debug, Error)]
pub enum AppError {
    #[error("{0}")]
    Config(String),
    #[error("{0}")]
    Validation(String),
    #[error("{0}")]
    Worker(String),
    #[error("{0}")]
    Download(String),
    #[error("{}", format_coded_error(.0))]
    Coded(serde_json::Value),
    #[error("I/O error: {0}")]
    Io(#[from] std::io::Error),
    #[error("database error: {0}")]
    Database(#[from] rusqlite::Error),
    #[error("invalid JSON: {0}")]
    Json(#[from] serde_json::Error),
    #[error("network error: {0}")]
    Network(#[from] reqwest::Error),
}

impl AppError {
    /// Structured backend error translated in the frontend by `code`, keeping the raw English
    /// `detail` for `Display`, logs, and `Copy details`.
    pub fn coded(code: &str, detail: impl Into<String>) -> Self {
        Self::Coded(serde_json::json!({
            "code": code,
            "detail": detail.into(),
        }))
    }

    /// Parameterized structured backend error translated in the frontend by `code` + `params`.
    pub fn coded_with(code: &str, params: serde_json::Value, detail: impl Into<String>) -> Self {
        Self::Coded(serde_json::json!({
            "code": code,
            "params": params,
            "detail": detail.into(),
        }))
    }
}

impl serde::Serialize for AppError {
    fn serialize<S>(&self, serializer: S) -> Result<S::Ok, S::Error>
    where
        S: serde::Serializer,
    {
        match self {
            Self::Coded(value) => value.serialize(serializer),
            _ => serializer.serialize_str(&self.to_string()),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn coded_error_displays_detail_and_serializes_structured_payload() {
        let simple = AppError::coded(
            "errors.host.updateInstalling",
            "An update is being installed",
        );
        assert_eq!(simple.to_string(), "An update is being installed");
        assert_eq!(
            serde_json::to_value(&simple).unwrap(),
            serde_json::json!({
                "code": "errors.host.updateInstalling",
                "detail": "An update is being installed",
            })
        );

        let with_params = AppError::coded_with(
            "errors.host.modelNotInstalled",
            serde_json::json!({ "name": "SPAN" }),
            "SPAN is not installed.",
        );
        assert_eq!(with_params.to_string(), "SPAN is not installed.");
        assert_eq!(
            serde_json::to_value(&with_params).unwrap(),
            serde_json::json!({
                "code": "errors.host.modelNotInstalled",
                "params": { "name": "SPAN" },
                "detail": "SPAN is not installed.",
            })
        );
    }
}
