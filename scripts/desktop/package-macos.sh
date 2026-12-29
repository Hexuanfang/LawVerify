#!/usr/bin/env bash
set -euo pipefail

arch="$1"
case "$arch" in
    arm64) machine=arm64 ;;
    x64) machine=x86_64 ;;
    *) exit 2 ;;
esac
test "$(uname -m)" = "$machine"
repo="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$repo"
work="$repo/.work/app/macos-release"
out="$work/out"
verification="$work/verification"
image="$work/image"
mount="$work/mount"
mkdir -p "$image" "$out" "$verification" "$mount"
exec > >(tee "$verification/package.log") 2>&1
trap 'hdiutil detach "$mount" >/dev/null 2>&1 || true' EXIT
export CARGO_TARGET_DIR="$work/cargo-target"
export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 HF_HUB_DISABLE_TELEMETRY=1
export UV_PYTHON_INSTALL_DIR="$work/python-home"
export UV_LINK_MODE=copy

echo "::group::Build the native app"
(cd app && npx --yes --package '@tauri-apps/cli@2.13.0' tauri build --bundles app \
    --config '{"bundle":{"active":true,"macOS":{"minimumSystemVersion":"15.0"}}}' --no-sign -- --locked)
mv "$CARGO_TARGET_DIR/release/bundle/macos/LawVerify.app" "$image/LawVerify.app"
app="$image/LawVerify.app"
resources="$app/Contents/Resources"
entry="$app/Contents/MacOS/lawverify-desktop"
test "$(lipo -archs "$entry")" = "$machine"
test "$(/usr/libexec/PlistBuddy -c 'Print CFBundleShortVersionString' "$app/Contents/Info.plist")" = 0.4.2
test "$(/usr/libexec/PlistBuddy -c 'Print CFBundleIdentifier' "$app/Contents/Info.plist")" = com.lawverify.desktop
echo "::endgroup::"

echo "::group::Install the architecture-specific native and retrieval runtimes"
uv python install 3.13.14 --no-bin
managed="$(uv python find --managed-python 3.13.14)"
managed_root="$(dirname "$(dirname "$managed")")"
runtime="$work/retrieval-runtime"
harness="$work/harness-runtime"
ditto "$managed_root" "$harness"
uv --no-cache pip install --break-system-packages --python "$harness/bin/python3" \
    --require-hashes -r app/harness/requirements-service.txt
if [[ "$arch" == arm64 ]]; then
    ditto "$managed_root" "$runtime"
    uv --no-cache pip install --break-system-packages --python "$runtime/bin/python3" \
        --no-deps -r scripts/desktop/macos-runtime-requirements.txt \
        'numpy==2.5.5' 'docling-parse==7.28.0' 'onnxruntime==1.31.0'
else
    micromamba create --yes --prefix "$runtime" --channel conda-forge --strict-channel-priority \
        'python=3.13' 'docling-parse=7.28.0' 'onnxruntime=1.22.2' 'numpy=2.5.5' pip
    uv --no-cache pip install --break-system-packages --python "$runtime/bin/python3" \
        --no-deps -r scripts/desktop/macos-runtime-requirements.txt
fi
python="$runtime/bin/python3"
"$python" -B -c 'import platform, sys, numpy, onnxruntime, docling_parse, cv2, docx, pptx, openpyxl; assert platform.machine()==sys.argv[1]; print(sys.version, onnxruntime.__version__, numpy.__version__)' "$machine"
"$harness/bin/python3" -B -c 'import platform, sys, fastapi, uvicorn; assert platform.machine()==sys.argv[1]; print(sys.version)' "$machine"
uv pip freeze --python "$python" > "$verification/retrieval-requirements.txt"
uv pip freeze --python "$harness/bin/python3" > "$verification/harness-requirements.txt"
uv pip check --python "$python"
uv pip check --python "$harness/bin/python3"
echo "::endgroup::"

