from ctypes import CDLL, CFUNCTYPE, POINTER, byref, c_char_p, c_int, c_long, c_void_p, string_at
from pathlib import Path
import json
import sys
from time import monotonic, sleep

prototype = Path(sys.argv[2]).resolve().parent
html_path = Path(sys.argv[2]).resolve()
directory = Path(sys.argv[3]).resolve()
directory.mkdir(exist_ok=True, parents=True)

gtk = CDLL("libgtk-3.so.0")
web = CDLL("libwebkit2gtk-4.1.so.0")
jsc = CDLL("libjavascriptcoregtk-4.1.so.0")
glib = CDLL("libglib-2.0.so.0")
gobject = CDLL("libgobject-2.0.so.0")
callback = CFUNCTYPE(None, c_void_p, c_void_p, c_void_p)

def api(lib, name, result, *args):
    function = getattr(lib, name)
    function.restype = result
    function.argtypes = args
    return function

assert api(gtk, "gtk_init_check", c_int, c_void_p, c_void_p)(None, None)
window = api(gtk, "gtk_offscreen_window_new", c_void_p)()
width = int(sys.argv[1])
api(gtk, "gtk_window_set_default_size", None, c_void_p, c_int, c_int)(window, width, 900)
context = api(web, "webkit_web_context_new_ephemeral", c_void_p)()
proxy_new = api(web, "webkit_network_proxy_settings_new", c_void_p, c_char_p, c_void_p)
proxy = proxy_new(b"http://127.0.0.1:1", None)
api(web, "webkit_web_context_set_network_proxy_settings", None, c_void_p, c_int, c_void_p)(context, 2, proxy)
api(web, "webkit_network_proxy_settings_free", None, c_void_p)(proxy)
view = api(web, "webkit_web_view_new_with_context", c_void_p, c_void_p)(context)
settings = api(web, "webkit_web_view_get_settings", c_void_p, c_void_p)(view)
api(web, "webkit_settings_set_allow_file_access_from_file_urls", None, c_void_p, c_int)(settings, 1)
api(web, "webkit_settings_set_allow_universal_access_from_file_urls", None, c_void_p, c_int)(settings, 1)
api(gtk, "gtk_container_add", None, c_void_p, c_void_p)(window, view)
api(gtk, "gtk_widget_show_all", None, c_void_p)(window)
downloads_path = directory / 'word'
downloads_path.mkdir(exist_ok=True)
download_finished = []
download_handlers = []
callbacks_download = []
decide_callback = CFUNCTYPE(c_int, c_void_p, c_char_p, c_void_p)
signal_connect = api(gobject, 'g_signal_connect_data', c_long, c_void_p, c_char_p, c_void_p, c_void_p, c_void_p, c_int)
set_destination = api(web, 'webkit_download_set_destination', None, c_void_p, c_char_p)

@callback
def on_download_started(owner, download, data):
    @decide_callback
    def choose_destination(item, suggested, info):
        name = Path(suggested.decode()).name
        if name.endswith('.docx') and name == suggested.decode():
            target = downloads_path / name
            set_destination(item, target.as_uri().encode())
            return 1
        return 0
    @CFUNCTYPE(None, c_void_p, c_void_p)
    def on_finished(item, data):
        download_finished.append(True)
    callbacks_download.append(download)
    download_handlers.extend((choose_destination, on_finished))
    signal_connect(download, b'decide-destination', choose_destination, None, None, 0)
    signal_connect(download, b'finished', on_finished, None, None, 0)

signal_connect(context, b'download-started', on_download_started, None, None, 0)

api(web, "webkit_web_view_load_uri", None, c_void_p, c_char_p)(view, html_path.as_uri().encode())
iterate = api(glib, "g_main_context_iteration", c_int, c_void_p, c_int)
eval_js = api(web, "webkit_web_view_evaluate_javascript", None, c_void_p, c_char_p, c_long,
              c_char_p, c_char_p, c_void_p, callback, c_void_p)
eval_finish = api(web, "webkit_web_view_evaluate_javascript_finish", c_void_p,
                  c_void_p, c_void_p, POINTER(c_void_p))
to_string = api(jsc, "jsc_value_to_string", c_void_p, c_void_p)
unref = api(gobject, "g_object_unref", None, c_void_p)
free = api(glib, "g_free", None, c_void_p)
error_free = api(glib, "g_error_free", None, c_void_p)

def wait_for(receive, seconds=12):
    stop = monotonic() + seconds
    while monotonic() < stop:
        for _ in range(80):
            if not iterate(None, False):
                break
        if result := receive():
            return result
        sleep(0.015)
    raise RuntimeError("WebKit condition not reached")

