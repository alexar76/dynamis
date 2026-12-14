package main

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"log"
	"net/http"
	"regexp"
	"strings"
	"time"
)

var ollamaModelName = regexp.MustCompile(`^[a-zA-Z0-9][a-zA-Z0-9._/-]*(?::[a-zA-Z0-9._-]+)?$`)

func validWarmModel(model string) bool {
	return len(model) <= 128 && ollamaModelName.MatchString(model)
}

type ollamaRunningModel struct {
	Name, Model   string
	ContextLength int `json:"context_length"`
}

func (a *agent) ollamaRunning(ctx context.Context, client *http.Client) ([]ollamaRunningModel, error) {
	var result struct{ Models []ollamaRunningModel }
	err := a.readOllama(ctx, client, "/api/ps", &result)
	return result.Models, err
}

func (a *agent) readOllama(ctx context.Context, client *http.Client, path string, value any) error {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, a.engine+path, nil)
	if err != nil {
		return err
	}
	res, err := client.Do(req)
	if err != nil {
		return err
	}
	defer res.Body.Close()
	if res.StatusCode != http.StatusOK {
		return fmt.Errorf("Ollama %s returned HTTP %d", path, res.StatusCode)
	}
	return json.NewDecoder(io.LimitReader(res.Body, 1<<20)).Decode(value)
}

func (a *agent) canWarmOllama() bool {
	a.mu.Lock()
	defer a.mu.Unlock()
	return !a.paused && a.cfg.Schedule.open(time.Now()) && len(a.jobs_) == 0
}

func (a *agent) warmOllamaIfIdle(ctx context.Context, client *http.Client, model string) (attempted bool, err error) {
	if !a.canWarmOllama() {
		return false, nil
	}
	running, err := a.ollamaRunning(ctx, client)
	if err != nil || len(running) != 0 {
		return false, nil // Ollama is down, or a model already occupies memory.
	}
	var installed struct {
		Models []struct {
			Name, Model string
			RemoteModel string `json:"remote_model"`
			RemoteHost  string `json:"remote_host"`
		}
	}
	if err := a.readOllama(ctx, client, "/api/tags", &installed); err != nil {
		return true, err
	}
	tag := model
	if !strings.Contains(tag, ":") {
		tag += ":latest"
	}
	for _, candidate := range installed.Models {
		if candidate.Name != model && candidate.Name != tag && candidate.Model != model && candidate.Model != tag {
			continue
		}
		if candidate.RemoteModel != "" || candidate.RemoteHost != "" {
			return true, fmt.Errorf("%q is a remote model", model)
		}
		if !a.canWarmOllama() {
			return false, nil
		}
		return true, a.preloadOllama(ctx, model)
	}
	return true, fmt.Errorf("%q is not installed", model)
}

// warmTarget is the Ollama model the agent keeps loaded: the owner's -warm-model, else the newest placed chat model.
// A placed model is there to be sold, and a cold one loads slower than some callers wait: Qwen3.5-9B took 50 s on an
// M4, and HESTIA's check gives up after 12 s, which also cancels Ollama's load.
func (a *agent) warmTarget() (model string, placedModel bool) {
	a.mu.Lock()
	defer a.mu.Unlock()
	if validWarmModel(a.cfg.OllamaWarmModel) {
		return a.cfg.OllamaWarmModel, false
	}
	var best placed
	for _, p := range a.placed {
		if p.Kind == "embed" || p.Engine != "ollama" || !validWarmModel(p.EngineModel) {
			continue
		}
		if best.EngineModel == "" || p.At.After(best.At) {
			best = p
		}
	}
	return best.EngineModel, best.EngineModel != ""
}

func sameOllamaModel(name, model string) bool {
	tag := model
	if !strings.Contains(tag, ":") {
		tag += ":latest"
	}
	return name != "" && (name == model || name == tag)
}

// refreshOllamaIfIdle asks again for a model that is already loaded while the agent is idle, so Ollama restarts its
// keep-alive timer (its own configured length) instead of unloading the model between buyers. While the provider is
// paused or outside its hours nothing is refreshed, and Ollama unloads the model as before.
func (a *agent) refreshOllamaIfIdle(ctx context.Context, client *http.Client, model string) (attempted bool, err error) {
	if !a.canWarmOllama() {
		return false, nil
	}
	running, err := a.ollamaRunning(ctx, client)
	if err != nil {
		return false, nil
	}
	for _, r := range running {
		if sameOllamaModel(r.Name, model) || sameOllamaModel(r.Model, model) {
			return true, a.preloadOllama(ctx, model)
		}
	}
	return false, nil
}

func (a *agent) preloadOllama(ctx context.Context, model string) error {
	ctx, cancel := context.WithTimeout(ctx, 5*time.Minute) // a 9B from disk took 50 s on an M4
	defer cancel()
	// An empty prompt loads weights. Ollama applies its configured context and keep-alive.
	body, _ := json.Marshal(map[string]any{"model": model, "stream": false})
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, a.engine+"/api/generate", bytes.NewReader(body))
	if err != nil {
		return err
	}
	req.Header.Set("Content-Type", "application/json")
	res, err := httpc.Do(req)
	if err != nil {
		return err
	}
	defer res.Body.Close()
	if res.StatusCode != http.StatusOK {
		return fmt.Errorf("Ollama preload returned HTTP %d", res.StatusCode)
	}
	var result struct{ Done bool }
	if err := json.NewDecoder(io.LimitReader(res.Body, 1<<16)).Decode(&result); err != nil {
		return err
	}
	if !result.Done {
		return fmt.Errorf("Ollama did not complete the preload")
	}
	return nil
}

// keepOllamaWarm loads the warm target whenever Ollama has nothing loaded and the agent is idle, and refreshes a
// loaded placed model once a minute while idle.
func (a *agent) keepOllamaWarm(ctx context.Context) {
	client := engineClient(4 * time.Second)
	var refreshed time.Time
	for ctx.Err() == nil {
		next := 5 * time.Second
		model, placedModel := a.warmTarget()
		if model != "" {
			if attempted, err := a.warmOllamaIfIdle(ctx, client, model); attempted {
				refreshed = time.Now()
				if err != nil {
					log.Printf("Ollama preload: %v", err)
					next = 30 * time.Second
				} else {
					log.Printf("Ollama preloaded %s", model)
					select {
					case a.stateChanged <- struct{}{}:
					default:
					}
				}
			} else if placedModel && time.Since(refreshed) >= time.Minute {
				refreshed = time.Now()
				if _, err := a.refreshOllamaIfIdle(ctx, client, model); err != nil {
					log.Printf("Ollama keep-alive for %s: %v", model, err)
				}
			}
		}
		select {
		case <-ctx.Done():
			return
		case <-time.After(next):
		}
	}
}
