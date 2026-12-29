use std::io::Write;
use std::net::IpAddr;
use std::process::{Command, Stdio};
use tauri::{ipc::InvokeResponseBody, utils::acl::{Number, Value}, Manager, Url, WebviewWindow};

use super::docling::{clear_workspace_account, evidence_command, restore_workspace_account, workspace_account_revision};

const ACCOUNT_ORIGIN: &str = "https://lawverify.zhijing.fun";

fn service_origin(address: &str) -> Option<String> {
    let url = Url::parse(address.trim()).ok()?;
    let host = url.host_str()?;
    let loopback = host.trim_matches(['[', ']']).parse::<IpAddr>().is_ok_and(|ip| ip.is_loopback());
    if (url.scheme() != "https" && !(url.scheme() == "http" && loopback)) ||
        !url.username().is_empty() || url.password().is_some() || url.path() != "/" ||
        url.query().is_some() || url.fragment().is_some() {
        return None;
    }
    Some(url.origin().ascii_serialization())
}

fn matching_gateway(account: &str, configured: &str) -> Option<String> {
    let account = service_origin(if account.trim().is_empty() { ACCOUNT_ORIGIN } else { account })?;
    if configured.trim().is_empty() || service_origin(configured).as_deref() == Some(account.as_str()) {
        return Some(account);
    }
    None
}

pub(super) fn workspace_gateway() -> Option<String> {
    let account = std::env::var("LAWVERIFY_ACCOUNT_URL").unwrap_or_default();
    let configured = std::env::var("LAWVERIFY_CLOUD_URL").unwrap_or_default();
    matching_gateway(&account, &configured)
}

fn field<'a>(value: &'a Value, key: &str) -> Option<&'a Value> {
    let Value::Map(fields) = value else { return None; };
    fields.get(key)
}

fn text<'a>(value: &'a Value, key: &str) -> Option<&'a str> {
    let Value::String(value) = field(value, key)? else { return None; };
    Some(value)
}

enum AccountAction {
    SignIn,
    Profile(String),
    Logout(String),
    Other,
}

impl AccountAction {
    fn parse(payload: &str) -> Self {
        let Ok(request) = InvokeResponseBody::Json(payload.to_owned()).deserialize::<Value>() else {
            return Self::Other;
        };
        match text(&request, "action") {
            Some("login" | "register" | "phone/login" | "phone/register" | "resume") => Self::SignIn,
            Some("profile") => text(&request, "token").map_or(Self::Other, |token| Self::Profile(token.to_owned())),
            Some("logout") => text(&request, "token").map_or(Self::Other, |token| Self::Logout(token.to_owned())),
            _ => Self::Other,
        }
    }

    fn observe(&self, app: &tauri::AppHandle, revision: u64, reply: &str) {
        if !matches!(self, Self::SignIn | Self::Profile(_)) {
            return;
        }
        let Ok(reply) = InvokeResponseBody::Json(reply.to_owned()).deserialize::<Value>() else { return; };
        if let (Self::Profile(token), Some(Value::Number(Number::Int(401)))) = (self, field(&reply, "status")) {
            clear_workspace_account(app, Some(revision), token);
            return;
        }
        if !matches!(field(&reply, "status"), Some(Value::Number(Number::Int(200..=299)))) {
            return;
        }
        let Some(envelope) = field(&reply, "envelope") else { return; };
        if field(envelope, "success") != Some(&Value::Bool(true)) {
            return;
        }
        let Some(profile) = field(envelope, "data") else { return; };
        if field(profile, "user").and_then(|user| text(user, "email").zip(text(user, "name"))).is_none() ||
            field(profile, "organization").and_then(|organization| text(organization, "name")).is_none() {
            return;
        }
        let token = match self {
            Self::SignIn => text(profile, "token"),
            Self::Profile(token) => Some(token.as_str()),
            _ => None,
        };
        if let Some(token) = token.filter(|token| !token.is_empty() && token.bytes().all(|byte| byte.is_ascii_graphic())) {
            restore_workspace_account(app, revision, token, matches!(self, Self::SignIn));
        }
    }
}

