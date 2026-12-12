package main

// What a buyer can make this computer do. A request from the tunnel reaches the local model engine only after
// guardRequest rebuilt its body from an allowlist, so the engine never sees a field the agent did not choose to pass.
//
// Threat model (docs/security.md has the long form):
//   - The buyer controls the prompt, function definitions and sampling parameters, nothing else. The agent executes
//     nothing and reads no file; function definitions are text the model reads, and any call the model asks for is
//     run by the buyer on the buyer's side. A prompt cannot make this computer run code: the model only writes text.
//   - Engines have their own admin APIs (pull, delete, load models; Ollama's /api/*, LM Studio's /api/v0/*). Only four
//     OpenAI paths are reachable, and only with a rebuilt body.
//   - Engine bugs in rarely used features (grammars, response schemas, images, logit bias) are out of reach: those
//     fields are dropped; function definitions pass only in their plain shape, bounded in count and size. Sizes, counts, answer length and time are bounded, so one buyer cannot exhaust the GPU,
//     the memory or the disk.
//   - Even the DYNAMIS server, if compromised, can only send requests the same way: the agent applies the same checks
//     to every frame, whoever sends it.

import (
	"encoding/json"
	"fmt"
	"math"
	"net"
	"net/http"
	"net/url"
	"regexp"
	"strings"
	"time"
)

const (
	maxBodyBytes    = 1 << 20  // 1 MiB of JSON per request
	maxTextChars    = 400_000  // all prompt text together
	maxMessages     = 200      // chat turns
	maxEmbedInputs  = 256      // texts per embeddings call
	maxAnswerBytes  = 16 << 20 // what the agent relays back
	requestDeadline = 5 * time.Minute
)

var roles = map[string]bool{"system": true, "user": true, "assistant": true, "tool": true}

var toolName = regexp.MustCompile(`^[A-Za-z0-9_-]{1,64}$`)

const (
	maxTools        = 64
	maxToolSchema   = 32 << 10
	maxToolArgument = 64 << 10
)

// cleanTools keeps OpenAI function definitions in their plain shape. They are text the model reads; nothing here
// runs them: the buyer executes any call the model asks for on the buyer's own side.
func cleanTools(v any) ([]any, string) {
	list, ok := v.([]any)
	if !ok || len(list) > maxTools {
		return nil, fmt.Sprintf("tools must be a list of at most %d functions", maxTools)
	}
	out := make([]any, 0, len(list))
	for _, t := range list {
		tm, _ := t.(map[string]any)
		fn, _ := tm["function"].(map[string]any)
		if tm == nil || tm["type"] != "function" || fn == nil {
			return nil, "a tool is not a function definition"
		}
		name, _ := fn["name"].(string)
		if !toolName.MatchString(name) {
			return nil, "a tool name must be 1-64 letters, digits, _ or -"
		}
		clean := map[string]any{"name": name}
		if d, ok := fn["description"].(string); ok && len(d) <= 4096 {
			clean["description"] = d
		}
		if p, ok := fn["parameters"].(map[string]any); ok {
			if b, _ := json.Marshal(p); len(b) > maxToolSchema {
				return nil, "a tool's parameters schema is larger than 32 KiB"
			}
			clean["parameters"] = p
		}
		out = append(out, map[string]any{"type": "function", "function": clean})
	}
	return out, ""
}

func cleanToolCalls(v any) ([]any, string) {
	list, ok := v.([]any)
	if !ok || len(list) > maxTools {
		return nil, "tool_calls must be a short list"
	}
	out := make([]any, 0, len(list))
	for _, c := range list {
		cm, _ := c.(map[string]any)
		fn, _ := cm["function"].(map[string]any)
		id, _ := cm["id"].(string)
		name, _ := fn["name"].(string)
		args, _ := fn["arguments"].(string)
		if cm == nil || fn == nil || len(id) == 0 || len(id) > 128 || !toolName.MatchString(name) || len(args) > maxToolArgument {
			return nil, "a tool call is malformed"
		}
		out = append(out, map[string]any{"id": id, "type": "function", "function": map[string]any{"name": name, "arguments": args}})
	}
	return out, ""
}

func num(v any, lo, hi float64) (float64, bool) {
	f, ok := v.(float64)
	if !ok || math.IsNaN(f) || f < lo || f > hi {
		return 0, false
	}
	return f, true
}

// text accepts a string or OpenAI's array of {"type":"text","text":...} parts; images and audio are refused.
func text(v any) (string, bool) {
	switch c := v.(type) {
	case string:
		return c, true
	case []any:
		var b strings.Builder
		for _, p := range c {
			part, ok := p.(map[string]any)
			if !ok || part["type"] != "text" {
				return "", false
			}
			s, ok := part["text"].(string)
			if !ok {
				return "", false
			}
			b.WriteString(s)
		}
		return b.String(), true
	}
	return "", false
}

