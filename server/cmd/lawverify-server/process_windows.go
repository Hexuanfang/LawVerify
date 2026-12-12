package main

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
	"unsafe"
)

var globalMemoryStatusEx = syscall.NewLazyDLL("kernel32.dll").NewProc("GlobalMemoryStatusEx")

func scanMemoryAllowsSecondWorker(starting bool) bool {
	// Windows 的 AvailPageFile 表示当前进程还能提交的内存，包括分页文件提供的余量。
	var status struct {
		length, load                             uint32
		totalPhysical, availablePhysical         uint64
		totalCommit, availableCommit             uint64
		totalVirtual, availableVirtual, extended uint64
	}
	status.length = uint32(unsafe.Sizeof(status))
	ok, _, _ := globalMemoryStatusEx.Call(uintptr(unsafe.Pointer(&status)))
	if ok == 0 {
		return false
	}
	const gib = 1 << 30
	if starting {
		return status.availablePhysical >= 2*gib && status.availableCommit >= 6*gib
	}
	return status.availablePhysical >= gib && status.availableCommit >= 2*gib
}

func configureWorkerCommand(command *exec.Cmd) {
	const createNoWindow = 0x08000000
	command.SysProcAttr = &syscall.SysProcAttr{HideWindow: true, CreationFlags: createNoWindow}

	// TableFormer 会用正斜杠拼接模型文件名，Windows 扩展路径不接受这种写法。
	const modelDir = "LAWVERIFY_DOCLING_MODEL_DIR"
	path, extended := strings.CutPrefix(os.Getenv(modelDir), `\\?\`)
	if !extended {
		return
	}
	if len(path) >= 4 && strings.EqualFold(path[:4], `UNC\`) {
		path = `\\` + path[4:]
	}
	if filepath.IsAbs(path) {
		command.Env = append(command.Env, modelDir+"="+path)
	}
}
