use std::ffi::c_void;
use tauri::{async_runtime::spawn_blocking, ipc::{InvokeBody, Request, Response}, WebviewWindow};

type PreviewReceiver = extern "C" fn(u32, *const u8, u32, *mut c_void);

extern "C" {
    fn lawverify_read_pdf_page(
        bytes: *const u8, length: u32, index: u32, receive: PreviewReceiver, context: *mut c_void,
    ) -> i32;
}

extern "C" fn collect_page(pages: u32, png: *const u8, length: u32, context: *mut c_void) {
    if length == 0 {
        return;
    }
    // C++ 在页面渲染完成后同步回调，缓冲区在本次回调返回前有效。
    let result = unsafe { &mut *context.cast::<Vec<u8>>() };
    let png = unsafe { std::slice::from_raw_parts(png, length as usize) };
    result.extend_from_slice(&pages.to_le_bytes());
    result.extend_from_slice(png);
}

#[tauri::command]
pub async fn render_material_pdf(window: WebviewWindow, request: Request<'_>) -> Result<Response, String> {
    if window.label() != "main" {
        return Err("只能在 LawVerify 主窗口中预览原件。".into());
    }
    let index = request.headers().get("x-lawverify-page").and_then(|value| value.to_str().ok())
        .and_then(|value| value.parse::<u32>().ok()).ok_or("无法识别 PDF 页码。")?;
    let InvokeBody::Raw(bytes) = request.body() else {
        return Err("无法读取所选 PDF。".into());
    };
    let length = u32::try_from(bytes.len()).map_err(|_| "PDF 文件超过可预览大小。")?;
    let data = bytes.clone();
    spawn_blocking(move || {
        let mut result: Vec<u8> = Vec::new();
        // 输入数据及结果容器都在调用期间保持有效，Windows 渲染在后台线程中完成。
        let status = unsafe { lawverify_read_pdf_page(data.as_ptr(), length, index, collect_page, (&mut result as *mut Vec<u8>).cast()) };
        if status < 0 || result.len() <= 4 {
            return Err("无法预览此 PDF，可下载原件查看。".into());
        }
        Ok(Response::new(result))
    }).await.map_err(|_| "无法完成 PDF 页面预览。")?
}
