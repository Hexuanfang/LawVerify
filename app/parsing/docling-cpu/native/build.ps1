$ErrorActionPreference = "Stop"
$dest=New-Item -ItemType Directory -Path (Join-Path $PSScriptRoot ("build-"+[guid]::NewGuid()))
Push-Location $dest.FullName
try {
    $flags=@("/nologo","/I$PSScriptRoot","/std:c++17","/utf-8","/O2","/MD","/EHsc","/arch:AVX2","/fp:precise","/W4","/LD")
    & lib.exe /nologo "/def:$PSScriptRoot/round19/iomp.def" /machine:x64 /out:torchomp.lib
    if ($LASTEXITCODE) {throw "OpenMP import library failed"}
    foreach($source in "round18/native","round19/front","round20/rec","round19/layout","round20/point"){
        $name=Split-Path $source -Leaf
        if ($name -eq "native") {$name="packed"}
        if ($name -in "point","layout") {
            & cl.exe @flags /openmp "$PSScriptRoot/$source.cpp" torchomp.lib /link /nodefaultlib:vcomp.lib "/OUT:$name.dll"
        } else {
            & cl.exe @flags "$PSScriptRoot/$source.cpp" /link "/OUT:$name.dll"
        }
        if ($LASTEXITCODE) {throw "Build failed for $name"}
    }
    Get-FileHash *.dll
} finally {Pop-Location}
