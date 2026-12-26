//! Private streaming transport for macOS WKWebView and Linux WebKitGTK video.
//! No directory is served: only native-authorized files have unguessable, session-lifetime URLs.

use std::{
    collections::HashMap,
    net::TcpListener,
    path::{Path, PathBuf},
    sync::{Arc, Mutex},
};

use axum::{
    body::Body,
    extract::{Request, State},
    http::{header, HeaderValue, Method, StatusCode},
    response::{IntoResponse, Response},
    Router,
};
use tokio::sync::oneshot;
use tower_http::services::ServeFile;
use uuid::Uuid;

use crate::{error::AppResult, state::lock};

type Files = Arc<Mutex<HashMap<String, PathBuf>>>;

/// What a request handler needs: the registered files, and the `Host` value the
/// web view's own requests carry.
#[derive(Clone)]
struct Shared {
    files: Files,
    host: String,
}

pub struct MediaServer {
    origin: String,
    files: Files,
    shutdown: Option<oneshot::Sender<()>>,
}

impl MediaServer {
    pub fn start() -> AppResult<Self> {
        let listener = TcpListener::bind((std::net::Ipv4Addr::LOCALHOST, 0))?;
        listener.set_nonblocking(true)?;
        let address = listener.local_addr()?;
        let origin = format!("http://{address}");
        let files = Files::default();
        let app = Router::new().fallback(stream_file).with_state(Shared {
            files: files.clone(),
            host: address.to_string(),
        });
        let (shutdown, stopped) = oneshot::channel();
        tauri::async_runtime::spawn(async move {
            if let Ok(listener) = tokio::net::TcpListener::from_std(listener) {
                let _ = axum::serve(listener, app)
                    .with_graceful_shutdown(async {
                        let _ = stopped.await;
                    })
                    .await;
            }
        });
        Ok(Self {
            origin,
            files,
            shutdown: Some(shutdown),
        })
    }

    pub fn url_for(&self, path: &Path) -> AppResult<String> {
        let path = std::fs::canonicalize(path)?;
        if !path.is_file() {
            return Err(crate::error::AppError::Validation(
                "video file is unavailable".into(),
            ));
        }
        let mut files = lock(&self.files)?;
        // Reusing an entry also keeps repeated selection from growing the map.
        let key = files
            .iter()
            .find_map(|(key, value)| (value == &path).then(|| key.clone()))
            .unwrap_or_else(|| Uuid::new_v4().to_string());
        files.insert(key.clone(), path);
        Ok(format!("{}/{key}", self.origin))
    }

    pub fn revoke_path(&self, path: &Path) {
        let canonical = std::fs::canonicalize(path).ok().or_else(|| {
            let parent = std::fs::canonicalize(path.parent()?).ok()?;
            Some(parent.join(path.file_name()?))
        });
        if let Ok(mut files) = self.files.lock() {
            files.retain(|_, registered| {
                registered != path && canonical.as_deref() != Some(registered.as_path())
            });
        }
    }

    pub fn clear(&self) {
        if let Ok(mut files) = self.files.lock() {
            files.clear();
        }
    }
}

impl Drop for MediaServer {
    fn drop(&mut self) {
        if let Some(shutdown) = self.shutdown.take() {
            let _ = shutdown.send(());
        }
    }
}

fn allowed_origin(request: &Request) -> Result<Option<HeaderValue>, StatusCode> {
    let Some(origin) = request.headers().get(header::ORIGIN) else {
        return Ok(None);
    };
    let Ok(raw) = origin.to_str() else {
        return Err(StatusCode::FORBIDDEN);
    };
    let allowed = matches!(
        raw,
        "tauri://localhost" | "https://tauri.localhost" | "http://tauri.localhost"
    ) || (cfg!(debug_assertions)
        && matches!(raw, "http://localhost:1420" | "http://127.0.0.1:1420"));
    if !allowed {
        return Err(StatusCode::FORBIDDEN);
    }
    Ok(Some(origin.clone()))
}

