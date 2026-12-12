use std::fs::{self, OpenOptions};
use std::io::{BufRead, BufReader, Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Child, ChildStdin, ChildStdout, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use tauri::{async_runtime::spawn_blocking, ipc::{InvokeBody, Request, Response}, AppHandle, Manager, WebviewWindow};

const MAX_FILE: usize = 100 * 1024 * 1024;
const SMALL_IMPORT_LIMIT: usize = 20 * 1024 * 1024;
const MAX_MESSAGE: usize = 16 * 1024 * 1024;
const MAX_WORKSPACE_FILE: usize = 100 * 1024 * 1024;

#[derive(Default)]
pub struct Docling {
    server: Mutex<Option<Server>>,
    workspace: Mutex<Workspace>,
    scan_inbox: Mutex<Option<Arc<ScanInbox>>>,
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

struct ScanInbox {
    directory: PathBuf,
    pending: Mutex<()>,
    closed: AtomicBool,
}

impl ScanInbox {
    fn open(directory: PathBuf) -> std::io::Result<Self> {
        fs::create_dir(&directory)?;
        Ok(Self { directory, pending: Mutex::new(()), closed: AtomicBool::new(false) })
    }

    fn parse_image(&self, upload: &Path, file: &str, request: &str) -> Option<String> {
        let _permit = self.pending.try_lock().ok()?;
        if self.closed.load(Ordering::Acquire) {
            return None;
        }
        let input = self.directory.join(file);
        let draft = self.directory.join("request.tmp");
        let ready = self.directory.join("request.json");
        let reply = self.directory.join("response.json");
        let result = (|| {
            fs::copy(upload, &input).ok()?;
            fs::write(&draft, request).ok()?;
            fs::rename(&draft, &ready).ok()?;
            loop {
                let closed = self.closed.load(Ordering::Acquire);
                match fs::File::open(&reply) {
                    Ok(file) => {
                        let mut response = String::new();
                        file.take((MAX_MESSAGE + 1) as u64).read_to_string(&mut response).ok()?;
                        return (response.len() <= MAX_MESSAGE).then_some(response);
                    }
                    Err(error) if error.kind() == std::io::ErrorKind::NotFound && !closed => {
                        std::thread::sleep(Duration::from_millis(50));
                    }
                    Err(_) => return None,
                }
            }
        })();
        for path in [input, draft, ready, reply] {
            let _ = fs::remove_file(path);
        }
        result
    }
}

impl Drop for ScanInbox {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.directory);
    }
}

struct Server {
    child: Child,
    input: Option<ChildStdin>,
    output: BufReader<ChildStdout>,
    directory: PathBuf,
    serial: u64,
}

