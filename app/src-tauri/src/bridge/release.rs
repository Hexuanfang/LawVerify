use std::process::Stdio;
use tauri::{ipc::InvokeResponseBody, Manager, PackageInfo, WebviewWindow};

use super::docling::evidence_command;

fn newer_release(installed: &PackageInfo, latest: Option<String>) -> Option<String> {
    latest.filter(|value| value.parse().is_ok_and(|version| {
        installed.version.cmp_precedence(&version).is_lt() && version.pre.is_empty() && version.build.is_empty()
    }))
}

#[tauri::command]
pub fn current_app_version(window: WebviewWindow) -> Result<String, String> {
    if window.label() != "main" {
        return Err("只能在 LawVerify 主窗口读取应用版本。".into());
    }
    Ok(window.app_handle().package_info().version.to_string())
}

#[tauri::command]
pub async fn check_system_update(window: WebviewWindow) -> Result<Option<String>, String> {
    if window.label() != "main" {
        return Err("只能在 LawVerify 主窗口查询系统更新。".into());
    }
    let platform = match std::env::consts::OS {
        "windows" => "win32",
        "macos" => "darwin",
        _ => return Ok(None),
    };
    let arch = match std::env::consts::ARCH {
        "x86_64" => "x64",
        "aarch64" if platform == "darwin" => "arm64",
        _ => return Ok(None),
    };
    let installed = window.app_handle().package_info().clone();
    let mut command = evidence_command(window.app_handle())?;
    tauri::async_runtime::spawn_blocking(move || {
        let output = command.args(["check-release", platform, arch])
            .stdin(Stdio::null()).output().map_err(|_| "无法启动更新查询组件。")?;
        if !output.status.success() {
            return Err("暂时无法查询系统更新。".into());
        }
        let raw = String::from_utf8(output.stdout).map_err(|_| "系统更新回执无效。")?;
        let latest: Option<String> = InvokeResponseBody::Json(raw).deserialize()
            .map_err(|_| "系统更新回执无效。")?;
        Ok(newer_release(&installed, latest))
    }).await.map_err(|_| "系统更新查询中断。")?
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn show_only_a_newer_stable_version() {
        let installed = PackageInfo {
            name: "LawVerify".into(), version: "0.3.9".parse().unwrap(),
            authors: "", description: "", crate_name: "lawverify-desktop",
        };
        for version in ["0.3.8", "0.3.9", "0.3.9+build", "0.4.0-beta", "invalid"] {
            assert_eq!(newer_release(&installed, Some(version.into())), None);
        }
        assert_eq!(newer_release(&installed, None), None);
        assert_eq!(newer_release(&installed, Some("0.3.10".into())), Some("0.3.10".into()));
        assert_eq!(newer_release(&installed, Some("1.0.0".into())), Some("1.0.0".into()));
    }
}
