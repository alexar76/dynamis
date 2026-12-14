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

func TestAPlacedChatModelStaysLoadedWhileServingAndIsLetGoWhenPaused(t *testing.T) {
	var loaded atomic.Bool
	var generates atomic.Int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/api/ps":
			if loaded.Load() {
				fmt.Fprint(w, `{"models":[{"name":"qwen3.5-9b:latest","model":"qwen3.5-9b:latest"}]}`)
			} else {
				fmt.Fprint(w, `{"models":[]}`)
			}
		case "/api/tags":
			fmt.Fprint(w, `{"models":[{"name":"qwen3.5-9b:latest"},{"name":"nomic-embed-text-v1.5:latest"}]}`)
		case "/api/generate":
			generates.Add(1)
			var payload map[string]any
			_ = json.NewDecoder(r.Body).Decode(&payload)
			if payload["model"] != "qwen3.5-9b:latest" || len(payload) != 2 {
				t.Errorf("only the placed chat model is loaded, with Ollama's own keep-alive: %v", payload)
			}
			loaded.Store(true)
			fmt.Fprint(w, `{"done":true,"done_reason":"load"}`)
		default:
			t.Errorf("unexpected Ollama endpoint: %s", r.URL.Path)
		}
	}))
	defer server.Close()
	now := time.Now()
	a := &agent{engine: server.URL, engineTag: "ollama", cfg: Config{Schedule: defaultSchedule()}, placed: map[string]placed{
		"qwen2.5-0.5b-instruct": {Model: "qwen2.5-0.5b-instruct", EngineModel: "qwen2.5-0.5b-instruct:latest", Engine: "ollama", At: now.Add(-time.Hour)},
		"qwen3.5-9b":            {Model: "qwen3.5-9b", EngineModel: "qwen3.5-9b:latest", Engine: "ollama", Kind: "chat", At: now},
		"nomic-embed-text-v1.5": {Model: "nomic-embed-text-v1.5", EngineModel: "nomic-embed-text-v1.5:latest", Engine: "ollama", Kind: "embed", At: now.Add(time.Hour)},
	}}
	if model, placedModel := a.warmTarget(); model != "qwen3.5-9b:latest" || !placedModel {
		t.Fatalf("the newest placed chat model is kept warm, not an embedding model: %q %t", model, placedModel)
	}
	ctx, client := context.Background(), server.Client()
	if attempted, err := a.refreshOllamaIfIdle(ctx, client, "qwen3.5-9b:latest"); attempted || err != nil {
		t.Fatalf("nothing to refresh before the model is loaded: %t %v", attempted, err)
	}
	if attempted, err := a.warmOllamaIfIdle(ctx, client, "qwen3.5-9b:latest"); !attempted || err != nil {
		t.Fatalf("an idle provider loads its placed model: %t %v", attempted, err)
	}
	if attempted, err := a.refreshOllamaIfIdle(ctx, client, "qwen3.5-9b:latest"); !attempted || err != nil {
		t.Fatalf("a loaded placed model is asked for again so Ollama keeps it: %t %v", attempted, err)
	}
	a.jobs_ = map[string]job{"buyer": {started: now}}
	if attempted, _ := a.refreshOllamaIfIdle(ctx, client, "qwen3.5-9b:latest"); attempted {
		t.Fatal("a buyer's own request keeps the model; no refresh while one runs")
	}
	a.jobs_ = nil
	a.paused = true
	if attempted, _ := a.refreshOllamaIfIdle(ctx, client, "qwen3.5-9b:latest"); attempted {
		t.Fatal("a paused provider stops refreshing, so Ollama frees the memory as before")
	}
	if got := generates.Load(); got != 2 {
		t.Fatalf("wanted one load and one refresh, got %d", got)
	}
	a.cfg.OllamaWarmModel = "qwen2.5:7b"
	if model, placedModel := a.warmTarget(); model != "qwen2.5:7b" || placedModel {
		t.Fatalf("the owner's -warm-model wins: %q %t", model, placedModel)
	}
}

func TestAnEmbeddingModelInMemoryDoesNotKeepThePlacedChatModelOut(t *testing.T) {
	var running atomic.Value
	running.Store(`{"models":[{"name":"nomic-embed-text-v1.5:latest","model":"nomic-embed-text-v1.5:latest"}]}`)
	var generates atomic.Int32
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/api/ps":
			fmt.Fprint(w, running.Load().(string))
		case "/api/tags":
			fmt.Fprint(w, `{"models":[{"name":"qwen3.5-9b:latest"},{"name":"nomic-embed-text-v1.5:latest"},{"name":"llama3:8b"}]}`)
		case "/api/generate":
			generates.Add(1)
			fmt.Fprint(w, `{"done":true}`)
		}
	}))
	defer server.Close()
	a := &agent{engine: server.URL, engineTag: "ollama", cfg: Config{Schedule: defaultSchedule()}, placed: map[string]placed{
		"qwen3.5-9b":            {Model: "qwen3.5-9b", EngineModel: "qwen3.5-9b:latest", Engine: "ollama", Kind: "chat", At: time.Now()},
		"nomic-embed-text-v1.5": {Model: "nomic-embed-text-v1.5", EngineModel: "nomic-embed-text-v1.5:latest", Engine: "ollama", Kind: "embed", At: time.Now()},
	}}
	ctx, client := context.Background(), server.Client()
	if attempted, err := a.warmOllamaIfIdle(ctx, client, "qwen3.5-9b:latest"); !attempted || err != nil || generates.Load() != 1 {
		t.Fatalf("only the placed embedding model is loaded: the chat model comes back (%t %v)", attempted, err)
	}
	running.Store(`{"models":[{"name":"llama3:8b","model":"llama3:8b"}]}`)
	if attempted, _ := a.warmOllamaIfIdle(ctx, client, "qwen3.5-9b:latest"); attempted || generates.Load() != 1 {
		t.Fatal("a model the owner loaded is not pushed out")
	}
}
