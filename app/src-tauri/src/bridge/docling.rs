use std::fs::{self, OpenOptions};
use std::io::{BufRead, BufReader, Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, ChildStdout, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Mutex;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use tauri::{async_runtime::spawn_blocking, ipc::{InvokeBody, Request, Response}, AppHandle, Manager, WebviewWindow};

const MAX_FILE: usize = 100 * 1024 * 1024;
const MAX_MESSAGE: usize = 16 * 1024 * 1024;
const MAX_WORKSPACE_FILE: usize = 100 * 1024 * 1024;

fn parse_page_progress(response: &str) -> Result<Option<(u32, u32, &'static str)>, &'static str> {
    let Some(payload) = response.strip_prefix(r#"{"pageProgress":["#)
        .and_then(|line| line.strip_suffix("]}\n")) else { return Ok(None); };
    let mut fields = payload.split(',');
    let error = "本机解析进度回执无效。";
    let done = fields.next().and_then(|value| value.parse::<u32>().ok()).ok_or(error)?;
    let total = fields.next().and_then(|value| value.parse::<u32>().ok()).ok_or(error)?;
    let phase = match fields.next() {
        None | Some("\"local\"") => "local",
        Some("\"regions\"") => "regions",
        Some("\"cache\"") => "cache",
        Some("\"finalize\"") => "finalize",
        _ => return Err(error),
    };
    if done > total || total > 500 || fields.next().is_some() { return Err(error); }
    Ok(Some((done, total, phase)))
}

#[cfg(test)]
mod progress_tests {
    use super::parse_page_progress;

    #[test]
    fn accepts_page_counts_and_only_known_phases() {
        assert_eq!(parse_page_progress("{\"pageProgress\":[2,3,\"local\"]}\n"), Ok(Some((2, 3, "local"))));
        assert_eq!(parse_page_progress("{\"pageProgress\":[0,0,\"regions\"]}\n"), Ok(Some((0, 0, "regions"))));
        assert_eq!(parse_page_progress("{\"pageProgress\":[3,3]}\n"), Ok(Some((3, 3, "local"))));
        assert!(parse_page_progress("{\"pageProgress\":[4,3,\"local\"]}\n").is_err());
        assert!(parse_page_progress("{\"pageProgress\":[0,0,\"unexpected\"]}\n").is_err());
        assert_eq!(parse_page_progress("{\"result\":{}}\n"), Ok(None));
    }
}

#[derive(Default)]
pub struct Docling {
    server: Mutex<Option<Server>>,
    workspace: Mutex<Workspace>,
    small_import: Mutex<Option<Server>>,
    closing: AtomicBool,
}

#[derive(Default)]
struct Workspace {
    server: Option<Server>,
    account_token: Option<String>,
    account_revision: u64,
    profile_restore_blocked: bool,
}

impl Workspace {
    fn set_account(&mut self, token: Option<String>) {
        self.account_token = token;
        self.account_revision += 1;
        self.profile_restore_blocked = true;
        // 工作区进程在创建法源服务时读取会话。会话更新后退出旧进程，清理其法源任务。
        self.server = None;
    }

    fn restore_account(&mut self, revision: u64, token: &str, signed_in: bool) {
        // 资料请求只允许初次恢复。退出后须经过新的登录，排除晚到的旧资料回执。
        if self.account_revision == revision && self.account_token.as_deref() != Some(token) &&
            (signed_in || !self.profile_restore_blocked) {
            self.set_account(Some(token.to_owned()));
        }
    }

    fn clear_account(&mut self, revision: Option<u64>, token: &str) {
        if revision.is_none_or(|revision| self.account_revision == revision) &&
            self.account_token.as_deref().is_none_or(|current| current == token) {
            self.set_account(None);
        }
    }
}

pub(super) fn workspace_account_revision(app: &AppHandle) -> Option<u64> {
    app.state::<Docling>().workspace.lock().ok().map(|workspace| workspace.account_revision)
}

pub(super) fn restore_workspace_account(app: &AppHandle, revision: u64, token: &str, signed_in: bool) {
    let state = app.state::<Docling>();
    if let Ok(mut workspace) = state.workspace.lock() {
        workspace.restore_account(revision, token, signed_in);
    };
}

pub(super) fn clear_workspace_account(app: &AppHandle, revision: Option<u64>, token: &str) {
    let state = app.state::<Docling>();
    if let Ok(mut workspace) = state.workspace.lock() {
        workspace.clear_account(revision, token);
    };
}

struct Server {
    child: Child,
    input: Option<ChildStdin>,
    output: BufReader<ChildStdout>,
    directory: PathBuf,
    serial: u64,
    account_token: Option<String>,
}

#[cfg(windows)]
fn portable_evidence_dir(resources: &Path) -> Option<PathBuf> {
    let settings = fs::read_to_string(resources.join("evidence-local.env")).ok()?;
    let mut paths = settings.trim_start_matches('\u{feff}').lines().filter_map(|line| {
        let (key, value) = line.split_once('=')?;
        (key.trim() == "LAWVERIFY_EVIDENCE_DIR").then(|| value.trim())
    });
    let value = paths.next()?;
    if paths.next().is_some() {
        return None;
    }
    let value = value.strip_prefix('"').and_then(|value| value.strip_suffix('"'))
        .or_else(|| value.strip_prefix('\'').and_then(|value| value.strip_suffix('\'')))
        .unwrap_or(value);
    let directory = PathBuf::from(value.trim());
    directory.is_absolute().then_some(directory)
}

pub(super) fn evidence_command(app: &AppHandle) -> Result<Command, String> {
    let resources = app.path().resource_dir().map_err(|_| "无法定位本机解析资源。")?;
    let project = std::env::var_os("LAWVERIFY_EVIDENCE_DIR").map(PathBuf::from).unwrap_or_else(|| {
        if cfg!(debug_assertions) {
            return Path::new(env!("CARGO_MANIFEST_DIR")).join("..");
        }
        let bundled = resources.join("local-evidence-cpu");
        if bundled.is_dir() {
            return bundled;
        }
        #[cfg(windows)]
        if let Some(directory) = portable_evidence_dir(&resources) {
            return directory;
        }
        bundled
    });
    // Windows 扩展路径不解析 ..，而 python-docx 使用 parts\..\templates 读取页眉。
    // 对本地盘使用普通绝对路径，无法安全简化的路径保留原形式。
    let project = dunce::canonicalize(project).map_err(|_| "无法定位本机 Python 证据后端目录。")?;
    let python = std::env::var_os("LOCAL_EVIDENCE_RETRIEVAL_PYTHON").map(PathBuf::from).unwrap_or_else(|| {
        project.join(if cfg!(windows) { "parsing/docling-cpu/runtime/python.exe" } else { "parsing/docling-cpu/runtime/bin/python3" })
    });
    if !python.is_absolute() || !python.is_file() ||
        !(project.join("desktop_backend/__main__.py").is_file() || project.join("desktop_backend/__main__.pyc").is_file()) {
        return Err("本机 Python 后端未就绪，请核对证据运行环境。".into());
    }
    let mut command = Command::new(dunce::simplified(&python));
    let data = app.path().app_data_dir().map_err(|_| "无法定位本机模型目录。")?;
    let model_cache = std::env::var_os("LAWVERIFY_MODEL_CACHE_DIR").map(PathBuf::from)
        .unwrap_or_else(|| data.join("models-v1"));
    if !model_cache.is_absolute() {
        return Err("本机模型目录必须为绝对路径。".into());
    }
    command.env("LAWVERIFY_MODEL_CACHE_DIR", model_cache);
    // 解析进程与案卷进程使用同一工作区的缓存，避免跨工作区删除共享数据。
    command.env("LOCAL_EVIDENCE_OCR_CACHE_DIR", data.join("workspace-v1").join("ocr-v3-cache"));
    command.current_dir(project).args(["-I", "-B", "-X", "utf8", "-u", "-c",
        "import os, runpy, sys; sys.path.insert(0, os.getcwd()); runpy.run_module('desktop_backend', run_name='__main__')"]);
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(0x08000000);
    }
    Ok(command)
}

impl Server {
    fn start(app: &AppHandle, workspace: bool, account_token: Option<&str>) -> Result<Self, String> {
        let mut command = evidence_command(app)?;
        command.env("LAWVERIFY_DESKTOP_GATEWAY", "1");
        for key in ["LAWVERIFY_CLOUD_TOKEN", "DASHSCOPE_API_KEY", "ZAI_API_KEY", "YUANDIAN_MCP_TOKEN", "PKULAW_MCP_TOKEN"] {
            command.env_remove(key);
        }
        if let Some(token) = account_token {
            if let Some(gateway) = super::account::workspace_gateway() {
                command.env("LAWVERIFY_CLOUD_URL", gateway).env("LAWVERIFY_CLOUD_TOKEN", token);
            }
        }
        let cache = app.path().app_cache_dir().map_err(|_| "无法定位本机缓存目录。")?;
        fs::create_dir_all(&cache).map_err(|_| "无法创建本机缓存目录。")?;
        let nonce = SystemTime::now().duration_since(UNIX_EPOCH).map_err(|_| "本机时钟无效。")?;
        let directory = cache.join(format!("docling-{}-{}", std::process::id(), nonce.as_nanos()));
        let builder = fs::DirBuilder::new();
        #[cfg(unix)]
        let builder = {
            use std::os::unix::fs::DirBuilderExt;
            let mut builder = builder;
            builder.mode(0o700);
            builder
        };
        builder.create(&directory).map_err(|_| "无法创建解析暂存目录。")?;
        if workspace {
            let data = app.path().app_data_dir().map_err(|_| "无法定位应用数据目录。")?;
            command.arg("workspace").arg(data.join("workspace-v1")).arg(&directory);
            if let Ok(downloads) = app.path().download_dir() {
                command.arg("--downloads").arg(downloads);
            }
        } else {
            command.arg("materials").arg(&directory);
        }
        command.stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::inherit());
        let mut child = command.spawn().map_err(|_| {
            let _ = fs::remove_dir(&directory);
            "无法启动 LawVerify 本机核验后端，请检查运行配置。"
        })?;
        let input = child.stdin.take().expect("piped stdin");
        let output = BufReader::new(child.stdout.take().expect("piped stdout"));
        Ok(Self { child, input: Some(input), output, directory, serial: 0, account_token: account_token.map(str::to_owned) })
    }

    fn call(&mut self, request: &str) -> Result<String, String> {
        self.call_with_progress(request, |_, _, _| {})
    }

    fn call_with_progress(&mut self, request: &str, progress: impl Fn(u32, u32, &str)) -> Result<String, String> {
        let input = self.input.as_mut().ok_or("本机解析正在关闭。")?;
        input.write_all(request.as_bytes()).and_then(|_| input.write_all(b"\n"))
            .map_err(|_| "本机解析连接中断，请重试。")?;
        loop {
            let mut response = String::new();
            (&mut self.output).take((MAX_MESSAGE + 1) as u64).read_line(&mut response)
                .map_err(|_| "无法读取本机解析回执，请重试。")?;
            if !response.ends_with('\n') || response.len() > MAX_MESSAGE {
                return Err("本机解析进程提前退出或回执过大，请重试。".into());
            }
            if let Some((done, total, phase)) = parse_page_progress(&response)? {
                progress(done, total, phase);
                continue;
            }
            return Ok(response);
        }
    }
}

impl Drop for Server {
    fn drop(&mut self) {
        self.input.take();
        let deadline = Instant::now() + Duration::from_secs(2);
        loop {
            match self.child.try_wait() {
                Ok(Some(_)) => break,
                Ok(None) if Instant::now() < deadline => std::thread::sleep(Duration::from_millis(20)),
                _ => {
                    let _ = self.child.kill();
                    let _ = self.child.wait();
                    break;
                }
            }
        }
        let _ = fs::remove_dir(&self.directory);
    }
}

pub fn start_on_launch(app: AppHandle) {
    spawn_blocking(move || {
        if let Err(error) = with_server(app, |_| Ok(())) {
            eprintln!("{error}");
        }
    });
}

pub fn shutdown(app: &AppHandle) {
    let state = app.state::<Docling>();
    state.closing.store(true, Ordering::SeqCst);
    // App 退出时关闭管道，Python 收到 EOF 后取消本机任务。
    if let Ok(mut server) = state.server.try_lock() {
        drop(server.take());
    };
    if let Ok(mut server) = state.small_import.try_lock() {
        drop(server.take());
    };
    if let Ok(mut workspace) = state.workspace.try_lock() {
        drop(workspace.server.take());
    };
}

fn with_server<T>(app: AppHandle, action: impl FnOnce(&mut Server) -> Result<T, String>) -> Result<T, String> {
    with_process(app, false, action)
}

fn with_process<T>(app: AppHandle, workspace: bool, action: impl FnOnce(&mut Server) -> Result<T, String>) -> Result<T, String> {
    let state = app.state::<Docling>();
    if workspace {
        let mut slot = state.workspace.lock().map_err(|_| "本机服务不可用，请重启应用。")?;
        let Workspace { server, account_token, .. } = &mut *slot;
        with_running_process(&app, &state.closing, server, true, account_token.as_deref(), action)
    } else {
        let token = state.workspace.lock().map_err(|_| "本机服务不可用，请重启应用。")?.account_token.clone();
        let mut server = state.server.lock().map_err(|_| "本机服务不可用，请重启应用。")?;
        with_running_process(&app, &state.closing, &mut server, false, token.as_deref(), action)
    }
}

fn with_running_process<T>(app: &AppHandle, closing: &AtomicBool, server: &mut Option<Server>, workspace: bool,
    account_token: Option<&str>, action: impl FnOnce(&mut Server) -> Result<T, String>) -> Result<T, String> {
    if closing.load(Ordering::SeqCst) {
        return Err("本机解析正在关闭。".into());
    }
    if server.as_mut().is_some_and(|running| running.account_token.as_deref() != account_token ||
        matches!(running.child.try_wait(), Ok(Some(_)))) {
        *server = None;
    }
    if server.is_none() {
        *server = Some(Server::start(app, workspace, account_token)?);
    }
    let result = action(server.as_mut().expect("started server"));
    if result.is_err() {
        *server = None;
    }
    result
}

#[cfg(test)]
mod workspace_account_tests {
    use super::Workspace;

    #[test]
    fn expired_or_logged_out_accounts_cannot_be_restored_by_late_responses() {
        let mut workspace = Workspace::default();
        workspace.restore_account(0, "old-session", false);
        let entered = workspace.account_revision;
        workspace.restore_account(entered, "old-session", false);
        assert_eq!(workspace.account_revision, entered);
        workspace.clear_account(None, "old-session");
        workspace.restore_account(entered, "old-session", false);
        workspace.restore_account(workspace.account_revision, "old-session", false);
        assert!(workspace.account_token.is_none());

        workspace.restore_account(workspace.account_revision, "current-session", true);
        let entered = workspace.account_revision;
        workspace.clear_account(None, "old-session");
        workspace.clear_account(Some(entered - 1), "current-session");
        assert_eq!(workspace.account_token.as_deref(), Some("current-session"));
        workspace.clear_account(Some(entered), "current-session");
        assert!(workspace.account_token.is_none());
    }
}

#[tauri::command]
pub async fn process_docling_file(window: WebviewWindow, request: Request<'_>) -> Result<String, String> {
    if window.label() != "main" {
        return Err("只能在 LawVerify 主窗口调用解析。".into());
    }
    let header = |key: &str| request.headers().get(key).and_then(|value| value.to_str().ok());
    let extension = header("x-lawverify-extension")
        .filter(|value| !value.is_empty() && value.len() <= 12
            && value.bytes().all(|byte| byte.is_ascii_lowercase() || byte.is_ascii_digit()))
        .ok_or("文件扩展名无效。")?.to_owned();
    let mode = header("x-lawverify-mode").ok_or("缺少解析方式。")?.to_owned();
    if !matches!(mode.as_str(), "parse" | "supplement" | "render") {
        return Err("无效的解析方式。".into());
    }
    let material = header("x-lawverify-material").unwrap_or_default();
    if material.len() > 128 || !material.bytes().all(|byte| byte.is_ascii_alphanumeric() || byte == b'-') {
        return Err("材料编号无效。".into());
    }
    let material = material.to_owned();
    let parse_case = header("x-lawverify-parse-case").unwrap_or_default();
    if parse_case.len() > 80 || !parse_case.bytes().all(|byte| byte.is_ascii_alphanumeric() || byte == b'-') {
        return Err("案件编号无效。".into());
    }
    let parse_case = parse_case.to_owned();
    let revision = header("x-lawverify-revision").and_then(|value| value.parse::<u32>().ok()).unwrap_or(1);
    let companion = mode == "render" || header("x-lawverify-import-lane") == Some("small");
    let page = header("x-lawverify-page").and_then(|value| value.parse::<u32>().ok()).unwrap_or(0);
    let allow_visual_ocr = header("x-lawverify-ocr-authorized") == Some("true");
    let InvokeBody::Raw(bytes) = request.body() else {
        return Err("无法读取所选文件。".into());
    };
    if bytes.is_empty() {
        return Err("文件为空。".into());
    }
    if bytes.len() > MAX_FILE {
        return Err("文件超过 100 MB。".into());
    }
    let buffer = bytes.clone();
    let app = window.app_handle().clone();
    spawn_blocking(move || {
        let state = app.state::<Docling>();
        let token = state.workspace.lock().map_err(|_| "本机服务不可用，请重启应用。")?.account_token.clone();
        let slot = if companion { &state.small_import } else { &state.server };
        let mut slot = slot.lock().map_err(|_| "本机服务不可用，请重启应用。")?;
        with_running_process(&app, &state.closing, &mut slot, false, token.as_deref(), |server| {
            server.serial += 1;
            let file = format!("input-{}.{extension}", server.serial);
            let path = server.directory.join(&file);
            let result = (|| {
                let mut stream = OpenOptions::new().write(true).create_new(true).open(&path)
                    .map_err(|_| "无法暂存已选择的文件。")?;
                stream.write_all(&buffer).map_err(|_| "无法暂存已选择的文件。")?;
                drop(stream);
                let op = if mode == "render" { "render" } else { "parse" };
                let supplement = mode == "supplement";
                let request = format!(r#"{{"protocolVersion":1,"op":"{op}","file":"{file}","materialId":"{material}","parseRevision":{revision},"supplement":{supplement},"page":{page},"caseId":"{parse_case}","allowVisualOcr":{allow_visual_ocr}}}"#);
                server.call_with_progress(&request, |done, total, phase| {
                    let _ = window.eval(format!(
                        r#"window.dispatchEvent(new CustomEvent('lawverify:parse-progress',{{detail:["{material}",{revision},{done},{total},"{phase}"]}}));"#
                    ));
                })
            })();
            let _ = fs::remove_file(&path);
            result
        })
    }).await.map_err(|_| "本机解析任务中断。")?
}

pub(super) fn publish_checked_word(
    app: AppHandle, name: String, buffer: Vec<u8>, guard: serde_json::Value,
) -> Result<String, String> {
    let response = with_process(app, true, |server| {
        server.serial += 1;
        let file = format!("word-{}.bin", server.serial);
        let request = serde_json::json!({
            "protocolVersion": 1, "op": "publishCheckedWord",
            "file": file, "name": name, "guard": guard
        }).to_string();
        if request.len() >= MAX_MESSAGE {
            return Err("导出核对记录过大。".into());
        }
        let path = server.directory.join(file);
        let mut stream = OpenOptions::new().write(true).create_new(true).open(&path)
            .map_err(|_| "无法暂存导出文件。")?;
        let written = stream.write_all(&buffer);
        drop(stream);
        let result = written.map_err(|_| "无法暂存导出文件。".to_owned())
            .and_then(|_| server.call(&request));
        let _ = fs::remove_file(path);
        result
    })?;
    let reply: serde_json::Value = serde_json::from_str(&response).map_err(|_| "导出回执无效。")?;
    if let Some(error) = reply["error"].as_str() {
        return Err(error.to_owned());
    }
    reply["result"].as_str().map(str::to_owned).ok_or_else(|| "导出回执无效。".into())
}

#[tauri::command]
pub async fn workspace_snapshot(window: WebviewWindow, payload: String) -> Result<String, String> {
    if window.label() != "main" || payload.len() >= MAX_MESSAGE || payload.contains(['\n', '\r']) {
        return Err("无效的本机工作区请求。".into());
    }
    let app = window.app_handle().clone();
    spawn_blocking(move || with_process(app, true, |server| server.call(&payload)))
        .await.map_err(|_| "本机工作区任务中断。")?
}

#[tauri::command]
pub async fn store_workspace_blob(window: WebviewWindow, request: Request<'_>) -> Result<String, String> {
    if window.label() != "main" {
        return Err("只能在 LawVerify 主窗口保存工作稿。".into());
    }
    let InvokeBody::Raw(bytes) = request.body() else {
        return Err("无法读取工作区文件。".into());
    };
    if bytes.len() > MAX_WORKSPACE_FILE {
        return Err("工作区单个文件超过 100 MB。".into());
    }
    let case_id = request.headers().get("x-lawverify-case").map(|header| {
        let id = header.to_str().map_err(|_| "无效的工作区案件标识。")?;
        if id.is_empty() || id.len() > 80 || !id.bytes().all(|byte| byte.is_ascii_alphanumeric() || byte == b'-') {
            return Err("无效的工作区案件标识。");
        }
        Ok(id.to_owned())
    }).transpose()?.unwrap_or_default();
    let buffer = bytes.clone();
    let app = window.app_handle().clone();
    spawn_blocking(move || with_process(app, true, |server| {
        server.serial += 1;
        let file = format!("input-{}.bin", server.serial);
        let path = server.directory.join(&file);
        let result = (|| {
            let mut output = OpenOptions::new().write(true).create_new(true).open(&path)
                .map_err(|_| "无法暂存工作区文件。")?;
            output.write_all(&buffer).map_err(|_| "无法暂存工作区文件。")?;
            drop(output);
            server.call(&format!(r#"{{"protocolVersion":1,"op":"storeWorkspaceBlob","file":"{file}","caseId":"{case_id}"}}"#))
        })();
        let _ = fs::remove_file(path);
        result
    })).await.map_err(|_| "本机工作区任务中断。")?
}

#[tauri::command]
pub async fn read_workspace_blob(window: WebviewWindow, hash: String) -> Result<Response, String> {
    if window.label() != "main" || hash.len() != 64 || !hash.bytes().all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte)) {
        return Err("无效的工作区文件引用。".into());
    }
    let app = window.app_handle().clone();
    spawn_blocking(move || with_process(app, true, |server| {
        server.serial += 1;
        let file = format!("input-{}.bin", server.serial);
        let path = server.directory.join(&file);
        server.call(&format!(r#"{{"protocolVersion":1,"op":"stageWorkspaceBlob","file":"{file}","hash":"{hash}"}}"#))?;
        let bytes = fs::read(&path).map_err(|_| "无法恢复工作区文件。");
        let _ = fs::remove_file(path);
        bytes.map(Response::new).map_err(Into::into)
    })).await.map_err(|_| "本机工作区任务中断。")?
}
