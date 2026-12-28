#![cfg_attr(windows, windows_subsystem = "windows")]

mod bridge;

fn main() {
    let builder = tauri::Builder::default()
        .manage(bridge::docling::Docling::default())
        .setup(|app| {
            bridge::docling::start_on_launch(app.handle().clone());
            Ok(())
        });
    #[cfg(windows)]
    let builder = builder
        .manage(bridge::windows_picker::SelectedFiles::default())
        .invoke_handler(tauri::generate_handler![
            bridge::account::account_request,
            bridge::account::open_account_website,
            bridge::account::open_legal_source,
            bridge::release::current_app_version,
            bridge::release::check_system_update,
            bridge::models::prepare_model_assets,
            bridge::save_word,
            bridge::docling::process_docling_file,
            bridge::docling::workspace_snapshot,
            bridge::docling::store_workspace_blob,
            bridge::docling::read_workspace_blob,
            bridge::windows_picker::pick_import_files,
            bridge::windows_picker::read_import_file,
        ]);
    #[cfg(not(windows))]
    let builder = builder.invoke_handler(tauri::generate_handler![
        bridge::account::account_request,
        bridge::account::open_account_website,
        bridge::account::open_legal_source,
        bridge::release::current_app_version,
        bridge::release::check_system_update,
        bridge::models::prepare_model_assets,
        bridge::save_word,
        bridge::docling::process_docling_file,
        bridge::docling::workspace_snapshot,
        bridge::docling::store_workspace_blob,
        bridge::docling::read_workspace_blob,
    ]);
    builder.build(tauri::generate_context!())
        .expect("无法启动 LawVerify")
        .run(|app, event| {
            if matches!(event, tauri::RunEvent::Exit) {
                bridge::docling::shutdown(app);
            }
        });
}
