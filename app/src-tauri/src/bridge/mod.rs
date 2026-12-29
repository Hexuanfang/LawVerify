pub mod account;
pub mod docling;
pub mod models;
pub mod release;
#[cfg(windows)]
pub mod windows_picker;

use std::fs::OpenOptions;
use std::io::{ErrorKind, Write};
use std::path::Path;
use tauri::Manager;

#[tauri::command]
pub async fn save_word(
    app: tauri::AppHandle,
    file_name: String,
    buffer: Vec<u8>,
    guard: Option<serde_json::Value>,
) -> Result<String, String> {
    let file_name = file_name.trim();
    let stem = file_name
        .strip_suffix(".docx")
        .filter(|name| !name.is_empty() && name.len() < 160)
        .filter(|name| !name.starts_with('.') && !name.ends_with([' ', '.']))
        .filter(|name| !name.contains(['/', '\\', ':', '*', '?', '"', '<', '>', '|']))
        .filter(|name| !name.chars().any(char::is_control))
        .filter(|_| Path::new(file_name).file_name().is_some())
        .ok_or("无效的 Word 文件名")?;

    if !buffer.starts_with(b"PK\x03\x04") || buffer.len() > 100 * 1024 * 1024 {
        return Err("导出文件无效或超过 100 MB".into());
    }

    if let Some(guard) = guard {
        let name = file_name.to_owned();
        return tauri::async_runtime::spawn_blocking(move || {
            docling::publish_checked_word(app, name, buffer, guard)
        }).await.map_err(|_| "本机导出任务中断。")?;
    }

    let directory = app.path().download_dir().map_err(|error| error.to_string())?;
    for attempt in 0..100 {
        let candidate = if attempt == 0 {
            directory.join(file_name)
        } else {
            directory.join(format!("{stem} ({attempt}).docx"))
        };
        let mut file = match OpenOptions::new().write(true).create_new(true).open(&candidate) {
            Ok(file) => file,
            Err(error) if error.kind() == ErrorKind::AlreadyExists => continue,
            Err(error) => return Err(error.to_string()),
        };
        if let Err(error) = file.write_all(&buffer).and_then(|_| file.sync_all()) {
            drop(file);
            let _ = std::fs::remove_file(&candidate);
            return Err(error.to_string());
        }
        return Ok(candidate.to_string_lossy().into_owned());
    }
    Err("下载目录下的同名文件过多，请先整理目录。".into())
}
