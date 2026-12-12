package main

import (
	"os"
	"syscall"
	"unsafe"
)

var workspaceLockFileEx = syscall.NewLazyDLL("kernel32.dll").NewProc("LockFileEx")

func lockWorkspace(file *os.File) error {
	const lockfileExclusiveLock = 2
	var overlapped syscall.Overlapped
	ok, _, err := workspaceLockFileEx.Call(file.Fd(), lockfileExclusiveLock, 0, 1, 0, uintptr(unsafe.Pointer(&overlapped)))
	if ok == 0 {
		return err
	}
	return nil
}