#[tauri::command]
pub async fn account_request(window: WebviewWindow, payload: String) -> Result<String, String> {
    if window.label() != "main" || payload.len() > 16 * 1024 {
        return Err("无效的平台账号请求。".into());
    }
    let mut command = evidence_command(window.app_handle())?;
    let app = window.app_handle().clone();
    tauri::async_runtime::spawn_blocking(move || {
        let action = AccountAction::parse(&payload);
        let revision = workspace_account_revision(&app);
        if let AccountAction::Logout(token) = &action {
            clear_workspace_account(&app, None, token);
        }
        command.arg("account").stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::piped());
        let mut child = command.spawn().map_err(|_| "无法启动账号服务组件，请检查本机配置。")?;
        // 凭据走匿名管道，关闭输入后子进程才读取完整请求。
        let sent = child.stdin.take().expect("piped stdin").write_all(payload.as_bytes());
        let reply = child.wait_with_output().map_err(|_| "无法读取账号服务回执。")?;
        if !reply.status.success() {
            let message = String::from_utf8_lossy(&reply.stderr);
            return Err(message.trim().to_owned());
        }
        sent.map_err(|_| "无法提交平台账号请求。")?;
        let reply = String::from_utf8(reply.stdout).map_err(|_| "平台账号服务回执无效。")?;
        if let Some(revision) = revision {
            action.observe(&app, revision, &reply);
        }
        Ok(reply)
    }).await.map_err(|_| "平台账号请求中断。")?
}

#[cfg(test)]
mod tests {
    use super::{matching_gateway, service_origin};

    #[test]
    fn workspace_gateway_uses_only_an_account_server_origin() {
        assert_eq!(service_origin(" https://example.test:443/ "), Some("https://example.test".into()));
        assert_eq!(service_origin("http://127.0.0.1:8788"), Some("http://127.0.0.1:8788".into()));
        for invalid in ["https://example.test/docs", "https://example.test?other=1", "https://user@example.test", "http://example.test"] {
            assert_eq!(service_origin(invalid), None);
        }
        assert_eq!(matching_gateway("https://example.test", ""), Some("https://example.test".into()));
        assert_eq!(matching_gateway("https://example.test", "https://example.test:443/"), Some("https://example.test".into()));
        assert_eq!(matching_gateway("https://example.test", "https://different.example"), None);
    }
}

#[tauri::command]
pub fn open_account_website(window: WebviewWindow, page: &str) -> Result<(), String> {
    if window.label() != "main" {
        return Err("只能在 LawVerify 主窗口打开账号网页。".into());
    }
    let url = match page {
        "home" => "https://lawverify.zhijing.fun/",
        "register" => "https://lawverify.zhijing.fun/register",
        "account" => "https://lawverify.zhijing.fun/console",
        "download" => "https://lawverify.zhijing.fun/download",
        _ => return Err("无效的账号网页。".into()),
    };
    open_browser(url)
}

fn legal_source_url(raw: &str) -> Option<Url> {
    if !raw.starts_with("https://") || raw.contains('\\') ||
        raw.chars().any(|c| c.is_control() || c.is_whitespace()) {
        return None;
    }
    let url = Url::parse(raw).ok()?;
    let host = url.host_str()?;
    if !url.username().is_empty() || url.password().is_some() || url.port().is_some() ||
        !host.contains('.') || host.parse::<IpAddr>().is_ok() || host.ends_with(".localhost") {
        return None;
    }
    Some(url)
}

#[tauri::command]
pub fn open_legal_source(window: WebviewWindow, url: &str) -> Result<(), String> {
    if window.label() != "main" {
        return Err("只能在 LawVerify 主窗口打开法源。".into());
    }
    let source = legal_source_url(url).ok_or("无效的法源网址。")?;
    open_browser(source.as_str())
}

fn open_browser(url: &str) -> Result<(), String> {
    #[cfg(windows)]
    let mut command = {
        use std::os::windows::process::CommandExt;
        let mut command = Command::new("rundll32.exe");
        command.arg("url.dll,FileProtocolHandler").creation_flags(0x08000000);
        command
    };
    #[cfg(target_os = "macos")]
    let mut command = Command::new("/usr/bin/open");
    #[cfg(all(not(windows), not(target_os = "macos")))]
    let mut command = Command::new("xdg-open");
    command.arg(url).spawn().map_err(|_| "无法打开系统浏览器。".to_owned())?;
    Ok(())
}

#[test]
fn legal_source_keeps_path_and_rejects_unsafe_targets() {
    let url = "https://www.pkulaw.com/pfnl/case.html?view=full&lang=zh#reason";
    assert_eq!(legal_source_url(url).unwrap().as_str(), url);
    for invalid in ["javascript:alert(1)", "file:///a", "http://example.org/", "//example.org/",
        "https://user@example.org/", "https://127.0.0.1/", "https://example.org/\n", "https://example.org\\a"] {
        assert!(legal_source_url(invalid).is_none(), "{invalid}");
    }
}
