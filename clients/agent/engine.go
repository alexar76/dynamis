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
	// parser names Ollama's built-in output parser for the family (its own code, nothing from the file). It turns the
	// model's tool-call markup into OpenAI tool_calls. Empty: none.
	parser string
	// thinkOff: every chat request goes with reasoning off. With a parser the engine otherwise reads the whole answer as
	// reasoning, and the reply's content comes back empty.
	thinkOff bool
}

var chatTemplates = map[string]chatTemplate{
	"chatml": {template: "{{- range .Messages }}<|im_start|>{{ .Role }}\n{{ .Content }}<|im_end|>\n{{ end }}<|im_start|>assistant\n",
		stop: []string{"<|im_end|>", "<|im_start|>"}},
	// qwen3: ChatML whose own template can reason in a <think> block (Qwen3, Qwen3.5). The answer opens with an empty
	// block, Qwen's own way to turn reasoning off: without it Qwen3.5-9B spent 200 tokens reasoning before "OK"
	// (2026-12-13), more than a buyer's max_tokens or HESTIA's 5 s check allow.
	//
	// From 0.2.14 it also offers tools, in the XML form Qwen3.5's own template uses (<tool_call><function=...>
	// <parameter=...>), with Ollama's built-in qwen3.5 parser reading the calls back. Before, the template had no tools
	// section, so the engine reported no tool support and ARGUS's tool steps found no offer (2026-12-14).
	"qwen3": {template: qwen3Template, stop: []string{"<|im_end|>", "<|im_start|>"}, parser: "qwen3.5", thinkOff: true},
	// qwen3-plain: thinking ChatML without Qwen3.5's XML tool form (the store names it from 0.2.14). It keeps the
	// 0.2.10-0.2.13 qwen3 template: chat with reasoning off, no tools.
	"qwen3-plain": {template: qwen3PlainTemplate, stop: []string{"<|im_end|>", "<|im_start|>"}},
	"llama3": {template: "<|begin_of_text|>{{- range .Messages }}<|start_header_id|>{{ .Role }}<|end_header_id|>\n\n" +
		"{{ .Content }}<|eot_id|>{{ end }}<|start_header_id|>assistant<|end_header_id|>\n\n",
		stop: []string{"<|eot_id|>", "<|start_header_id|>"}},
	"mistral": {template: "{{- range .Messages }}{{ if eq .Role \"assistant\" }}{{ .Content }}</s>{{ else }}[INST] {{ .Content }} [/INST]{{ end }}{{ end }}",
		stop: []string{"[INST]", "</s>"}},
	"gemma": {template: "{{- range .Messages }}<start_of_turn>{{ if eq .Role \"assistant\" }}model{{ else }}user{{ end }}\n" +
		"{{ .Content }}<end_of_turn>\n{{ end }}<start_of_turn>model\n",
		stop: []string{"<end_of_turn>", "<start_of_turn>"}},
}

// qwen3Template: ChatML with an empty think block, and Qwen3.5's tool instructions when the request carries tools. The
// tool text is the one in Qwen3.5's own chat template. Argument values that are not strings are written as JSON, as
// that template does.
const qwen3Template = `{{- if .Tools }}<|im_start|>system
# Tools

You have access to the following functions:

<tools>
{{- range .Tools }}
{{ . }}
{{- end }}
</tools>

If you choose to call a function ONLY reply in the following format with NO suffix:

<tool_call>
<function=example_function_name>
<parameter=example_parameter_1>
value_1
</parameter>
<parameter=example_parameter_2>
This is the value for the second parameter
that can span
multiple lines
</parameter>
</function>
</tool_call>

<IMPORTANT>
Reminder:
- Function calls MUST follow the specified format: an inner <function=...></function> block must be nested within <tool_call></tool_call> XML tags
- Required parameters MUST be specified
- You may provide optional reasoning for your function call in natural language BEFORE the function call, but NOT after
- If there is no function call available, answer the question like normal with your current knowledge and do not tell the user about function calls
</IMPORTANT>
{{- if .System }}

{{ .System }}
{{- end }}<|im_end|>
{{ end }}
{{- range .Messages }}
{{- if eq .Role "system" }}{{ if not $.Tools }}<|im_start|>system
{{ .Content }}<|im_end|>
{{ end }}
{{- else if eq .Role "user" }}<|im_start|>user
{{ .Content }}<|im_end|>
{{ else if eq .Role "assistant" }}<|im_start|>assistant
{{ .Content }}
{{- range .ToolCalls }}
<tool_call>
<function={{ .Function.Name }}>
{{ range $k, $v := .Function.Arguments }}<parameter={{ $k }}>
{{ if eq (printf "%T" $v) "string" }}{{ $v }}{{ else }}{{ json $v }}{{ end }}
</parameter>
{{ end }}</function>
</tool_call>
{{- end }}<|im_end|>
{{ else if eq .Role "tool" }}<|im_start|>user
<tool_response>
{{ .Content }}
</tool_response><|im_end|>
{{ end }}
{{- end }}<|im_start|>assistant
<think>

</think>

`

// legacyTemplates: templates earlier agents placed models with. A placed model still on one of them is created again
// with its family's current template when the agent starts (same weights, nothing downloaded).
var legacyTemplates = map[string][]string{
	// 0.2.10 to 0.2.13: no tools section. Only Qwen3.5 was placed with it.
	"qwen3": {qwen3PlainTemplate},
}

const qwen3PlainTemplate = "{{- range .Messages }}<|im_start|>{{ .Role }}\n{{ .Content }}<|im_end|>\n{{ end }}<|im_start|>assistant\n<think>\n\n</think>\n\n"