fn apply_cors(response: &mut Response, origin: Option<&HeaderValue>) {
    let headers = response.headers_mut();
    headers.insert(header::VARY, HeaderValue::from_static("Origin"));
    if let Some(origin) = origin {
        headers.insert(header::ACCESS_CONTROL_ALLOW_ORIGIN, origin.clone());
        headers.insert(
            header::ACCESS_CONTROL_EXPOSE_HEADERS,
            HeaderValue::from_static("Content-Range, Accept-Ranges, Content-Length"),
        );
    }
}

async fn stream_file(State(shared): State<Shared>, request: Request) -> Response {
    let mut response = stream_file_inner(shared, request).await;
    response.headers_mut().insert(
        header::X_CONTENT_TYPE_OPTIONS,
        HeaderValue::from_static("nosniff"),
    );
    response
}

async fn stream_file_inner(shared: Shared, request: Request) -> Response {
    // A page on another site that makes the browser resolve its own name to this
    // address (DNS rebinding) still sends its own name as the host.
    let host = request
        .headers()
        .get(header::HOST)
        .and_then(|value| value.to_str().ok());
    if host != Some(shared.host.as_str()) {
        return StatusCode::MISDIRECTED_REQUEST.into_response();
    }
    let origin = match allowed_origin(&request) {
        Ok(origin) => origin,
        Err(status) => return status.into_response(),
    };
    if request.method() == Method::OPTIONS {
        let mut response = StatusCode::NO_CONTENT.into_response();
        apply_cors(&mut response, origin.as_ref());
        let headers = response.headers_mut();
        headers.insert(
            header::ACCESS_CONTROL_ALLOW_METHODS,
            HeaderValue::from_static("GET, HEAD, OPTIONS"),
        );
        headers.insert(
            header::ACCESS_CONTROL_ALLOW_HEADERS,
            HeaderValue::from_static("Range, If-Range"),
        );
        headers.insert(
            header::ACCESS_CONTROL_MAX_AGE,
            HeaderValue::from_static("600"),
        );
        return response;
    }
    if request.method() != Method::GET && request.method() != Method::HEAD {
        let mut response = StatusCode::METHOD_NOT_ALLOWED.into_response();
        apply_cors(&mut response, origin.as_ref());
        return response;
    }
    let path = shared.files.lock().ok().and_then(|files| {
        files
            .get(request.uri().path().trim_start_matches('/'))
            .cloned()
    });
    let Some(path) = path else {
        let mut response = StatusCode::NOT_FOUND.into_response();
        apply_cors(&mut response, origin.as_ref());
        return response;
    };
    // Reject a registered path subsequently replaced by a symlink to another file.
    if tokio::fs::canonicalize(&path).await.ok().as_ref() != Some(&path) {
        let mut response = StatusCode::NOT_FOUND.into_response();
        apply_cors(&mut response, origin.as_ref());
        return response;
    }
    // ServeFile implements HEAD, full responses, suffix/open/closed byte ranges,
    // and 416. Streaming uses bounded 64 KiB buffers even for multi-GB media.
    match ServeFile::new(path).try_call(request).await {
        Ok(response) => {
            let mut response = response.map(Body::new);
            response
                .headers_mut()
                .insert(header::CACHE_CONTROL, HeaderValue::from_static("no-store"));
            apply_cors(&mut response, origin.as_ref());
            response
        }
        Err(_) => {
            let mut response = StatusCode::NOT_FOUND.into_response();
            apply_cors(&mut response, origin.as_ref());
            response
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn streams_ranges_and_head_without_exposing_other_files() {
        tauri::async_runtime::block_on(async {
            let directory = tempfile::tempdir().unwrap();
            let file = directory.path().join("film ü.mp4");
            std::fs::write(&file, b"0123456789").unwrap();
            let server = MediaServer::start().unwrap();
            let url = server.url_for(&file).unwrap();
            assert_eq!(url, server.url_for(&file).unwrap());
            assert!(url.starts_with("http://127.0.0.1:"));
            let client = reqwest::Client::new();
            let response = client.get(&url).send().await.unwrap();
            assert_eq!(response.status(), 200);
            assert_eq!(response.headers()["cache-control"], "no-store");
            assert_eq!(response.bytes().await.unwrap().as_ref(), b"0123456789");
            for (range, expected, content_range) in [
                ("bytes=3-5", "345", "bytes 3-5/10"),
                ("bytes=7-", "789", "bytes 7-9/10"),
                ("bytes=-2", "89", "bytes 8-9/10"),
            ] {
                let response = client
                    .get(&url)
                    .header("Range", range)
                    .send()
                    .await
                    .unwrap();
                assert_eq!(response.status(), 206);
                assert_eq!(response.headers()["content-range"], content_range);
                assert_eq!(response.text().await.unwrap(), expected);
            }
            let response = client.head(&url).send().await.unwrap();
            assert_eq!(response.headers()["content-length"], "10");
            assert!(response.bytes().await.unwrap().is_empty());
            assert_eq!(
                client
                    .get(&url)
                    .header("Range", "bytes=100-")
                    .send()
                    .await
                    .unwrap()
                    .status(),
                416
            );
            assert_eq!(client.post(&url).send().await.unwrap().status(), 405);
            assert_eq!(
                client
                    .get(format!("{}/film.mp4", server.origin))
                    .send()
                    .await
                    .unwrap()
                    .status(),
                404
            );
            std::fs::remove_file(file).unwrap();
            assert_eq!(client.get(&url).send().await.unwrap().status(), 404);
        });
    }

    #[test]
    fn answers_only_requests_that_name_its_own_address() {
        tauri::async_runtime::block_on(async {
            let directory = tempfile::tempdir().unwrap();
            let file = directory.path().join("film.mp4");
            std::fs::write(&file, b"0123456789").unwrap();
            let server = MediaServer::start().unwrap();
            let url = server.url_for(&file).unwrap();
            let client = reqwest::Client::new();
            for host in ["evil.example", "evil.example:80", "127.0.0.1", ""] {
                let response = client.get(&url).header("Host", host).send().await.unwrap();
                assert_ne!(response.status(), 200, "{host:?}");
                assert_ne!(response.status(), 206, "{host:?}");
            }
            assert_eq!(client.get(&url).send().await.unwrap().status(), 200);
        });
    }

    #[test]
    #[cfg(unix)]
    fn reads_the_end_of_a_large_sparse_video_and_closes_its_listener() {
        tauri::async_runtime::block_on(async {
            use crate::test_sparse::SparseLen;
            use std::io::{Seek, Write};
            let directory = tempfile::tempdir().unwrap();
            let path = directory.path().join("large.mp4");
            let mut file = std::fs::File::create(&path).unwrap();
            file.set_sparse_len(5 * 1024 * 1024 * 1024).unwrap();
            file.seek(std::io::SeekFrom::End(-4)).unwrap();
            file.write_all(b"last").unwrap();
            drop(file);
            let server = MediaServer::start().unwrap();
            let url = server.url_for(&path).unwrap();
            let client = reqwest::Client::new();
            let response = client
                .get(&url)
                .header("Range", "bytes=-4")
                .send()
                .await
                .unwrap();
            assert_eq!(response.status(), 206);
            assert_eq!(response.text().await.unwrap(), "last");
            drop(server);
            for _ in 0..100 {
                if client.get(&url).send().await.is_err() {
                    return;
                }
                tokio::time::sleep(std::time::Duration::from_millis(10)).await;
            }
            panic!("media listener remained open after disposal");
        });
    }

    #[test]
    fn cors_allows_tauri_origins_handles_preflight_and_rejects_foreign_origins() {
        tauri::async_runtime::block_on(async {
            let directory = tempfile::tempdir().unwrap();
            let file = directory.path().join("clip.mp4");
            std::fs::write(&file, b"0123456789").unwrap();
            let server = MediaServer::start().unwrap();
            let url = server.url_for(&file).unwrap();
            let client = reqwest::Client::new();

            let preflight = client
                .request(reqwest::Method::OPTIONS, &url)
                .header("Origin", "tauri://localhost")
                .header("Access-Control-Request-Method", "GET")
                .header("Access-Control-Request-Headers", "Range")
                .send()
                .await
                .unwrap();
            assert_eq!(preflight.status(), 204);
            assert_eq!(
                preflight.headers()["access-control-allow-origin"],
                "tauri://localhost"
            );
            assert_eq!(preflight.headers()["vary"], "Origin");
            assert!(preflight.headers()["access-control-allow-methods"]
                .to_str()
                .unwrap()
                .contains("GET"));
            assert!(preflight.headers()["access-control-allow-headers"]
                .to_str()
                .unwrap()
                .contains("Range"));

            let range_resp = client
                .get(&url)
                .header("Origin", "tauri://localhost")
                .header("Range", "bytes=0-3")
                .send()
                .await
                .unwrap();
            assert_eq!(range_resp.status(), 206);
            assert_eq!(
                range_resp.headers()["access-control-allow-origin"],
                "tauri://localhost"
            );
            assert_eq!(range_resp.headers()["vary"], "Origin");
            assert!(range_resp.headers()["access-control-expose-headers"]
                .to_str()
                .unwrap()
                .contains("Content-Range"));
            assert_eq!(range_resp.text().await.unwrap(), "0123");

            let no_origin = client.get(&url).send().await.unwrap();
            assert_eq!(no_origin.status(), 200);
            assert_eq!(no_origin.headers()["vary"], "Origin");
            assert!(!no_origin
                .headers()
                .contains_key("access-control-allow-origin"));

            let bad_get = client
                .get(&url)
                .header("Origin", "https://evil.example")
                .send()
                .await
                .unwrap();
            assert_eq!(bad_get.status(), 403);

            let bad_preflight = client
                .request(reqwest::Method::OPTIONS, &url)
                .header("Origin", "https://evil.example")
                .send()
                .await
                .unwrap();
            assert_eq!(bad_preflight.status(), 403);
        });
    }

    #[test]
    fn responses_carry_nosniff_header() {
        tauri::async_runtime::block_on(async {
            let directory = tempfile::tempdir().unwrap();
            let file_a = directory.path().join("clip-a.mp4");
            let file_b = directory.path().join("clip-b.mp4");
            std::fs::write(&file_a, b"0123456789").unwrap();
            std::fs::write(&file_b, b"abcdefghij").unwrap();
            let server = MediaServer::start().unwrap();
            let url_a = server.url_for(&file_a).unwrap();
            let url_b = server.url_for(&file_b).unwrap();
            let client = reqwest::Client::new();
            let ok = client.get(&url_a).send().await.unwrap();
            assert_eq!(ok.status(), 200);
            assert_eq!(
                ok.headers()
                    .get("x-content-type-options")
                    .and_then(|v| v.to_str().ok()),
                Some("nosniff")
            );

            // Revoking one path makes its URL return 404 while leaving other files intact.
            server.revoke_path(&file_a);
            let revoked = client.get(&url_a).send().await.unwrap();
            assert_eq!(revoked.status(), 404);
            assert_eq!(
                revoked
                    .headers()
                    .get("x-content-type-options")
                    .and_then(|v| v.to_str().ok()),
                Some("nosniff")
            );
            assert_eq!(client.get(&url_b).send().await.unwrap().status(), 200);

            // Re-authorizing the revoked file issues a fresh UUID URL.
            let fresh_url_a = server.url_for(&file_a).unwrap();
            assert_ne!(fresh_url_a, url_a);
            assert_eq!(client.get(&fresh_url_a).send().await.unwrap().status(), 200);

            // Clearing revokes every registered URL.
            server.clear();
            assert_eq!(client.get(&fresh_url_a).send().await.unwrap().status(), 404);
            assert_eq!(client.get(&url_b).send().await.unwrap().status(), 404);
        });
    }
}