impl Server {
    fn start(app: &AppHandle, workspace: bool, account_token: Option<&str>) -> Result<Self, String> {
        let binary_name = if cfg!(windows) { "lawverify-server.exe" } else { "lawverify-server" };
        let resources = app.path().resource_dir().map_err(|_| "无法定位本机解析资源。")?;
        let binary = std::env::var_os("LAWVERIFY_GO_SERVER").map(PathBuf::from)
            .unwrap_or_else(|| {
                let resource = resources.join(binary_name);
                if cfg!(debug_assertions) && !resource.is_file() {
                    Path::new(env!("CARGO_MANIFEST_DIR")).join("../../.work/bin").join(binary_name)
                } else {
                    resource
                }
            });
        let parser = std::env::var_os("LAWVERIFY_PARSER_DIR").map(PathBuf::from).unwrap_or_else(|| {
            let resource = resources.join("parser");
            if cfg!(debug_assertions) && !resource.is_dir() {
                Path::new(env!("CARGO_MANIFEST_DIR")).join("../../parser")
            } else {
                resource
            }
        });
        let cache = app.path().app_cache_dir().map_err(|_| "无法定位本机缓存目录。")?;
        fs::create_dir_all(&cache).map_err(|_| "无法创建本机缓存目录。")?;
        let nonce = SystemTime::now().duration_since(UNIX_EPOCH).map_err(|_| "本机时钟无效。")?;
        let directory = cache.join(format!("docling-{}-{}", std::process::id(), nonce.as_nanos()));
        let mut builder = fs::DirBuilder::new();
        #[cfg(unix)]
        {
            use std::os::unix::fs::DirBuilderExt;
            builder.mode(0o700);
        }
        builder.create(&directory).map_err(|_| "无法创建解析暂存目录。")?;
        let mut command = Command::new(binary);
        if workspace {
            let data = app.path().app_data_dir().map_err(|_| "无法定位应用数据目录。")?;
            command.arg("--workspace").arg(data.join("workspace-v1")).arg(&directory);
            if let Some(token) = account_token {
                command.env_remove("LAWVERIFY_CLOUD_TOKEN");
                if let Some(gateway) = super::account::workspace_gateway() {
                    command.env("LAWVERIFY_CLOUD_URL", gateway).env("LAWVERIFY_CLOUD_TOKEN", token);
                }
            }
        } else {
            command.arg(&directory).arg(parser);
            if let Ok(data) = app.path().app_data_dir() {
                command.env("LAWVERIFY_INTERNAL_PARSE_CACHE", data.join("workspace-v1"));
            }
            command.env("LAWVERIFY_INTERNAL_PAGE_PROGRESS", "1");
        }
        command.stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::inherit());
        let runtime = resources.join("runtime");
        let python = if cfg!(windows) { "python/python.exe" } else { "python/bin/python3" };
        let verification = runtime.join("verification");
        if !workspace && verification.is_dir() {
            command.env("LAWVERIFY_INTERNAL_VERIFICATION_DIR", verification);
        }
        for (name, relative) in [
            ("LAWVERIFY_PARSER_PYTHON", python),
            ("LAWVERIFY_DOCLING_MODEL_DIR", "models/docling"),
            ("LAWVERIFY_E5_MODEL_DIR", "models/e5"),
            ("LAWVERIFY_OCR_MODEL_DIR", "models/ocr"),
        ] {
            let path = runtime.join(relative);
            if std::env::var_os(name).is_none() && path.exists() {
                command.env(name, path);
            }
        }
        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            const CREATE_NO_WINDOW: u32 = 0x08000000;
            command.creation_flags(CREATE_NO_WINDOW);
        }
        let mut child = command.spawn().map_err(|_| {
            let _ = fs::remove_dir(&directory);
            "无法启动 LawVerify Go 后端，请检查本机运行配置。"
        })?;
        let input = child.stdin.take().expect("piped stdin");
        let output = BufReader::new(child.stdout.take().expect("piped stdout"));
        Ok(Self { child, input: Some(input), output, directory, serial: 0 })
    }

    fn call(&mut self, request: &str) -> Result<String, String> {
        self.call_with_progress(request, |_, _| {})
    }

    fn call_with_progress(&mut self, request: &str, progress: impl Fn(u32, u32)) -> Result<String, String> {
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
            if let Some((done, total)) = response.strip_prefix(r#"{"pageProgress":["#)
                .and_then(|line| line.strip_suffix("]}\n"))
                .and_then(|line| line.split_once(','))
                .and_then(|(done, total)| Some((done.parse::<u32>().ok()?, total.parse::<u32>().ok()?)))
            {
                if done <= total && total <= 500 {
                    progress(done, total);
                }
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
    // 正在解析时，App 退出也会关闭管道，Go 收到 EOF 后结束 Python。
    if let Ok(mut server) = state.server.try_lock() {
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
        let mut server = state.server.lock().map_err(|_| "本机服务不可用，请重启应用。")?;
        with_running_process(&app, &state.closing, &mut server, false, None, action)
    }
}

fn with_running_process<T>(app: &AppHandle, closing: &AtomicBool, server: &mut Option<Server>, workspace: bool,
    account_token: Option<&str>, action: impl FnOnce(&mut Server) -> Result<T, String>) -> Result<T, String> {
    if closing.load(Ordering::SeqCst) {
        return Err("本机解析正在关闭。".into());
    }
    if server.as_mut().is_some_and(|running| matches!(running.child.try_wait(), Ok(Some(_)))) {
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
    if !matches!(mode.as_str(), "parse" | "supplement" | "word" | "render" | "segment") {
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
    let page = header("x-lawverify-page").and_then(|value| value.parse::<u32>().ok()).unwrap_or(0);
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
        let cache = app.path().app_cache_dir().map_err(|_| "无法定位本机缓存目录。")?;
        fs::create_dir_all(&cache).map_err(|_| "无法创建本机缓存目录。")?;
        let nonce = SystemTime::now().duration_since(UNIX_EPOCH).map_err(|_| "本机时钟无效。")?;
        let upload = cache.join(format!("parse-upload-{}-{}", std::process::id(), nonce.as_nanos()));
        let small_image = mode == "parse" && buffer.len() <= SMALL_IMPORT_LIMIT
            && matches!(extension.as_str(), "png" | "jpg" | "jpeg" | "webp");
        let mut stream = OpenOptions::new().write(true).create_new(true).open(&upload)
            .map_err(|_| "无法暂存已选择的文件。")?;
        let write_result = stream.write_all(&buffer);
        drop(buffer);
        drop(stream);
        if write_result.is_err() {
            let _ = fs::remove_file(&upload);
            return Err("无法暂存已选择的文件。".into());
        }
        let progress = |done: u32, total: u32| {
            // 材料号已限制为 ASCII 字母、数字和连字符，其余字段均为整数。
            let _ = window.eval(format!(
                r#"window.dispatchEvent(new CustomEvent('lawverify:parse-progress',{{detail:["{material}",{revision},{done},{total}]}}));"#
            ));
        };
        let state = app.state::<Docling>();
        let request = |file: &str| {
            let op = match mode.as_str() { "word" => "word", "render" => "render", "segment" => "segment", _ => "parse" };
            let supplement = mode == "supplement";
            format!(r#"{{"protocolVersion":1,"op":"{op}","file":"{file}","materialId":"{material}","parseRevision":{revision},"supplement":{supplement},"page":{page},"caseId":"{parse_case}","singleScanWorker":true}}"#)
        };
        let run = |server: &mut Server| {
            server.serial += 1;
            let file = format!("input-{}.{extension}", server.serial);
            let path = server.directory.join(&file);
            let result = (|| {
                fs::rename(&upload, &path).map_err(|_| "无法交付已暂存的文件。")?;
                let inbox = if mode == "parse" && extension == "pdf" {
                    ScanInbox::open(server.directory.join(format!("{file}.inbox"))).ok().map(Arc::new)
                } else { None };
                if let (Some(inbox), Ok(mut active)) = (&inbox, state.scan_inbox.lock()) {
                    *active = Some(inbox.clone());
                }
                let response = server.call_with_progress(&request(&file), progress);
                if let Some(inbox) = inbox {
                    inbox.closed.store(true, Ordering::Release);
                    if let Ok(mut active) = state.scan_inbox.lock() {
                        *active = None;
                    }
                }
                response
            })();
            let _ = fs::remove_file(&path);
            result
        };
        let result = (|| {
            if state.closing.load(Ordering::SeqCst) {
                return Err("本机解析正在关闭。".into());
            }
            if small_image {
                let inbox = state.scan_inbox.lock().ok().and_then(|active| active.clone());
                if let Some(inbox) = inbox {
                    let file = format!("input-1.{extension}");
                    if let Some(response) = inbox.parse_image(&upload, &file, &request(&file)) {
                        return Ok(response);
                    }
                }
            }
            with_server(app.clone(), run)
        })();
        let _ = fs::remove_file(&upload);
        result
    }).await.map_err(|_| "本机解析任务中断。")?
}

#[tauri::command]
pub async fn match_docling(window: WebviewWindow, payload: String) -> Result<String, String> {
    if window.label() != "main" || payload.len() > 8 * 1024 * 1024 || payload.contains(['\n', '\r']) {
        return Err("无效的本机匹配请求。".into());
    }
    let app = window.app_handle().clone();
    spawn_blocking(move || with_server(app, |server| server.call(&payload)))
        .await.map_err(|_| "本机匹配任务中断。")?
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
