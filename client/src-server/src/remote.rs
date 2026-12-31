use axum::{
    extract::{Request, State},
    http::{header, HeaderValue, StatusCode},
    middleware::Next,
    response::Response,
};

use crate::state::AppState;

/// Cookie the phone receives after a valid `?t=` link, so assets, XHR, and the
/// WebSocket handshake are authorised without repeating the token in URLs.
pub(crate) const COOKIE: &str = "nightingale_remote";

/// The longest that browsers keep a cookie. A cookie without an age is gone
/// once the phone's browser closes, and the code had to be scanned again.
const COOKIE_MAX_AGE_SECS: u32 = 400 * 24 * 60 * 60;

/// Commands the phone surface may dispatch. Everything else in `app-api` stays
/// host-only: the desktop adapter mounts this router without `/api/cmd` for any
/// other command, and the self-hosted server rejects them outright here.
pub(crate) const REMOTE_COMMANDS: &[&str] = &[
    "load_playback_queue",
    "add_playback_queue_entry",
    "move_playback_queue_entry",
    "remove_playback_queue_entry",
    "clear_playback_queue",
    "load_songs",
    "load_profiles",
    "load_interface_language",
    "load_remote_microphones",
    "load_playback_status",
    "load_playback_progress",
    "load_playback_options",
    "request_playback_command",
    "request_playback_control",
    "request_queue_playback",
];

/// Branding the browser fetches on its own, often before the pairing cookie
/// exists (tab icon, iOS home-screen icon). They carry no data, so they stay
/// public instead of rendering the phone link iconless.
const PUBLIC_PATHS: &[&str] = &["/favicon.png", "/favicon.ico", "/apple-touch-icon.png"];

pub(crate) async fn require_token(
    State(state): State<AppState>,
    request: Request,
    next: Next,
) -> Response {
    if PUBLIC_PATHS.contains(&request.uri().path()) {
        return next.run(request).await;
    }

    let token = state.remote_token();
    let from_query = query_token(request.uri().query()).map(str::to_owned);
    // A link's own token wins: the cookie may be left over from an earlier
    // pairing, and a phone that scans a fresh QR code means the new one.
    let presented = from_query
        .as_deref()
        .or_else(|| header_token(request.headers()))
        .or_else(|| cookie_token(request.headers()));

    if token.is_empty() || !presented.is_some_and(|value| constant_time_eq(value, &token)) {
        return Response::builder()
            .status(StatusCode::UNAUTHORIZED)
            .body("remote link is not valid".into())
            .unwrap_or_default();
    }

    let mut response = next.run(request).await;

    if from_query.is_some() {
        if let Some(value) = pairing_cookie(&token) {
            response.headers_mut().append(header::SET_COOKIE, value);
        }
    }

    response
}

fn pairing_cookie(token: &str) -> Option<HeaderValue> {
    HeaderValue::from_str(&format!(
        "{COOKIE}={token}; Path=/; Max-Age={COOKIE_MAX_AGE_SECS}; HttpOnly; SameSite=Lax"
    ))
    .ok()
}

fn header_token(headers: &header::HeaderMap) -> Option<&str> {
    headers
        .get("x-nightingale-token")
        .and_then(|value| value.to_str().ok())
}

fn cookie_token(headers: &header::HeaderMap) -> Option<&str> {
    headers
        .get(header::COOKIE)
        .and_then(|value| value.to_str().ok())?
        .split(';')
        .filter_map(|pair| pair.trim().split_once('='))
        .find(|(name, _)| *name == COOKIE)
        .map(|(_, value)| value)
}

fn query_token(query: Option<&str>) -> Option<&str> {
    query?
        .split('&')
        .filter_map(|pair| pair.split_once('='))
        .find(|(name, _)| *name == "t")
        .map(|(_, value)| value)
}

fn constant_time_eq(left: &str, right: &str) -> bool {
    let (left, right) = (left.as_bytes(), right.as_bytes());
    if left.len() != right.len() {
        return false;
    }

    left.iter()
        .zip(right)
        .fold(0_u8, |acc, (a, b)| acc | (a ^ b))
        == 0
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_phone_stays_paired_after_its_browser_was_closed() {
        let cookie = pairing_cookie("abc").expect("cookie");
        let cookie = cookie.to_str().expect("text");
        assert!(cookie.starts_with("nightingale_remote=abc; "), "{cookie}");
        // Without an age the browser drops the cookie when it closes.
        let age = cookie
            .split("; ")
            .find_map(|part| part.strip_prefix("Max-Age="))
            .and_then(|age| age.parse::<u64>().ok());
        assert!(age.is_some_and(|age| age >= 30 * 24 * 60 * 60), "{cookie}");
        assert!(cookie.contains("HttpOnly") && cookie.contains("SameSite=Lax"));
    }
}
