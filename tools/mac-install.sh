set -euo pipefail
mode="$1"
mount="$RUNNER_TEMP/probe-mount-$mode"
dest="$RUNNER_TEMP/probe-install-$mode"
mkdir -p "$mount" "$dest"
test -d /System/Library/Frameworks/WebKit.framework
set +e
curl --silent --show-error --head --max-time 8 https://github.com/ >/dev/null 2>"evidence/mac-$mode-network.txt"
network_status=$?
set -e
if [ "$mode" = offline ]; then test "$network_status" -ne 0; else test "$network_status" -eq 0; fi
echo "$network_status" > "evidence/mac-$mode-network-status.txt"
hdiutil attach -quiet -readonly -nobrowse -mountpoint "$mount" evidence/mac.dmg
trap 'hdiutil detach -quiet "$mount" || true' EXIT
app="$dest/LawVerify Runtime Probe.app"
ditto "$mount/LawVerify Runtime Probe.app" "$app"
name="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleExecutable' "$app/Contents/Info.plist")"
echo "Installed executable from Info.plist: $name"
executable="$app/Contents/MacOS/$name"
test -x "$executable"
export LAWVERIFY_WEBVIEW_PROBE_RESULT="$PWD/evidence/mac-$mode-rendered.txt"
perl -e 'alarm shift; exec { $ARGV[0] } @ARGV or die $!' 35 "$executable" >"evidence/mac-$mode-app.log" 2>&1
test -s "$LAWVERIFY_WEBVIEW_PROBE_RESULT"
grep -q AppleWebKit "$LAWVERIFY_WEBVIEW_PROBE_RESULT"
