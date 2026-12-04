#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU32, Ordering};
use std::time::Duration;
use tauri::{
    webview::{DownloadEvent, WebviewWindowBuilder},
    WebviewUrl,
};

const ORIGIN: &str = "http://127.0.0.1:38087/";
const BENCHMARK_BRIDGE: &str = r#"
if (window.location.origin === "http://127.0.0.1:38087") {
  let listener;
  window.__qaHost = {
    addEventListener(_name, callback) { listener = callback },
    postMessage(message) {
      void fetch('/qa/tauri-command', { method: 'POST', body: JSON.stringify(message) })
        .then(response => response.json())
        .then(reply => listener?.({ data: reply }))
        .catch(error => listener?.({ data: { id: message.id, ok: false, error: error.message } }));
    }
  };
}
"#;

fn main() {
    let output = std::env::args_os().nth(1).map(PathBuf::from);
    let error_path = output.as_ref().map(|folder| folder.join("host-error.txt"));
    let result = tauri::Builder::default()
        .setup(move |app| {
            let Some(folder) = output.clone() else {
                WebviewWindowBuilder::new(app, "main", WebviewUrl::App("index.html".into()))
                    .title("LawVerify Tauri Probe")
                    .build()?;
                return Ok(());
            };

            fs::create_dir_all(&folder)?;
            fs::write(folder.join("runtime.txt"), format!("Tauri {} (system WebView2)", tauri::VERSION))?;
            let downloads = AtomicU32::new(0);
            let download_folder = folder.clone();
            let debug_port = std::env::var("LAWVERIFY_PROBE_DEBUG_PORT")
                .ok()
                .and_then(|value| value.parse::<u16>().ok())
                .filter(|port| *port > 1023)
                .unwrap_or(38113);
            let browser_options = format!("--remote-debugging-port={debug_port} --remote-debugging-address=127.0.0.1");
            WebviewWindowBuilder::new(app, "main", WebviewUrl::External(ORIGIN.parse()?))
                .title("LawVerify Tauri Probe")
                .inner_size(1440.0, 901.0)
                .data_directory(folder.join("tauri-profile"))
                .additional_browser_args(&browser_options)
                .initialization_script(BENCHMARK_BRIDGE)
                .on_download(move |_view, event| {
                    match event {
                        DownloadEvent::Requested { destination, .. } => {
                            let index = downloads.fetch_add(1, Ordering::Relaxed) + 1;
                            *destination = download_folder.join(format!("export-{index}.docx"));
                        }
                        DownloadEvent::Finished { path, success, .. } => {
                            if let Ok(mut log) = OpenOptions::new().create(true).append(true)
                                .open(download_folder.join("downloads.log"))
                            {
                                let _ = writeln!(log, "{success} {path:?}");
                            }
                        }
                        _ => {}
                    }
                    true
                })
                .build()?;

            let handle = app.handle().clone();
            std::thread::spawn(move || {
                while !folder.join("probe-done").is_file() {
                    std::thread::sleep(Duration::from_millis(150));
                }
                handle.exit(0);
            });
            Ok(())
        })
        .run(tauri::generate_context!());
    if let Err(error) = result {
        if let Some(file) = error_path {
            let _ = fs::write(file, error.to_string());
        }
        std::process::exit(1);
    }
}
