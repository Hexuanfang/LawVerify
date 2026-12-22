use std::io::{BufRead, BufReader};
use std::process::Stdio;
use tauri::{ipc::InvokeResponseBody, Manager, WebviewWindow};

use super::docling::evidence_command;

#[tauri::command]
pub async fn prepare_model_assets(window: WebviewWindow) -> Result<(), String> {
    if window.label() != "main" {
        return Err("只能在 LawVerify 主窗口准备模型。".into());
    }
    let mut command = evidence_command(window.app_handle())?;
    tauri::async_runtime::spawn_blocking(move || {
        let mut child = command.arg("prepare-models").stdin(Stdio::null()).stdout(Stdio::piped())
            .spawn().map_err(|_| "无法启动模型下载组件。")?;
        let mut result: Result<(), String> = Err("模型准备过程提前结束，请重试。".into());
        if let Some(output) = child.stdout.take() {
            for line in BufReader::new(output).lines() {
                let Ok(line) = line else { break; };
                let Ok((state, done, total, message)) = InvokeResponseBody::Json(line)
                    .deserialize::<(String, u64, u64, Option<String>)>() else { break; };
                if done > total { break; }
                match state.as_str() {
                    "preparing" => {
                        let _ = window.eval(format!(
                            "window.dispatchEvent(new CustomEvent('lawverify:model-progress',{{detail:[{done},{total}]}}));"
                        ));
                    }
                    "ready" => { result = Ok(()); break; }
                    "error" => { result = Err(message.unwrap_or_else(|| "模型准备失败，请重试。".into())); break; }
                    _ => break,
                }
            }
        }
        if result.is_err() { let _ = child.kill(); }
        if !child.wait().is_ok_and(|status| status.success()) && result.is_ok() {
            return Err("模型准备进程异常退出。".into());
        }
        result
    }).await.map_err(|_| "模型准备任务中断。")?
}
