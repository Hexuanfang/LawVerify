"""Compare side-by-side WebKit screenshots and check project layout dimensions."""
import argparse
from ctypes import CDLL, c_char_p, c_int, c_void_p, string_at
from html import escape
import json
from pathlib import Path
import struct

VIEWS = (1440, 1024, 390)
SCENES = {
    "home": "案件首页", "new-case": "新建案件", "workspace": "核验工作台",
    "review-detail": "核验项详情", "source-sheet": "更换出处",
    "materials": "案件材料", "blocked-report": "红灯阻断报告",
}
parser = argparse.ArgumentParser()
parser.add_argument("artifacts", type=Path)
args = parser.parse_args()
root = args.artifacts

cairo = CDLL("libcairo.so.2")
def api(name, returns, *args):
    fn = getattr(cairo, name)
    fn.argtypes = args
    fn.restype = returns
    return fn

create = api("cairo_image_surface_create_from_png", c_void_p, c_char_p)
read = api("cairo_image_surface_get_data", c_void_p, c_void_p)
stride = api("cairo_image_surface_get_stride", c_int, c_void_p)
status = api("cairo_surface_status", c_int, c_void_p)
destroy = api("cairo_surface_destroy", None, c_void_p)

def pixels(path, viewport):
    content = path.read_bytes()
    assert content.startswith(b"\x89PNG\r\n\x1a\n"), path
    assert struct.unpack("!II", content[16:24]) == (viewport, 900), path
    assert len(content) >= 15000, f"Suspiciously empty screenshot: {path}"
    handle = create(str(path).encode())
    try:
        assert status(handle) == 0 and stride(handle) == viewport * 4, path
        return string_at(read(handle), viewport * 900 * 4)
    finally:
        destroy(handle)

def geometry(role, viewport):
    code = "app" if role == "implementation" else "prototype"
    lines = (root / f"{code}-{viewport}.log").read_text().splitlines()
    return json.loads(next(line for line in reversed(lines) if line.startswith('{"width":')))

measurements = []
sections = []
for viewport in VIEWS:
    baseline = geometry("prototype", viewport)
    current = geometry("implementation", viewport)
    assert baseline["height"] == current["height"] == 900
    assert baseline["width"] == current["width"] == viewport and current["overflow"] == 0
    for key in ("topbar","paper"):
        assert abs(baseline[key] - current[key]) <= 2, (viewport, key, baseline[key], current[key])
    left, right = [[float(value.removesuffix("px")) for value in item["columns"].split()] for item in (baseline, current)]
    assert len(left) == len(right) and max(abs(a-b) for a,b in zip(left,right)) <= 2, viewport
    entries = []
    for scene, title in SCENES.items():
        filename = f"{viewport}-{scene}.png"
        reference = pixels(root / "prototype" / filename, viewport)
        implementation = pixels(root / "implementation" / filename, viewport)
        different = sum(
            max(abs(a-c), abs(b-d), abs(e-f)) > 24
            for a,b,e,c,d,f in zip(reference[0::4],reference[1::4],reference[2::4],implementation[0::4],implementation[1::4],implementation[2::4])
        )
        pct = round(100*different/(viewport*900), 2)
        measurements.append({"viewport": viewport, "page": scene, "pixels_over_rgb_24_pct": pct})
        entries.append(
            f'<section id="{viewport}-{scene}"><h3>{escape(title)}</h3><p>RGB 通道差超过 24 的像素占 {pct:.2f}%</p>'
            f'<div class="pair"><figure><figcaption>原型</figcaption><a href="prototype/{filename}">'
            f'<img loading="lazy" src="prototype/{filename}" alt="原型 {escape(title)}"></a></figure>'
            f'<figure><figcaption>React 实现</figcaption><a href="implementation/{filename}">'
            f'<img loading="lazy" src="implementation/{filename}" alt="React 实现 {escape(title)}"></a></figure></div></section>'
        )
    links = " · ".join(f'<a href="#{viewport}-{scene}">{title}</a>' for scene,title in SCENES.items())
    sections.append(f"<h2>{viewport} × 900</h2><p>{links}</p><p>工作台列宽 {current['columns']}，纸面 {current['paper']:.1f} px，顶栏 {current['topbar']:.0f} px。</p>" + "".join(entries))
(root / "pixels.json").write_text(json.dumps(measurements, indent=2, ensure_ascii=False) + "\n")
(root / "index.html").write_text("""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>LawVerify 原型对照</title><style>
body{max-width:1500px;margin:30px auto;padding:0 18px;color:#202227;background:#f5f7fb;font:15px/1.5 system-ui,sans-serif}
h2{margin-top:3rem}.pair{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}figure{margin:0}img{display:block;width:100%;height:auto;border:1px solid #d1daea}
figcaption{font-weight:600;margin:0 0 6px}section{margin:1rem 0 2rem}a{color:#173a85}
</style></head><body><h1>LawVerify 原型对照</h1>
<p>同一 WebKitGTK 环境、相同内置样本及视口。点击图片查看原尺寸。像素差异用于定位复核，包含文书字体与换行差异。</p>
""" + "".join(sections) + "</body></html>\n", encoding="utf-8")
print(f"{len(measurements)} screenshot pairs checked; viewport, columns, paper and topbar matched.")
