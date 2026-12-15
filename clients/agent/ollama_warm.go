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

// preloadDeadline bounds one load the agent asks for. A 9B from disk took 50 s on an M4, but on 2026-12-14, with the
// Mac at load average 56-78 and no free memory, compiling Metal shaders took more than 5 min. Ollama then abandons the
// load yet leaves its llama-server compiling, and the agent's next try started another: six piled up. A load the agent
// waits for to the end is never started twice; 30 min is a bound against an engine that hangs.
const preloadDeadline = 30 * time.Minute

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
	if err != nil {
		return false, nil // Ollama is down.
	}
	for _, r := range running {
		if !a.placedEmbed(r.Name) && !a.placedEmbed(r.Model) {
			return false, nil // a model already occupies memory: the owner's, or the chat model itself
		}
	}
	// Nothing loaded, or only a placed embedding model: an embedding request may have pushed the chat model out of a
	// small GPU, and the embedding model would hold the memory for its whole keep-alive. Ollama makes room again.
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

// placedEmbed: name is the engine name of a placed embedding model.
func (a *agent) placedEmbed(name string) bool {
	a.mu.Lock()
	defer a.mu.Unlock()
	for _, p := range a.placed {
		if p.Kind == "embed" && p.Engine == "ollama" && sameOllamaModel(name, p.EngineModel) {
			return true
		}
	}
	return false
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
	ctx, cancel := context.WithTimeout(ctx, preloadDeadline)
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
	embedAsked, embedNoRoom := map[string]time.Time{}, map[string]time.Time{}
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
		a.warmEmbedModels(ctx, client, model, embedAsked, embedNoRoom)
		select {
		case <-ctx.Done():
			return
		case <-time.After(next):
		}
	}
}

// placedEmbedModels: engine names of the placed embedding models on Ollama.
func (a *agent) placedEmbedModels() []string {
	a.mu.Lock()
	defer a.mu.Unlock()
	out := []string{}
	for _, p := range a.placed {
		if p.Kind == "embed" && p.Engine == "ollama" && validWarmModel(p.EngineModel) {
			out = append(out, p.EngineModel)
		}
	}
	return out
}

func runningHas(running []ollamaRunningModel, model string) bool {
	for _, r := range running {
		if sameOllamaModel(r.Name, model) || sameOllamaModel(r.Model, model) {
			return true
		}
	}
	return false
}

// warmEmbedModels keeps placed embedding models loaded next to the chat model, from 0.2.14. A cold load can take
// longer than callers wait: on the owner's M4 every load compiles Metal shaders for 36-68 s, HESTIA's check gives up
// after 12 s and Ollama then abandons the load, so a placed embedding model that had idled out never came back on its
// own (2026-12-14). The chat model comes first: nothing is loaded ahead while it is out of memory, and an embedding
// model whose load pushed it out is not loaded ahead again for an hour (a small GPU holds one of the two).
func (a *agent) warmEmbedModels(ctx context.Context, client *http.Client, chat string, asked, noRoom map[string]time.Time) {
	if !a.canWarmOllama() {
		return
	}
	running, err := a.ollamaRunning(ctx, client)
	if err != nil {
		return
	}
	if chat != "" && !runningHas(running, chat) {
		return
	}
	for _, m := range a.placedEmbedModels() {
		if t, ok := noRoom[m]; ok && time.Since(t) < time.Hour {
			continue
		}
		loaded := runningHas(running, m)
		if loaded && time.Since(asked[m]) < time.Minute {
			continue
		}
		if !a.canWarmOllama() {
			return
		}
		asked[m] = time.Now()
		if err := a.preloadEmbed(ctx, m); err != nil {
			log.Printf("Ollama preload of embedding model %s: %v", m, err)
			continue
		}
		if loaded {
			continue // keep-alive restarted
		}
		log.Printf("Ollama preloaded embedding model %s", m)
		if chat != "" {
			if after, err := a.ollamaRunning(ctx, client); err == nil && !runningHas(after, chat) {
				noRoom[m] = time.Now()
				log.Printf("loading %s pushed %s out of memory: not loading it ahead for an hour", m, chat)
			}
		}
		a.stateNow()
	}
}

// preloadEmbed loads an embedding model (or restarts its keep-alive): Ollama answers an empty input once the model is
// in memory.
func (a *agent) preloadEmbed(ctx context.Context, model string) error {
	ctx, cancel := context.WithTimeout(ctx, preloadDeadline)
	defer cancel()
	body, _ := json.Marshal(map[string]any{"model": model, "input": []string{}})
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, a.engine+"/api/embed", bytes.NewReader(body))
	if err != nil {
		return err
	}
	req.Header.Set("Content-Type", "application/json")
	res, err := httpc.Do(req)
	if err != nil {
		return err
	}
	defer res.Body.Close()
	_, _ = io.Copy(io.Discard, io.LimitReader(res.Body, 1<<16))
	if res.StatusCode != http.StatusOK {
		return fmt.Errorf("Ollama embed preload returned HTTP %d", res.StatusCode)
	}
	return nil
}
