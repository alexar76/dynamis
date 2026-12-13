package main

import (
	"errors"
	"os"
	"os/exec"
	"runtime"
	"strings"
)

// Placements put files from the DYNAMIS store on this computer, and the engine (Ollama, LM Studio) parses them.
// A flaw in the engine, the agent or the GPU driver must then not reach the owner's own files and keys, so a
// placement needs the agent and the engine kept apart from them:
//
//	machine: a computer of their own
//	vm:      a virtual machine without shared folders
//	user:    a separate, non-administrator OS account that runs both the agent and the engine
//	sandbox: the owner's own account, but the engine runs under an OS sandbox profile that cannot read outside its
//	         own folder (the macOS isolated installer). About as strong as a separate account, weaker than a VM.
//
// The agent checks what it can see from inside; the rest is the owner's statement, and the relay shows it as such.
// See docs/isolated-provider.md.

// accountGroups lists the group names of the account the agent runs in (nil when unknown).
var accountGroups = func() []string {
	if runtime.GOOS == "windows" {
		return nil
	}
	out, err := exec.Command("id", "-Gn").Output()
	if err != nil {
		return nil
	}
	return strings.Fields(string(out))
}

var errNoIsolation = errors.New("placements need the agent and its engine kept apart from your own files: " +
	"run both on a computer of their own, in a VM without shared folders or under a separate account, then set " +
	"-isolation machine, vm or user (see docs/isolated-provider.md)")

func isolationProblem(mode, engine string) error {
	switch mode {
	case "machine", "vm":
		return nil
	case "user":
		if engine == "" {
			// Every account on a computer shares 127.0.0.1: guessing the engine by port could pick the owner's own.
			return errors.New("-isolation user: name this account's engine with -engine (for example " +
				"http://127.0.0.1:11435 for an Ollama started with OLLAMA_HOST=127.0.0.1:11435); 127.0.0.1 is shared by " +
				"every account, so the agent does not guess")
		}
		if runtime.GOOS != "windows" && os.Geteuid() == 0 {
			return errors.New("-isolation user: the agent runs as root, which reaches every account's files; run it " +
				"under the separate account instead")
		}
		groups := accountGroups()
		if groups == nil && runtime.GOOS != "windows" {
			// The macOS installer's sandbox, for one, forbids running id: that agent is in the owner's own account.
			return errors.New("-isolation user: the agent cannot tell whether its account can act as administrator " +
				"(id -Gn did not run); run it unsandboxed in a separate standard account")
		}
		for _, g := range groups {
			if g == "admin" || g == "sudo" || g == "wheel" {
				return errors.New("-isolation user: this account can act as administrator (group " + g + ") and so " +
					"reach your files; run the agent and the engine in a separate standard account")
			}
		}
		return nil
	case "sandbox":
		if engine == "" {
			return errors.New("-isolation sandbox: name the sandboxed engine with -engine (the installer's own Ollama)")
		}
		return nil
	case "":
		return errNoIsolation
	}
	return errors.New("-isolation takes machine, vm, user or sandbox")
}
