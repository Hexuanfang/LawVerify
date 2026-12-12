use std::{env, path::PathBuf, process::Command};

fn main() {
    if env::var("CARGO_CFG_TARGET_OS").as_deref() == Ok("windows") {
        build_windows_picker();
    }
    tauri_build::build()
}

fn build_windows_picker() {
    assert_eq!(env::var("CARGO_CFG_TARGET_ENV").as_deref(), Ok("msvc"), "Windows 构建需要 MSVC 工具链");
    println!("cargo:rerun-if-env-changed=VCToolsInstallDir");
    println!("cargo:rerun-if-env-changed=WindowsSdkDir");
    println!("cargo:rerun-if-changed=native/picker.cpp");
    println!("cargo:rerun-if-changed=native/material-preview.hpp");
    println!("cargo:rerun-if-changed=native/build-picker.cmd");
    let object = PathBuf::from(env::var_os("OUT_DIR").expect("missing OUT_DIR")).join("lawverify_picker.obj");

    let status = if env::var_os("VCToolsInstallDir").is_some() && env::var_os("WindowsSdkDir").is_some() {
        let mut output_option = std::ffi::OsString::from("/Fo");
        output_option.push(&object);
        Command::new("cl.exe")
            .args(["/nologo", "/c", "/O2", "/Zl", "/utf-8", "/EHsc", "/std:c++17"])
            .arg(output_option)
            .arg("native/picker.cpp")
            .status()
    } else {
        let installer = PathBuf::from(env::var_os("ProgramFiles(x86)").expect("找不到 Visual Studio Installer"))
            .join("Microsoft Visual Studio/Installer/vswhere.exe");
        let output = Command::new(installer)
            .args(["-utf8", "-latest", "-products", "*", "-requires", "Microsoft.VisualStudio.Component.VC.Tools.x86.x64", "-find", r"VC\Auxiliary\Build\vcvarsall.bat"])
            .output()
            .expect("找不到 Visual Studio C++ Build Tools");
        let vcvars = String::from_utf8(output.stdout).expect("无法读取 Visual Studio 路径");
        let vcvars = vcvars.trim();
        assert!(output.status.success() && !vcvars.is_empty(), "缺少 Visual Studio C++ Build Tools");
        let arch = match env::var("CARGO_CFG_TARGET_ARCH").as_deref() {
            Ok("x86") => "x86",
            Ok("x86_64") => "x64",
            Ok("aarch64") => "x64_arm64",
            _ => panic!("无法识别 Windows 目标架构"),
        };
        Command::new("cmd.exe")
            .args(["/d", "/c", r"native\build-picker.cmd"])
            .env("LAWVERIFY_VCVARS", vcvars)
            .env("LAWVERIFY_MSVC_ARCH", arch)
            .env("LAWVERIFY_PICKER_OBJ", &object)
            .status()
    }.expect("无法启动 MSVC");
    assert!(status.success(), "Windows 文件选择器编译失败");
    println!("cargo:rustc-link-arg={}", object.display());
    println!("cargo:rustc-link-lib=ole32");
    println!("cargo:rustc-link-lib=windowsapp");
}
