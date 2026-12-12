#!/usr/bin/env bash
set -Eeuo pipefail

repo="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$repo"
work="$repo/.work/app/macos-release"
image="$work/image"
out="$work/out"
evidence="$work/evidence"
mount="$work/mount"
mkdir -p "$image" "$out" "$evidence" "$mount"
exec > >(tee "$evidence/package.log") 2>&1
phase=preflight
report_failure() {
  local status="$1" line="$2"
  printf '::error title=macOS package failure::%s failed at package.sh:%s (exit %s)\n' "$phase" "$line" "$status"
}
trap 'report_failure "$?" "$LINENO"' ERR

arch="${RELEASE_ARCH:?Expected arm64 or x64}"
case "$arch:$(uname -m)" in
  arm64:arm64) machine=arm64 ;;
  x64:x86_64) machine=x86_64 ;;
  *) printf 'The runner does not match the requested architecture.\n' >&2; exit 1 ;;
esac
version="$(node -p 'require("./app/package.json").version')"
test "$version" = "$(node -p 'require("./app/src-tauri/tauri.conf.json").version')"
xcodebuild -version
export CI=true
export CARGO_TARGET_DIR="$work/target"
export HF_HUB_DISABLE_XET=1
export PYTHONDONTWRITEBYTECODE=1

echo "::group::Build the native app and Go sidecar"
phase=native-build
(cd app && npx --yes --package '@tauri-apps/cli@2.13.0' tauri build --bundles app \
  --config '{"bundle":{"active":true,"macOS":{"minimumSystemVersion":"15.0"}}}' --no-sign -- --locked)
