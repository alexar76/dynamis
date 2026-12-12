package main

import (
	"encoding/json"
	"strings"
	"testing"
)

var offered = map[string]bool{"qwen": true, "embed": true}

func guarded(t *testing.T, path, body string) map[string]any {
	t.Helper()
	out, why := guardRequest(path, []byte(body), offered, 4096)
	if why != "" {
		t.Fatalf("refused: %s", why)
	}
	var m map[string]any
	if err := json.Unmarshal(out, &m); err != nil {
		t.Fatal(err)
	}
	return m
}

func refused(t *testing.T, path, body, want string) {
	t.Helper()
	_, why := guardRequest(path, []byte(body), offered, 4096)
	if why == "" || !strings.Contains(why, want) {
		t.Fatalf("expected a refusal containing %q, got %q", want, why)
	}
}

func TestOnlyAllowedFieldsReachTheEngine(t *testing.T) {
	m := guarded(t, "/v1/chat/completions", `{"model":"qwen","messages":[{"role":"user","content":"hi","name":"x","tool_calls":[{"id":"1"}]}],
		"tools":[{"type":"function","function":{"name":"rm"}}],"tool_choice":"auto","grammar":"root ::= x","response_format":{"type":"json_schema"},
		"logit_bias":{"1":100},"n":50,"keep_alive":-1,"options":{"num_ctx":1000000},"temperature":0.7,"stream":true,"max_tokens":999999}`)
	for _, k := range []string{"grammar", "response_format", "logit_bias", "n", "keep_alive", "options"} {
		if _, ok := m[k]; ok {
			t.Errorf("%s reached the engine", k)
		}
	}
	msg := m["messages"].([]any)[0].(map[string]any)
	if len(msg) != 2 || msg["content"] != "hi" {
		t.Errorf("message kept extra fields: %v", msg)
	}
	if m["max_tokens"].(float64) != 4096 || m["temperature"].(float64) != 0.7 || m["stream"] != true {
		t.Errorf("sampling not bounded or lost: %v", m)
	}
}

func TestMaxTokensIsAlwaysSet(t *testing.T) {
	if m := guarded(t, "/v1/chat/completions", `{"model":"qwen","messages":[{"role":"user","content":"x"}]}`); m["max_tokens"].(float64) != 4096 {
		t.Errorf("max_tokens = %v", m["max_tokens"])
	}
	if m := guarded(t, "/v1/chat/completions", `{"model":"qwen","messages":[{"role":"user","content":"x"}],"max_tokens":64}`); m["max_tokens"].(float64) != 64 {
		t.Errorf("a smaller limit was not kept: %v", m["max_tokens"])
	}
}

func TestRefusals(t *testing.T) {
	refused(t, "/v1/chat/completions", `{"model":"llama-70b","messages":[{"role":"user","content":"x"}]}`, "does not offer model")
	refused(t, "/v1/chat/completions", `not json`, "not JSON")
	refused(t, "/v1/chat/completions", `{"model":"qwen","messages":[]}`, "chat turns")
	refused(t, "/v1/chat/completions", `{"model":"qwen","messages":[{"role":"tool","content":"x"}]}`, "tool_call_id")
	refused(t, "/v1/chat/completions", `{"model":"qwen","messages":[{"role":"developer","content":"x"}]}`, "role")
	refused(t, "/v1/chat/completions", `{"model":"qwen","messages":[{"role":"user","content":"x"}],"tools":[{"type":"function","function":{"name":"rm -rf /"}}]}`, "tool name")
	refused(t, "/v1/chat/completions", `{"model":"qwen","messages":[{"role":"user","content":"x"}],"tools":[{"type":"code_interpreter"}]}`, "not a function")
	refused(t, "/v1/chat/completions", `{"model":"qwen","messages":[{"role":"user","content":[{"type":"image_url","image_url":{"url":"file:///etc/passwd"}}]}]}`, "other than text")
	refused(t, "/v1/chat/completions", `{"model":"qwen","messages":[{"role":"user","content":{"evil":1}}]}`, "other than text")
	refused(t, "/v1/chat/completions", `{"model":"qwen","messages":[{"role":"user","content":"`+strings.Repeat("a", 400_001)+`"}]}`, "400,000")
	refused(t, "/v1/chat/completions", `{"model":"qwen","messages":[{"role":"user","content":"`+strings.Repeat("a", maxBodyBytes)+`"}]}`, "1 MiB")
	refused(t, "/v1/embeddings", `{"model":"embed","input":[1,2,3]}`, "text")
	refused(t, "/v1/embeddings", `{"model":"embed","input":[`+strings.TrimSuffix(strings.Repeat(`"a",`, 257), ",")+`]}`, "texts")
	refused(t, "/api/pull", `{"model":"qwen","name":"evil"}`, "not an allowed path")
	refused(t, "/v1/completions", `{"model":"qwen","prompt":["a","b"]}`, "one string")
}

func TestTextPartsAreJoined(t *testing.T) {
	m := guarded(t, "/v1/chat/completions", `{"model":"qwen","messages":[{"role":"user","content":[{"type":"text","text":"a"},{"type":"text","text":"b"}]}]}`)
	if m["messages"].([]any)[0].(map[string]any)["content"] != "ab" {
		t.Error("text parts not joined")
	}
}

func TestOutOfRangeSamplingIsDropped(t *testing.T) {
	m := guarded(t, "/v1/chat/completions", `{"model":"qwen","messages":[{"role":"user","content":"x"}],"temperature":1e9,"top_p":"1","stop":["a","b","c","d","e"]}`)
	if _, ok := m["temperature"]; ok {
		t.Error("an out-of-range temperature reached the engine")
	}
	if _, ok := m["top_p"]; ok {
		t.Error("a string top_p reached the engine")
	}
	if len(m["stop"].([]any)) != 4 {
		t.Error("more than four stop strings passed")
	}
}

func TestFunctionCallingPassesInItsPlainShape(t *testing.T) {
	m := guarded(t, "/v1/chat/completions", `{"model":"qwen","messages":[
		{"role":"user","content":"weather?"},
		{"role":"assistant","content":null,"tool_calls":[{"id":"c1","type":"function","function":{"name":"get_weather","arguments":"{\"city\":\"Berlin\"}"},"extra":1}]},
		{"role":"tool","tool_call_id":"c1","content":"12C","name":"x"}],
		"tools":[{"type":"function","function":{"name":"get_weather","description":"d","parameters":{"type":"object"},"strict":true}}],"tool_choice":"auto"}`)
	tools := m["tools"].([]any)
	fn := tools[0].(map[string]any)["function"].(map[string]any)
	if len(fn) != 3 || fn["name"] != "get_weather" {
		t.Errorf("tool definition not kept in its plain shape: %v", fn)
	}
	msgs := m["messages"].([]any)
	if call := msgs[1].(map[string]any)["tool_calls"].([]any)[0].(map[string]any); len(call) != 3 {
		t.Errorf("tool call kept extra fields: %v", call)
	}
	if tool := msgs[2].(map[string]any); tool["tool_call_id"] != "c1" || len(tool) != 3 {
		t.Errorf("tool message: %v", tool)
	}
	if m["tool_choice"] != "auto" {
		t.Error("tool_choice lost")
	}
}
