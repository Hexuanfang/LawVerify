"""可选的本机 Windows OCR 观察值，利用不同识别引擎核验难读中文区域。"""
import json
import os
from pathlib import Path
import re
from statistics import median
import subprocess
from tempfile import TemporaryDirectory

from PIL import Image

from .hybrid_regions import Line, box, union

_SCRIPT = r"""
$ErrorActionPreference='Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null=[Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
$null=[Windows.Graphics.Imaging.SoftwareBitmap,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
$null=[Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]
$null=[Windows.Media.Ocr.OcrResult,Windows.Foundation,ContentType=WindowsRuntime]
$null=[Windows.Globalization.Language,Windows.Foundation,ContentType=WindowsRuntime]
$asTask=[System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
} | Select-Object -First 1
function Await($operation,$type) {
    $task=$asTask.MakeGenericMethod($type).Invoke($null,@($operation))
    $task.Wait(); $task.Result
}
$language=[Windows.Globalization.Language]::new('zh-Hans-CN')
$engine=[Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($language)
if($null -eq $engine){ Write-Output '[]'; exit 0 }
$file=[System.IO.File]::OpenRead($env:HYBRID_WITNESS_IMAGE)
$stream=[System.IO.WindowsRuntimeStreamExtensions]::AsRandomAccessStream($file)
$bitmap=$null
try {
    $decoder=Await ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $bitmap=Await ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
    $result=Await ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
    $lines=@(foreach($line in $result.Lines){
        $words=@(foreach($word in $line.Words){
            $b=$word.BoundingRect
            @{text=$word.Text; rect=@($b.X,$b.Y,($b.X+$b.Width),($b.Y+$b.Height))}
        })
        @{words=$words}
    })
    ConvertTo-Json -InputObject $lines -Depth 5 -Compress
} finally {
    if($null -ne $bitmap){$bitmap.Dispose()}
    $stream.Dispose();$file.Dispose()
}
"""


def chinese_text(text: str) -> bool:
    cjk=sum("\u3400"<=char<="\u9fff" for char in text)
    letters=sum(char.isalpha() for char in text)
    return cjk>=12 and cjk>=.25*max(letters,1)


def read_chinese(image: Image.Image) -> list[Line]:
    if os.name!="nt": return []
    shell=Path(os.environ.get("SystemRoot",r"C:\Windows"))/"System32/WindowsPowerShell/v1.0/powershell.exe"
    if not shell.is_file(): return []
    image=image.copy()
    image.thumbnail((3500,3500))
    with TemporaryDirectory(prefix="hybrid-windows-ocr-") as folder:
        path=Path(folder)/"region.png"
        image.convert("RGB").save(path,"PNG")
        env={key:value for key,value in os.environ.items() if key.upper() in ("SYSTEMROOT","WINDIR","PATH","TEMP","TMP","USERPROFILE","LOCALAPPDATA","APPDATA")}
        env["HYBRID_WITNESS_IMAGE"]=str(path)
        try:
            response=subprocess.run([str(shell),"-NoProfile","-NonInteractive","-Command",_SCRIPT],
                                    env=env,capture_output=True,timeout=25,creationflags=subprocess.CREATE_NO_WINDOW)
            if response.returncode: return []
            rows=json.loads(response.stdout.decode("utf-8-sig"))
        except (subprocess.TimeoutExpired,OSError,ValueError): return []
    result=[]
    for raw in rows:
        words=[]
        for word in raw.get("words",[]):
            try:
                l,t,r,b=word["rect"]
                bounds=box((l/image.width,t/image.height,r/image.width,b/image.height))
            except (ValueError,KeyError,TypeError):continue
            if word.get("text","").strip():words.append(Line(bounds,word["text"],True))
        if not words:continue
        # WinRT 一行可能跨若干列；按真实横向间隔分开，保留可独立对齐的原件框。
        tolerance=max(.008,median(w.bbox[3]-w.bbox[1] for w in words)*image.height/image.width*1.6)
        groups=[]
        for word in sorted(words,key=lambda w:w.bbox[0]):
            if not groups or word.bbox[0]-groups[-1][-1].bbox[2]>tolerance:groups.append([])
            groups[-1].append(word)
        for group in groups:
            value=" ".join(w.text for w in group)
            # Windows 中文识别器会在单字间插入空格；保留西文词间距而恢复中文标签和日期分隔。
            value=re.sub(r"(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])","",value)
            value=re.sub(r"(?<=\d)\s+(?=[年月日])|(?<=[年月])\s+(?=\d)","",value)
            result.append(Line(union(w.bbox for w in group),value,True))
    return result