def eval_script(script):
    values = []

    @callback
    def finished(owner, result, data):
        error = c_void_p()
        value = eval_finish(owner, result, byref(error))
        if not value:
            if error.value:
                error_free(error)
            values.append("")
            return
        p = to_string(value)
        values.append(string_at(p).decode())
        free(p)
        unref(value)

    code = script.encode()
    eval_js(view, code, len(code), None, None, None, finished, None)
    return wait_for(lambda: values)[0]




def snap(name):
    eval_script("window.scrollTo(0,0); document.getAnimations().forEach(a => { if (a.effect?.getTiming().iterations !== Infinity) a.finish(); }); 'ready'")
    end = monotonic() + 0.55
    while monotonic() < end:
        iterate(None, False)
        sleep(0.01)
    snapshot = api(web, "webkit_web_view_get_snapshot", None, c_void_p, c_int, c_int, c_void_p, callback, c_void_p)
    finish = api(web, "webkit_web_view_get_snapshot_finish", c_void_p, c_void_p, c_void_p, POINTER(c_void_p))
    cairo = CDLL("libcairo.so.2")
    write_png = api(cairo, "cairo_surface_write_to_png", c_int, c_void_p, c_char_p)
    destroy = api(cairo, "cairo_surface_destroy", None, c_void_p)
    captured = []

    @callback
    def save_snapshot(owner, result, data):
        error = c_void_p()
        surface = finish(owner, result, byref(error))
        if error.value:
            error_free(error)
        captured.append(write_png(surface, str(directory / name).encode()) if surface else -1)
        if surface:
            destroy(surface)

    snapshot(view, 0, 0, None, save_snapshot, None)
    assert wait_for(lambda: captured) == [0]


def shown(selector):
    return eval_script(f"String(Boolean(document.querySelector({json.dumps(selector)})))") == "true"

def click(selector, label=""):
    result = eval_script(
        f"(() => {{const el=[...document.querySelectorAll({json.dumps(selector)})]"
        f".find(x=>x.getClientRects().length && x.textContent.includes({json.dumps(label)}));"
        "if (!el || el.disabled) return false; el.click(); return true; })()"
    )
    assert result == "true", (selector,label)

reference = html_path.name == "ai-evidence-linkage.html"
wait_for(lambda: shown(".case-card"))
def workspace_ready():
    return shown(".mvp-paper" if reference else '.mvp-paper[data-editor-ready="true"]')
def shot(name):
    snap(f"{width}-{name}.png")
if "flow" in sys.argv:
    script = Path(__file__).with_name('acceptance_flow.js').read_text()
    eval_script(script)
    result = json.loads(wait_for(lambda: eval_script("window.__flowResult ? JSON.stringify(window.__flowResult) : ''"), 75))
    print(json.dumps(result, ensure_ascii=False), flush=True)
    if "error" in result:
        shot("flow-error")
        raise SystemExit(1)
    wait_for(lambda: len(download_finished) == 2, 10)
    shot("export-complete")
else:
    shot("home")
    click("button","新建案件")
    wait_for(lambda: shown(".case-form"))
    shot("new-case")
    click(".case-form button","取消")
    if not reference:
        click(".dock-ava","账号设置")
        wait_for(lambda: shown("#pg-account"))
        shot("account")
        click("#pg-account .topbar button","返回首页")
    click(".case-card","王某诉李某")
    wait_for(workspace_ready, 25)
    geometry = json.loads(eval_script("JSON.stringify({width:innerWidth,height:innerHeight,columns:getComputedStyle(document.querySelector('.mvp-workspace')).gridTemplateColumns,overflow:document.documentElement.scrollWidth-innerWidth,paper:document.querySelector('.mvp-paper').getBoundingClientRect().width,topbar:document.querySelector('.topbar').getBoundingClientRect().height})"))
    shot("workspace")
    click(".todo-list .todo-card","文书日期金额与流水矛盾")
    wait_for(lambda: shown(".result-source-row"))
    shot("review-detail")
    click('.result-source-row [aria-label^="更换出处"]')
    wait_for(lambda: shown(".source-panel"))
    shot("source-sheet")
    click(".source-panel-footer button","取消")
    click(".source-manage-mat")
    wait_for(lambda: shown("#pg-materials"))
    shot("materials")
    click(".material-return")
    click(".review-pane-head button","返回核验结果")
    click(".p0-document-summary button","查看报告")
    wait_for(lambda: shown("#pg-report"))
    assert eval_script("String([...document.querySelectorAll('.report-download-options button.btn')].every(x=>x.disabled))") == "true"
    if width < 1440:
        eval_script("(document.querySelector('.rp-w').scrollTop=1,'ready')")
    shot("blocked-report")
    print(json.dumps(geometry, ensure_ascii=False), flush=True)