mv "$CARGO_TARGET_DIR/release/bundle/macos/LawVerify.app" "$image/LawVerify.app"
app="$image/LawVerify.app"
resources="$app/Contents/Resources"
entry="$app/Contents/MacOS/lawverify-desktop"
test -x "$entry"
mkdir -p "$resources/parser/worker" "$resources/runtime/verification/web/static" "$resources/runtime/models"
touch "$resources/runtime/verification/web/static/.gitkeep"
(cd server && go build -trimpath -o "$resources/lawverify-server" ./cmd/lawverify-server)
cp parser/worker/*.py parser/worker/LICENSE.docling "$resources/parser/worker/"
cp deploy/desktop/lawverify_service.py "$resources/runtime/verification/"
cp parser/worker/LICENSE.docling "$resources/runtime/verification/DOCLING-LICENSE"
echo "::endgroup::"

echo "::group::Install the architecture-specific Python runtime"
phase=python-runtime
runtime="$resources/runtime/python"
verification="$resources/runtime/verification"
case "$arch" in
  arm64)
    export UV_PYTHON_INSTALL_DIR="$work/python-home"
    uv python install 3.11.14 --no-bin
    managed="$(uv python find --managed-python 3.11.14)"
    ditto "$(dirname "$(dirname "$managed")")" "$runtime"
    test "$("$runtime/bin/python3" -c 'import sys; print(sys.prefix)')" = "$runtime"
    # 安装目标是应用内的独立副本，uv 保留的管理标记不适用于该目录。
    UV_LINK_MODE=copy uv --no-cache pip install --break-system-packages --python "$runtime/bin/python3" \
      -r parser/requirements.txt 'torchvision==0.24.1' 'docling-parse==7.28.0' 'opencv-python-headless==5.1.0.95' \
      'fastapi==0.136.1' 'starlette==1.10.0' 'uvicorn==0.47.0' ;;
  x64)
    # Conda-forge ships the matching native packages unavailable as Intel PyPI wheels.
    micromamba create --yes --prefix "$runtime" --channel conda-forge --strict-channel-priority \
      'python=3.11' 'pytorch=2.9.1=cpu_generic*' 'torchvision=0.24.1=cpu*' \
      'docling-parse=7.28.0' 'numpy=2.4.6' pip
    "$runtime/bin/python3" -m pip install --no-cache-dir -r parser/requirements.txt \
      'torchvision==0.24.1' 'docling-parse==7.28.0' 'opencv-python-headless==5.1.0.95' \
      'fastapi==0.136.1' 'starlette==1.10.0' 'uvicorn==0.47.0' ;;
esac
python="$runtime/bin/python3"
test -x "$python"
"$python" -c 'import platform, sys, torch; assert platform.machine() == sys.argv[1]; assert torch.__version__.split("+")[0] == "2.9.1"; print(sys.version, torch.__version__)' "$machine"
PYTHONPATH="$repo/parser" "$python" -m unittest discover -s tests/modules/docling
echo "::endgroup::"

echo "::group::Fetch and verify offline resources"
phase=offline-resources
base=https://raw.githubusercontent.com/seabree-12/docling/9f2425ea0ad334ddb5f1e1272feaf9ce3f2ccedb/web
while read -r digest filename; do
  curl --silent --show-error --fail --location --retry 3 "$base/$filename" --output "$verification/web/$filename"
done < scripts/macos/verification-sources.sha256
(cd "$verification/web" && shasum -a 256 -c "$repo/scripts/macos/verification-sources.sha256")
"$python" -B - "$verification" <<'PY'
import sys

sys.path.insert(0, sys.argv[1])
from web.provenance import create_app

create_app()
print("The bundled verification service can initialize all routes.")
PY

downloads="$work/model-downloads"
mkdir -p "$downloads"
"$python" "$runtime/bin/docling-tools" models download layout tableformer -o "$downloads/docling"
"$python" "$runtime/bin/docling-tools" models download rapidocr --rapidocr-backend-lang torch:ch -o "$downloads/ocr"
"$python" - "$downloads/e5" <<'PY'
from huggingface_hub import snapshot_download
import sys
snapshot_download(
    "intfloat/multilingual-e5-small",
    revision="614241f622f53c4eeff9890bdc4f31cfecc418b3",
    allow_patterns=["config.json", "tokenizer_config.json", "tokenizer.json", "model.safetensors"],
    local_dir=sys.argv[1],
)
PY
models="$resources/runtime/models"
while read -r digest relative; do
  mkdir -p "$(dirname "$models/$relative")"
  cp "$downloads/$relative" "$models/$relative"
done < scripts/macos/offline-models.sha256
(cd "$models" && shasum -a 256 -c "$repo/scripts/macos/offline-models.sha256")
echo "::endgroup::"

identity=-
keychain=
sign=(--timestamp=none)
status=ad-hoc
launch_pid=
attached=false
cleanup() {
  if [[ -n "$launch_pid" ]]; then kill -TERM "$launch_pid" 2>/dev/null || true; wait "$launch_pid" 2>/dev/null || true; fi
  if [[ "$attached" = true ]]; then hdiutil detach "$mount" || true; fi
  if [[ -n "$keychain" ]]; then security delete-keychain "$keychain" || true; fi
}
trap cleanup EXIT

if [[ -n "${MAC_CSC_LINK:-}" && -n "${MAC_CSC_KEY_PASSWORD:-}" ]]; then
  phase=signing-identity
  keychain="$RUNNER_TEMP/lawverify-signing.keychain-db"
  password="$(openssl rand -hex 24)"
  echo "::add-mask::$password"
  security create-keychain -p "$password" "$keychain"
  security unlock-keychain -p "$password" "$keychain"
  security set-keychain-settings -lut 3600 "$keychain"
  certificate="$RUNNER_TEMP/lawverify-signing.p12"
  (umask 077; "$python" -c 'import base64, os, sys; open(sys.argv[1], "wb").write(base64.b64decode(os.environ["MAC_CSC_LINK"].split(",")[-1]))' "$certificate")
  security import "$certificate" -k "$keychain" -P "$MAC_CSC_KEY_PASSWORD" -T /usr/bin/codesign
  rm -f "$certificate"
  security set-key-partition-list -S apple-tool:,apple: -s -k "$password" "$keychain" >/dev/null
  identity="$(security find-identity -v -p codesigning "$keychain" | awk '/Developer ID Application/ {print $2; exit}')"
  [[ -n "$identity" ]]
  sign=(--keychain "$keychain" --timestamp --options runtime)
  status=developer-id
fi

echo "::group::Sign the app and assemble its disk image"
phase=dmg-build
# All nested native libraries and executables need the same signing identity.
"$python" - "$resources" <<'PY' > "$work/mach-files"
import sys
from pathlib import Path
native = {bytes.fromhex(x) for x in ("feedface", "cefaedfe", "feedfacf", "cffaedfe", "cafebabe", "bebafeca", "cafebabf", "bfbafeca")}
for file in Path(sys.argv[1]).rglob("*"):
    if file.is_file() and not file.is_symlink():
        with file.open("rb") as stream:
            if stream.read(4) in native:
                sys.stdout.buffer.write(bytes(file) + b"\0")
PY
while IFS= read -r -d '' file; do
  codesign --force --sign "$identity" "${sign[@]}" "$file"
done < "$work/mach-files"
codesign --force --sign "$identity" "${sign[@]}" "$app"
codesign --verify --deep --strict "$app"
ln -s /Applications "$image/Applications"
name="LawVerify-Mac-$version-$arch.dmg"
dmg="$out/$name"
hdiutil create -fs HFS+ -volname "LawVerify" -srcfolder "$image" -format UDZO -imagekey zlib-level=9 "$dmg"
if [[ "$status" = developer-id ]]; then
  codesign --force --sign "$identity" --keychain "$keychain" --timestamp "$dmg"
fi
echo "::endgroup::"

echo "::group::Verify the disk image and installed app"
phase=installed-app-verification
hdiutil verify "$dmg"
hdiutil attach "$dmg" -readonly -nobrowse -mountpoint "$mount"
attached=true
test "$(readlink "$mount/Applications")" = /Applications
installed="$work/Installed LawVerify/LawVerify.app"
mkdir -p "$(dirname "$installed")"
ditto "$mount/LawVerify.app" "$installed"
hdiutil detach "$mount"
attached=false
codesign --verify --deep --strict "$installed"
/usr/libexec/PlistBuddy -c 'Print CFBundleIdentifier' "$installed/Contents/Info.plist" | grep -Fx com.lawverify.desktop
/usr/libexec/PlistBuddy -c 'Print CFBundleShortVersionString' "$installed/Contents/Info.plist" | grep -Fx "$version"
/usr/libexec/PlistBuddy -c 'Print LSMinimumSystemVersion' "$installed/Contents/Info.plist" | grep -Fx '15.0'
test "$(lipo -archs "$installed/Contents/MacOS/lawverify-desktop")" = "$machine"
test "$(lipo -archs "$installed/Contents/Resources/lawverify-server")" = "$machine"
(cd "$installed/Contents/Resources/runtime/models" && shasum -a 256 -c "$repo/scripts/macos/offline-models.sha256")
export HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1
"$installed/Contents/Resources/runtime/python/bin/python3" -B scripts/macos/smoke.py "$installed" "$evidence"
"$installed/Contents/MacOS/lawverify-desktop" > "$evidence/native-startup.log" 2>&1 &
launch_pid=$!
ready=false
for attempt in $(seq 1 80); do
  kill -0 "$launch_pid"
  if grep -q '文书核验服务已就绪' "$evidence/native-startup.log"; then ready=true; break; fi
  sleep 1
done
cat "$evidence/native-startup.log"
test "$ready" = true
kill -TERM "$launch_pid"
wait "$launch_pid" || true
launch_pid=
echo "::endgroup::"

if [[ "$status" = developer-id && -n "${APPLE_ID:-}" && -n "${APPLE_APP_SPECIFIC_PASSWORD:-}" && -n "${APPLE_TEAM_ID:-}" ]]; then
  phase=apple-notarization
  xcrun notarytool submit "$dmg" --apple-id "$APPLE_ID" --password "$APPLE_APP_SPECIFIC_PASSWORD" \
    --team-id "$APPLE_TEAM_ID" --wait --timeout 20m --output-format json | tee "$evidence/notarization.json"
  test "$("$python" -c 'import json,sys; print(json.load(open(sys.argv[1]))["status"])' "$evidence/notarization.json")" = Accepted
  xcrun stapler staple "$dmg"
  xcrun stapler validate "$dmg"
  hdiutil verify "$dmg"
  spctl --assess --type open --context context:primary-signature --verbose "$dmg"
  status=notarized
fi
(cd "$out" && shasum -a 256 "$name" > "$name.sha256" && shasum -a 256 -c "$name.sha256")
printf 'macOS %s, version %s, signing status %s, source %s\n' "$arch" "$version" "$status" "$(git rev-parse HEAD)" \
  | tee "$out/$name.build.txt"