echo "::group::Stage thin package with native Docling and model manifest"
bundle="$resources/local-evidence-cpu"
"$python" -I -B scripts/desktop/compile-python-release.py app "$bundle" --harness-python "$harness/bin/python3"
engine="$bundle/parsing/docling-cpu"
mkdir -p "$engine"
"$python" -I -B scripts/desktop/stage-python-runtime.py "$runtime" "$engine/runtime" \
    --docling-source app/parsing/docling-cpu/docling
cp app/parsing/docling-cpu/LICENSE "$engine/"
mv "$harness" "$bundle/harness/runtime"
cp app/review-upgrade.json "$bundle/"
cp scripts/desktop/macos-model-manifest.json "$bundle/desktop_backend/model-assets.json"
test ! -d "$bundle/retrieval/models"
test ! -d "$engine/models"
test ! -e "$engine/docling/pipeline/standard_pdf_pipeline.py"
if [[ "$arch" == x64 ]]; then
    # Preserve the CA bundle used by the relocatable Conda interpreter.
    mkdir -p "$engine/runtime/ssl"
    if [[ ! -f "$engine/runtime/ssl/cacert.pem" ]]; then
        ca="$("$python" -I -B -c 'import certifi; print(certifi.where())')"
        cp -L "$ca" "$engine/runtime/ssl/cacert.pem"
    fi
fi
echo "::endgroup::"

echo "::group::Ad hoc sign and create DMG"
python="$engine/runtime/bin/python3"
"$python" -B - "$resources" <<'PY' > "$work/mach-files"
import sys
from pathlib import Path
magic = {bytes.fromhex(value) for value in ("feedface", "cefaedfe", "feedfacf", "cffaedfe", "cafebabe", "bebafeca", "cafebabf", "bfbafeca")}
for path in sorted(Path(sys.argv[1]).rglob("*")):
    if path.is_file() and not path.is_symlink():
        with path.open("rb") as stream:
            if stream.read(4) in magic:
                print(path)
PY
while IFS= read -r file; do
    codesign --force --sign - --timestamp=none "$file"
done < "$work/mach-files"
codesign --force --sign - --timestamp=none "$app"
codesign --verify --deep --strict "$app"
ln -s /Applications "$image/Applications"
name="LawVerify-Mac-0.4.2-$arch-unsigned.dmg"
dmg="$out/$name"
hdiutil create -fs HFS+ -volname LawVerify -srcfolder "$image" -format UDZO -imagekey zlib-level=6 "$dmg"
hdiutil verify "$dmg"
hdiutil attach "$dmg" -readonly -nobrowse -mountpoint "$mount"
mkdir -p "$work/Installed Applications"
installed="$work/Installed Applications/LawVerify.app"
ditto "$mount/LawVerify.app" "$installed"
hdiutil detach "$mount"
codesign --verify --deep --strict "$installed"
test "$(lipo -archs "$installed/Contents/MacOS/lawverify-desktop")" = "$machine"
test "$(/usr/libexec/PlistBuddy -c 'Print CFBundleShortVersionString' "$installed/Contents/Info.plist")" = 0.4.2
echo "::endgroup::"

echo "::group::Verify actual mounted and installed app"
installed_bundle="$installed/Contents/Resources/local-evidence-cpu"
installed_python="$installed_bundle/parsing/docling-cpu/runtime/bin/python3"
export LAWVERIFY_MODEL_CACHE_DIR="$work/model-cache"
"$installed_python" -I -B scripts/desktop/smoke-macos-release.py "$installed" "$machine" "$work"
"$installed_python" -I -B tests/modules/desktop-packaging/check_mac_account.py "$installed_bundle" --simulate-handshake-eof > "$verification/account-smoke.json"
codesign --verify --deep --strict "$installed"
(cd "$out" && shasum -a 256 "$name" > "$name.sha256")
echo "::endgroup::"
