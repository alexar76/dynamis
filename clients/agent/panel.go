package main

import (
	_ "embed"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"os/exec"
	"runtime"
	"strings"
	"time"
)

// The web panel: the same local API the desktop app uses, served as one page by the agent itself on 127.0.0.1:7841.
// It is how a headless Linux box (through an SSH tunnel), Windows and Linux desktops without the app, and anyone who
// prefers a browser see and steer their provider. It never listens beyond loopback, every API call needs the token
// in ~/.dynamis/app-token, and requests whose Host is not 127.0.0.1/localhost are refused (DNS rebinding).

//go:embed panel.html
var panelHTML []byte

func localHostOK(r *http.Request) bool {
	host := r.Host
	if h, _, err := net.SplitHostPort(r.Host); err == nil {
		host = h
	}
	return host == "127.0.0.1" || host == "localhost" || host == "[::1]" || host == "::1"
}

// panelURL carries the token in the fragment: a browser never sends the fragment to any server or log.
func panelURL() string {
	return "http://" + localAddr + "/#token=" + appToken(homeDir())
}

func openBrowser(url string) error {
	switch runtime.GOOS {
	case "darwin":
		return exec.Command("open", url).Start()
	case "windows":
		return exec.Command("rundll32", "url.dll,FileProtocolHandler", url).Start()
	default:
		if os.Getenv("DISPLAY") == "" && os.Getenv("WAYLAND_DISPLAY") == "" {
			return fmt.Errorf("no display")
		}
		return exec.Command("xdg-open", url).Start()
	}
}

// localCall talks to the running agent's local API, for the command-line switches.
func localCall(method, path string, body string) (map[string]any, error) {
	req, _ := http.NewRequest(method, "http://"+localAddr+path, strings.NewReader(body))
	req.Header.Set("Authorization", "Bearer "+appToken(homeDir()))
	req.Header.Set("Content-Type", "application/json")
	res, err := (&http.Client{Timeout: 10 * time.Second}).Do(req)
	if err != nil {
		return nil, fmt.Errorf("the agent is not running here (%v)", err)
	}
	defer res.Body.Close()
	b, _ := io.ReadAll(io.LimitReader(res.Body, 4<<20))
	if res.StatusCode != 200 {
		return nil, fmt.Errorf("the agent answered %d: %s", res.StatusCode, strings.TrimSpace(string(b)))
	}
	out := map[string]any{}
	_ = json.Unmarshal(b, &out)
	return out, nil
}

// cli runs -status, -pause, -resume or -panel against the running agent and reports whether one was given.
func cli(status, pause, resume, panel bool) bool {
	switch {
	case pause || resume:
		want := "serving"
		if pause {
			want = "paused"
		}
		if _, err := localCall("POST", "/v1/status", `{"status":"`+want+`"}`); err != nil {
			fmt.Fprintln(os.Stderr, "DYNAMIS:", err)
			os.Exit(1)
		}
		fmt.Println("DYNAMIS:", map[bool]string{true: "paused: buyers are turned away until -resume", false: "serving buyers again"}[pause])
		return true
	case status:
		s, err := localCall("GET", "/v1/snapshot", "")
		if err != nil {
			fmt.Fprintln(os.Stderr, "DYNAMIS:", err)
			os.Exit(1)
		}
		gpu, _ := s["gpu"].(map[string]any)
		load, _ := s["load"].(map[string]any)
		fmt.Printf("status   %v\nprovider %v\nlink     %v\nGPU      %v\nload     %v of %v slots busy, next free in %v s\nwallet   %v\n",
			s["status"], s["provider"], s["publicUrl"], gpu["name"], load["running"], load["slots"], load["freeInSec"], orNone(s["wallet"]))
		if models, ok := s["models"].([]any); ok {
			for _, m := range models {
				mm, _ := m.(map[string]any)
				fmt.Printf("model    %v (%v, loaded %v)\n", mm["id"], mm["kind"], mm["loaded"])
			}
		}
		return true
	case panel:
		url := panelURL()
		if err := openBrowser(url); err != nil {
			fmt.Println("DYNAMIS: no browser on this computer. From your own computer:")
			fmt.Println("  " + sshTunnelHint(localAddr))
			fmt.Println("then open there:")
		} else {
			fmt.Println("DYNAMIS: the panel opens in the browser; if it does not, open:")
		}
		fmt.Println("  " + url)
		return true
	}
	return false
}

// sshTunnelHint names the panel's own port: 7842 for an isolated agent, not the default 7841.
func sshTunnelHint(addr string) string {
	_, port, err := net.SplitHostPort(addr)
	if err != nil || port == "" {
		port = "7841"
	}
	return "ssh -N -L " + port + ":127.0.0.1:" + port + " <this host>"
}

func orNone(v any) any {
	if s, ok := v.(string); ok && s != "" {
		return s
	}
	return "none (set it: dynamis-agent -set -wallet 0x...)"
}
