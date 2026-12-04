#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use tauri::{Manager, WebviewUrl, WebviewWindowBuilder};

fn main() {
    tauri::Builder::default()
        .setup(|app| {
            eprintln!("creating the probe window");
            WebviewWindowBuilder::new(app, "main", WebviewUrl::App("index.html".into()))
                .title("LawVerify Runtime Probe")
                .inner_size(500.0, 350.0)
                .on_page_load(|_, page| eprintln!("page load {}", page.url()))
                .on_document_title_changed(|window, title| {
                    let Some(user_agent) = title.strip_prefix("LawVerify probe ready: ") else { return };
                    let Some(path) = std::env::var_os("LAWVERIFY_WEBVIEW_PROBE_RESULT") else { return };
                    match std::fs::write(path, user_agent) {
                        Ok(()) => window.app_handle().exit(0),
                        Err(error) => eprintln!("probe evidence: {error}"),
                    }
                })
                .build()?;
            Ok(())
        })
        .run(tauri::generate_context!())
        .expect("desktop probe failed");
}
