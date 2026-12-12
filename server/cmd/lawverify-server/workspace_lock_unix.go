//go:build !windows

package main

import (
	"errors"
	"os"
	"syscall"
)

func lockWorkspace(file *os.File) error {
	for {
		err := syscall.Flock(int(file.Fd()), syscall.LOCK_EX)
		if !errors.Is(err, syscall.EINTR) {
			return err
		}
	}
}
