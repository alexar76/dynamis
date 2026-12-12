//go:build !windows

package main

import "os/exec"

func attachConsole() {}

func nvidiaCommand(args ...string) *exec.Cmd {
	return exec.Command("nvidia-smi", args...)
}
