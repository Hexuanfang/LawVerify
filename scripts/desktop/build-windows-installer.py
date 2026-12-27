"""Build a per-user Windows installer from an independently verified desktop bundle."""
import argparse
import hashlib
import json
from pathlib import Path, PureWindowsPath
import re
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[2]
WORK = ROOT / ".work" / "app"


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verify(folder, expected):
    actual = {}
    for item in folder.rglob("*"):
        if item.is_symlink() or item.is_junction():
            raise ValueError(f"Unexpected link in bundle: {item}")
        if item.is_file():
            actual[item.relative_to(folder).as_posix()] = sha256(item)
    if actual != expected:
        raise ValueError("Desktop bundle differs from the verified manifest")


def removal_list(files, destination):
    folders = set()
    lines = []
    for name in sorted(files):
        path = PureWindowsPath(name)
        if path.is_absolute() or ".." in path.parts or any(char in name for char in '$"\r\n'):
            raise ValueError(f"Unsupported package path: {name}")
        lines.append(f'Delete "${{REMOVE_ROOT}}\\{path}"')
        folders.update(folder for folder in path.parents if folder.parts)
    for folder in sorted(folders, key=lambda p: (-len(p.parts), str(p))):
        lines.append(f'RMDir "${{REMOVE_ROOT}}\\{folder}"')
    destination.write_text("\n".join(lines) + "\n", encoding="utf-8-sig")


def sign(path, options):
    subprocess.run([options.signtool, "sign", "/sha1", options.thumbprint, "/fd", "SHA256",
                    "/tr", options.timestamp, "/td", "SHA256", path], check=True)
    subprocess.run([options.signtool, "verify", "/pa", "/all", "/tw", path], check=True)
    subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                    "$s=Get-AuthenticodeSignature -LiteralPath '" + str(path).replace("'", "''") +
                    "'; if ($s.Status -ne 'Valid' -or !$s.TimeStamperCertificate) { exit 1 }"], check=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("manifest", type=Path)
    parser.add_argument("--makensis", type=Path, required=True)
    parser.add_argument("--signtool", type=Path)
    parser.add_argument("--thumbprint")
    parser.add_argument("--timestamp")
    options = parser.parse_args()
    signed = bool(options.thumbprint)
    if any((options.signtool, options.timestamp, options.thumbprint)) and not (
            options.signtool and options.timestamp and re.fullmatch(r"[a-fA-F0-9]{40}", options.thumbprint or "")):
        parser.error("Signing requires signtool, a certificate thumbprint and a timestamp service")
    manifest = json.loads(options.manifest.read_text("utf8"))
    source = Path(manifest["candidate"]).resolve(strict=True)
    if not source.is_relative_to(WORK):
        raise ValueError("Expected a desktop build in .work/app")
    config = json.loads((ROOT / "app/src-tauri/tauri.conf.json").read_text("utf8"))
    version = config["version"]
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        raise ValueError("Unsupported version")
    files = manifest["package"]
    verify(source, files)
    work = Path(tempfile.mkdtemp(prefix="setup-", dir=WORK))
    print(work, flush=True)
    package = source
    if signed:
        package = work / "payload"
        shutil.copytree(source, package)
        client = package / "lawverify-desktop.exe"
        sign(client, options)
        files["lawverify-desktop.exe"] = sha256(client)
        verify(package, files)
    removal = work / "remove.nsh"
    removal_list(files, removal)
    name = f"LawVerify-Setup-{version}{'' if signed else '-unsigned'}.exe"
    output = work / name
    settings = {"PAYLOAD": package, "OUTPUT": output, "VERSION": version, "REMOVAL": removal,
                "ICON": ROOT / "app/src-tauri/icons/icon.ico",
                "SIZE_KB": (sum((package / name).stat().st_size for name in files) + 1023) // 1024}
    command = [options.makensis, "/V2", "/INPUTCHARSET", "UTF8",
               *(f"/D{key}={value}" for key, value in settings.items()), Path(__file__).with_name("windows-installer.nsi")]
    subprocess.run(command, cwd=work, check=True)
    if signed:
        sign(output, options)
    digest = sha256(output)
    (work / (name + ".sha256")).write_text(f"{digest}  {name}\n", encoding="ascii")
    report = {"version": version, "platform": "win32", "arch": "x64", "channel": "stable" if signed else "test",
              "file": name, "bytes": output.stat().st_size, "sha256": digest, "package": files}
    (work / "installer.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), "utf8")
    print(output, digest, flush=True)


if __name__ == "__main__":
    main()
