use std::{
    collections::{HashMap, HashSet},
    ffi::{c_void, OsString},
    fs,
    os::windows::ffi::OsStringExt,
    path::{Path, PathBuf},
    sync::{mpsc, Mutex},
    time::UNIX_EPOCH,
};
use tauri::{async_runtime::spawn_blocking, ipc::Response, Manager, WebviewWindow};

#[derive(Default)]
pub struct SelectedFiles(Mutex<FileGrants>);

#[derive(Default)]
struct FileGrants {
    paths: Vec<PathBuf>,
    ids: HashMap<PathBuf, usize>,
}

// 授权编号、文件名、相对路径、大小、最后修改时间。
type FileEntry = (usize, String, String, u64, u64);
type PathReceiver = extern "C" fn(*const u16, usize, *mut c_void);
const CANCELLED: i32 = 0x8007_04C7_u32 as i32;

extern "C" {
    fn lawverify_pick_paths(owner: *mut c_void, documents_only: i32, receive: PathReceiver, context: *mut c_void) -> i32;
}

extern "C" fn collect_path(path: *const u16, length: usize, context: *mut c_void) {
    // 回调只在模态调用期间同步执行，路径由 Windows 持有，长度由调用方提供。
    let paths = unsafe { &mut *context.cast::<Vec<PathBuf>>() };
    let utf16 = unsafe { std::slice::from_raw_parts(path, length) };
    paths.push(PathBuf::from(OsString::from_wide(utf16)));
}

fn show_picker(window: &WebviewWindow, documents_only: bool) -> Result<Vec<PathBuf>, String> {
    let owner = window.hwnd().map_err(|_| "无法取得主窗口句柄。")?;
    let mut paths: Vec<PathBuf> = Vec::new();
    // 句柄属于当前窗口，paths 在系统对话框返回前保持有效。
    let code = unsafe {
        lawverify_pick_paths(owner.0, i32::from(documents_only), collect_path, (&mut paths as *mut Vec<PathBuf>).cast())
    };
    if code == CANCELLED {
        return Ok(Vec::new());
    }
    if code < 0 {
        return Err(format!("系统文件框无法完成选择（0x{:08X}）。", code as u32));
    }
    Ok(paths)
}

fn collect_files(root: &Path, output: &mut Vec<(PathBuf, String)>) -> Result<(), String> {
    if root.is_file() {
        output.push((root.to_path_buf(), String::new()));
        return Ok(());
    }
    let mut dirs = vec![root.to_path_buf()];
    let mut visited = HashSet::new();
    while let Some(directory) = dirs.pop() {
        let canonical = directory.canonicalize().map_err(|_| "无法访问所选目录。")?;
        if !canonical.starts_with(root) || !visited.insert(canonical) {
            continue;
        }
        for entry in fs::read_dir(directory).map_err(|_| "无法读取所选目录。")? {
            let entry = entry.map_err(|_| "无法读取目录中的文件。")?;
            let kind = entry.file_type().map_err(|_| "无法识别目录中的条目。")?;
            if kind.is_dir() {
                dirs.push(entry.path());
            } else if kind.is_file() {
                let path = entry.path();
                let tail = path.strip_prefix(root).map_err(|_| "无法取得文件相对路径。")?;
                let relative = root.file_name().map_or_else(|| tail.to_path_buf(), |folder| Path::new(folder).join(tail));
                let canonical = path.canonicalize().map_err(|_| "无法访问所选文件。")?;
                if canonical.starts_with(root) {
                    output.push((canonical, relative.to_string_lossy().replace('\\', "/")));
                }
            }
        }
    }
    Ok(())
}

fn register_files(window: &WebviewWindow, paths: Vec<PathBuf>) -> Result<(Vec<FileEntry>, bool), String> {
    let mut collected = Vec::new();
    let mut directory_chosen = false;
    for path in paths {
        let root = path.canonicalize().map_err(|_| "无法访问所选文件或目录。")?;
        directory_chosen |= root.is_dir();
        collect_files(&root, &mut collected)?;
    }
    collected.sort_by(|a, b| a.1.is_empty().cmp(&b.1.is_empty()).then_with(|| a.1.cmp(&b.1)));
    let mut seen = HashSet::new();
    let entries = collected.into_iter().filter(|(path, _)| seen.insert(path.clone())).map(|(path, relative)| {
        let name = path.file_name().ok_or("所选文件没有名称。")?.to_string_lossy().into_owned();
        let metadata = fs::metadata(&path).map_err(|_| "无法读取所选文件信息。")?;
        let modified = metadata.modified().ok().and_then(|date| date.duration_since(UNIX_EPOCH).ok())
            .map_or(0, |duration| duration.as_millis() as u64);
        Ok((path, name, relative, metadata.len(), modified))
    }).collect::<Result<Vec<_>, String>>()?;
    let state = window.state::<SelectedFiles>();
    let mut grants = state.0.lock().map_err(|_| "文件选择状态不可用。")?;
    let files = entries.into_iter().map(|(path, name, relative, size, modified)| {
        let id = if let Some(id) = grants.ids.get(&path) {
            *id
        } else {
            let id = grants.paths.len();
            grants.paths.push(path.clone());
            grants.ids.insert(path, id);
            id
        };
        (id, name, relative, size, modified)
    }).collect();
    Ok((files, directory_chosen))
}

#[tauri::command]
pub async fn pick_import_files(window: WebviewWindow, documents_only: bool) -> Result<(Vec<FileEntry>, bool), String> {
    if window.label() != "main" {
        return Err("只能在 LawVerify 主窗口中选择文件。".into());
    }
    let (send, receive) = mpsc::channel();
    let owner = window.clone();
    window.run_on_main_thread(move || {
        let _ = send.send(show_picker(&owner, documents_only));
    }).map_err(|_| "无法打开系统文件框。")?;
    spawn_blocking(move || {
        let paths = receive.recv().map_err(|_| "系统文件框已关闭。")??;
        register_files(&window, paths)
    }).await.map_err(|_| "无法整理所选文件。")?
}

#[tauri::command]
pub async fn read_import_file(window: WebviewWindow, id: usize) -> Result<Response, String> {
    if window.label() != "main" {
        return Err("只能在 LawVerify 主窗口中读取已选文件。".into());
    }
    let state = window.state::<SelectedFiles>();
    let path = state.0.lock().map_err(|_| "文件选择状态不可用。")?
        .paths.get(id).cloned().ok_or("此文件未加入选择清单。")?;
    spawn_blocking(move || {
        if path.canonicalize().map_err(|_| "无法读取原文件，请重新选择。")? != path {
            return Err("文件路径已变更，请重新选择。".into());
        }
        fs::read(path).map(Response::new).map_err(|_| "无法读取原文件，请重新选择。".into())
    }).await.map_err(|_| "读取文件时出错。")?
}
