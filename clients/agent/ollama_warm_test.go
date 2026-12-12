package main

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"sync/atomic"
	"testing"
	"time"
)

func TestOllamaWarmsAfterRecoveryWithoutDisplacingModels(t *testing.T) {
	var mode, preloads atomic.Int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/api/ps":
			switch mode.Load() {
			case 0:
				w.WriteHeader(http.StatusServiceUnavailable)
			case 1:
				fmt.Fprint(w, `{"models":[]}`)
			case 2:
				fmt.Fprint(w, `{"models":[{"name":"qwen2.5:7b","context_length":32768}]}`)
			case 3:
				fmt.Fprint(w, `{"models":[{"name":"another:latest"}]}`)
			}
		case "/api/tags":
			fmt.Fprint(w, `{"models":[{"name":"qwen2.5:7b"},{"name":"remote:cloud","remote_host":"https://ollama.example"}]}`)
		case "/api/generate":
			preloads.Add(1)
			var payload map[string]any
			if err := json.NewDecoder(r.Body).Decode(&payload); err != nil {
				t.Errorf("invalid preload body: %v", err)
			}
			if r.Method != http.MethodPost || len(payload) != 2 || payload["model"] != "qwen2.5:7b" || payload["stream"] != false {
				t.Errorf("preload should only name the model, with no prompt, keep-alive or context override: %v", payload)
			}
			mode.Store(2)
			fmt.Fprint(w, `{"done":true,"done_reason":"load"}`)
		default:
			t.Errorf("unexpected Ollama endpoint: %s", r.URL.Path)
			w.WriteHeader(http.StatusNotFound)
		}
	}))
	defer server.Close()
	a := &agent{engine: server.URL, engineTag: "ollama", cfg: Config{Schedule: defaultSchedule()}}
	check := func(model string, wantAttempt, wantError bool) {
		t.Helper()
		attempt, err := a.warmOllamaIfIdle(context.Background(), server.Client(), model)
		if attempt != wantAttempt || (err != nil) != wantError {
			t.Fatalf("preload %s: attempted=%t, err=%v", model, attempt, err)
		}
	}
	check("qwen2.5:7b", false, false) // Before Ollama has started.
	mode.Store(1)
	check("missing:latest", true, true)
	check("remote:cloud", true, true)
	a.paused = true
	check("qwen2.5:7b", false, false)
	a.paused = false
	a.jobs_ = map[string]job{"request": {started: time.Now()}}
	check("qwen2.5:7b", false, false)
	delete(a.jobs_, "request")
	check("qwen2.5:7b", true, false)
	check("qwen2.5:7b", false, false) // The desired model is already loaded.
	mode.Store(3)
	check("qwen2.5:7b", false, false) // Leave an unrelated loaded model alone.
	mode.Store(0)
	check("qwen2.5:7b", false, false)
	mode.Store(1)
	check("qwen2.5:7b", true, false) // Empty again after an actual engine restart.
	if got := preloads.Load(); got != 2 {
		t.Fatalf("wanted two empty preloads, got %d", got)
	}
}
