//go:build windows

package main

import "testing"

func TestNvidiaProbeDoesNotOpenConsole(t *testing.T) {
	const createNoWindow = 0x08000000
	cmd := nvidiaCommand("--query-gpu=name", "--format=csv,noheader,nounits")
	if cmd.SysProcAttr == nil || cmd.SysProcAttr.CreationFlags&createNoWindow == 0 {
		t.Fatal("the GPU probe would open a Windows console")
	}
}
