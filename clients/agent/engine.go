package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"regexp"
	"strconv"
	"time"
)

// Placements run only on an engine whose known GGUF and template bugs are fixed.
//
//	Ollama: 0.17.1 or later. CVE-2026-7482 ("Bleeding Llama", heap out-of-bounds read in GGUF tensor parsing) is fixed
//	in 0.17.1; CVE-2024-39720 (out-of-bounds read in GGUF headers) in 0.1.46.
//	LM Studio: no placements. Its llama.cpp runtime ships apart from the app, the agent cannot read its build, and
//	recent llama.cpp GGUF parser CVEs (CVE-2026-131828, CVE-2026-131830) name no fixed build yet.
//
// The store's own structure check (store.py gguf_check) refuses malformed files and code-reaching templates first.
var minOllama = [3]int{0, 17, 1}

var versionRe = regexp.MustCompile(`^v?(\d+)\.(\d+)\.(\d+)`)

func parseVersion(v string) ([3]int, bool) {
	m := versionRe.FindStringSubmatch(v)
	if m == nil {
		return [3]int{}, false
	}
	var out [3]int
	for i := range out {
		out[i], _ = strconv.Atoi(m[i+1])
	}
	return out, true
}

func versionAtLeast(v string, floor [3]int) bool {
	got, ok := parseVersion(v)
	if !ok {
		return false
	}
	for i := range got {
		if got[i] != floor[i] {
			return got[i] > floor[i]
		}
	}
	return true
}

// engineVersionOf asks Ollama for its version; other engines report none.
func engineVersionOf(url, tag string) string {
	if tag != "ollama" {
		return ""
	}
	resp, err := engineClient(5 * time.Second).Get(url + "/api/version")
	if err != nil {
		return ""
	}
	defer resp.Body.Close()
	var v struct {
		Version string `json:"version"`
	}
	_ = json.NewDecoder(io.LimitReader(resp.Body, 4096)).Decode(&v)
	return v.Version
}

func (a *agent) engineProblem() error {
	a.mu.Lock()
	tag, version := a.engineTag, a.engineVersion
	a.mu.Unlock()
	switch tag {
	case "ollama":
		if !versionAtLeast(version, minOllama) {
			return fmt.Errorf("placements need Ollama %d.%d.%d or later (GGUF parser fixes, CVE-2026-7482); this one is %q",
				minOllama[0], minOllama[1], minOllama[2], version)
		}
		return nil
	case "lmstudio":
		return errors.New("placements are not taken on LM Studio: the agent cannot check its llama.cpp runtime build, and " +
			"recent GGUF parser CVEs name no fixed build; the isolated installers run their own Ollama for placements")
	}
	return fmt.Errorf("placements need Ollama; this engine is %q", tag)
}

// Vetted chat templates (Ollama's Go template syntax), chosen by the family the store detected in the model's own
// template. They replace the file's embedded template, which the engine then never uses.
type chatTemplate struct {
	template string
	stop     []string
}

var chatTemplates = map[string]chatTemplate{
	"chatml": {template: "{{- range .Messages }}<|im_start|>{{ .Role }}\n{{ .Content }}<|im_end|>\n{{ end }}<|im_start|>assistant\n",
		stop: []string{"<|im_end|>", "<|im_start|>"}},
	// qwen3: ChatML whose own template can reason in a <think> block (Qwen3, Qwen3.5). The answer opens with an empty
	// block, Qwen's own way to turn reasoning off: without it Qwen3.5-9B spent 200 tokens reasoning before "OK"
	// (2026-12-13), more than a buyer's max_tokens or HESTIA's 5 s check allow.
	"qwen3": {template: "{{- range .Messages }}<|im_start|>{{ .Role }}\n{{ .Content }}<|im_end|>\n{{ end }}<|im_start|>assistant\n<think>\n\n</think>\n\n",
		stop: []string{"<|im_end|>", "<|im_start|>"}},
	"llama3": {template: "<|begin_of_text|>{{- range .Messages }}<|start_header_id|>{{ .Role }}<|end_header_id|>\n\n" +
		"{{ .Content }}<|eot_id|>{{ end }}<|start_header_id|>assistant<|end_header_id|>\n\n",
		stop: []string{"<|eot_id|>", "<|start_header_id|>"}},
	"mistral": {template: "{{- range .Messages }}{{ if eq .Role \"assistant\" }}{{ .Content }}</s>{{ else }}[INST] {{ .Content }} [/INST]{{ end }}{{ end }}",
		stop: []string{"[INST]", "</s>"}},
	"gemma": {template: "{{- range .Messages }}<start_of_turn>{{ if eq .Role \"assistant\" }}model{{ else }}user{{ end }}\n" +
		"{{ .Content }}<end_of_turn>\n{{ end }}<start_of_turn>model\n",
		stop: []string{"<end_of_turn>", "<start_of_turn>"}},
}
