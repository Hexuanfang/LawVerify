#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

#[tauri::command]
fn rendered(app: tauri::AppHandle, user_agent: String) -> Result<(), String> {
    if let Some(path) = std::env::var_os("LAWVERIFY_WEBVIEW_PROBE_RESULT") {
        std::fs::write(path, user_agent).map_err(|error| error.to_string())?;
        app.exit(0);
    }
    Ok(())
}

fn main() {
    tauri::Builder::default()
        .invoke_handler(tauri::generate_handler![rendered])
        .run(tauri::generate_context!())
        .expect("desktop probe failed");
}
