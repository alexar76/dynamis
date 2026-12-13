package main

import "testing"

func TestTheSSHHintNamesThePanelsOwnPort(t *testing.T) {
	for addr, want := range map[string]string{
		"127.0.0.1:7841": "ssh -N -L 7841:127.0.0.1:7841 <this host>",
		"127.0.0.1:7842": "ssh -N -L 7842:127.0.0.1:7842 <this host>", // the isolated agent's panel
		"":               "ssh -N -L 7841:127.0.0.1:7841 <this host>",
	} {
		if got := sshTunnelHint(addr); got != want {
			t.Errorf("sshTunnelHint(%q) = %q, want %q", addr, got, want)
		}
	}
}