// guardRequest returns the body to send to the engine, or why the request is refused.
func guardRequest(path string, body []byte, models map[string]bool, maxTokens int) ([]byte, string) {
	if len(body) > maxBodyBytes {
		return nil, "the request is larger than 1 MiB"
	}
	var req map[string]any
	if err := json.Unmarshal(body, &req); err != nil {
		return nil, "the body is not JSON"
	}
	model, _ := req["model"].(string)
	if !models[model] {
		return nil, "this provider does not offer model " + fmt.Sprintf("%q", model)
	}
	out := map[string]any{"model": model}
	chars := 0
	switch path {
	case "/v1/chat/completions":
		msgs, ok := req["messages"].([]any)
		if !ok || len(msgs) == 0 || len(msgs) > maxMessages {
			return nil, fmt.Sprintf("messages must be 1 to %d chat turns", maxMessages)
		}
		clean := make([]map[string]any, 0, len(msgs))
		for _, m := range msgs {
			mm, ok := m.(map[string]any)
			if !ok {
				return nil, "a message is not an object"
			}
			role, _ := mm["role"].(string)
			if !roles[role] {
				return nil, "a message has a role other than system, user, assistant or tool"
			}
			cm := map[string]any{"role": role}
			if calls, has := mm["tool_calls"]; has && role == "assistant" && calls != nil {
				tc, why := cleanToolCalls(calls)
				if why != "" {
					return nil, why
				}
				cm["tool_calls"] = tc
				for _, c := range tc {
					chars += len(c.(map[string]any)["function"].(map[string]any)["arguments"].(string))
				}
			}
			if role == "tool" {
				id, _ := mm["tool_call_id"].(string)
				if len(id) == 0 || len(id) > 128 {
					return nil, "a tool message needs its tool_call_id"
				}
				cm["tool_call_id"] = id
			}
			if mm["content"] == nil && cm["tool_calls"] != nil {
				cm["content"] = ""
			} else {
				t, ok := text(mm["content"])
				if !ok {
					return nil, "a message has content other than text"
				}
				chars += len(t)
				cm["content"] = t
			}
			clean = append(clean, cm)
		}
		out["messages"] = clean
		if t, has := req["tools"]; has && t != nil {
			tools, why := cleanTools(t)
			if why != "" {
				return nil, why
			}
			if len(tools) > 0 {
				out["tools"] = tools
			}
			switch tc := req["tool_choice"].(type) {
			case string:
				if tc == "auto" || tc == "none" || tc == "required" {
					out["tool_choice"] = tc
				}
			case map[string]any:
				if fn, _ := tc["function"].(map[string]any); fn != nil {
					if n, _ := fn["name"].(string); toolName.MatchString(n) {
						out["tool_choice"] = map[string]any{"type": "function", "function": map[string]any{"name": n}}
					}
				}
			}
		}
	case "/v1/completions":
		p, ok := req["prompt"].(string)
		if !ok {
			return nil, "prompt must be one string"
		}
		chars += len(p)
		out["prompt"] = p
	case "/v1/embeddings":
		switch in := req["input"].(type) {
		case string:
			chars += len(in)
			out["input"] = in
		case []any:
			if len(in) == 0 || len(in) > maxEmbedInputs {
				return nil, fmt.Sprintf("input must hold 1 to %d texts", maxEmbedInputs)
			}
			for _, x := range in {
				s, ok := x.(string)
				if !ok {
					return nil, "input must be text"
				}
				chars += len(s)
			}
			out["input"] = in
		default:
			return nil, "input must be text"
		}
		if f, _ := req["encoding_format"].(string); f == "float" || f == "base64" {
			out["encoding_format"] = f
		}
		if chars > maxTextChars {
			return nil, "the input is longer than 400,000 characters"
		}
		b, _ := json.Marshal(out)
		return b, ""
	default:
		return nil, "not an allowed path"
	}
	if chars > maxTextChars {
		return nil, "the prompt is longer than 400,000 characters"
	}
	// Sampling: only plain numbers in sane ranges pass; one answer per request; a bounded length, always set.
	out["max_tokens"] = maxTokens
	if v, ok := num(req["max_tokens"], 1, float64(maxTokens)); ok {
		out["max_tokens"] = int(v)
	}
	for k, r := range map[string][2]float64{"temperature": {0, 2}, "top_p": {0, 1}, "presence_penalty": {-2, 2}, "frequency_penalty": {-2, 2}, "seed": {0, 1 << 31}} {
		if v, ok := num(req[k], r[0], r[1]); ok {
			out[k] = v
		}
	}
	if s, ok := req["stream"].(bool); ok {
		out["stream"] = s
	}
	switch st := req["stop"].(type) {
	case string:
		if len(st) <= 64 {
			out["stop"] = st
		}
	case []any:
		var stops []string
		for _, x := range st {
			if s, ok := x.(string); ok && len(s) <= 64 && len(stops) < 4 {
				stops = append(stops, s)
			}
		}
		if len(stops) > 0 {
			out["stop"] = stops
		}
	}
	b, _ := json.Marshal(out)
	return b, ""
}

// engineExposed says whether the engine also answers on a non-loopback address of this computer, which would let
// anyone on the local network (or the Internet, behind a forwarded port) use it without the agent's checks.
func engineExposed(engine string) string {
	base, err := url.Parse(engine)
	if err != nil {
		return ""
	}
	port := base.Port()
	if port == "" {
		port = "80"
		if base.Scheme == "https" {
			port = "443"
		}
	}
	addrs, _ := net.InterfaceAddrs()
	c := &http.Client{Timeout: 800 * time.Millisecond, CheckRedirect: httpc.CheckRedirect, Transport: &http.Transport{}}
	for _, a := range addrs {
		ip, _, err := net.ParseCIDR(a.String())
		if err != nil || ip.IsLoopback() || ip.IsLinkLocalUnicast() {
			continue
		}
		addr := net.JoinHostPort(ip.String(), port)
		u := base.Scheme + "://" + addr + "/v1/models"
		if r, err := c.Get(u); err == nil {
			r.Body.Close()
			return addr
		}
	}
	return ""
}
