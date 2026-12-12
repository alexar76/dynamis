//go:build windows

package main

import (
	"os"
	"os/exec"
	"syscall"
)

func nvidiaCommand(args ...string) *exec.Cmd {
	const createNoWindow = 0x08000000 // Windows CREATE_NO_WINDOW
	cmd := exec.Command("nvidia-smi", args...)
	cmd.SysProcAttr = &syscall.SysProcAttr{CreationFlags: createNoWindow}
	return cmd
}

// attachConsole lets the windowless build (started at logon without a console) print when run from PowerShell or cmd
// with -status, -panel or -set: it attaches to the caller's console.
func attachConsole() {
	proc := syscall.NewLazyDLL("kernel32.dll").NewProc("AttachConsole")
	if r, _, _ := proc.Call(uintptr(^uint32(0))); r == 0 { // ATTACH_PARENT_PROCESS
		return
	}
	if f, err := os.OpenFile("CONOUT$", os.O_WRONLY, 0); err == nil {
		os.Stdout, os.Stderr = f, f
	}
}
