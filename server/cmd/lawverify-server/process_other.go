//go:build !windows

package main

import "os/exec"

func configureWorkerCommand(_ *exec.Cmd) {}

func scanMemoryAllowsSecondWorker(_ bool) bool { return true }
