package main

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"text/template"
	"time"
)

// The shapes Ollama 0.40.22 hands a Go template (template/template.go): tools and argument maps print as JSON.
type tplTool map[string]any

func (t tplTool) String() string { b, _ := json.Marshal(map[string]any(t)); return string(b) }

type tplArgs map[string]any

func (t tplArgs) String() string { b, _ := json.Marshal(map[string]any(t)); return string(b) }

type tplCall struct {
	ID       string
	Function struct {
		Index     int
		Name      string
		Arguments tplArgs
	}
}

type tplMessage struct {
	Role, Content string
	ToolCalls     []tplCall
	ToolCallID    string
}

func renderQwen3(t *testing.T, system string, tools []tplTool, msgs []tplMessage) string {
	t.Helper()
	funcs := template.FuncMap{"json": func(v any) string { b, _ := json.Marshal(v); return string(b) }}
	tpl, err := template.New("qwen3").Funcs(funcs).Parse(qwen3Template)
	if err != nil {
		t.Fatal(err)
	}
	var b bytes.Buffer
	data := struct {
		System   string
		Tools    []tplTool
		Messages []tplMessage
	}{system, tools, msgs}
	if err := tpl.Execute(&b, data); err != nil {
		t.Fatal(err)
	}
	return b.String()
}

func TestTheQwen3TemplateWritesToolsCallsAndResultsAsQwen35Does(t *testing.T) {
	weather := tplTool{"type": "function", "function": map[string]any{"name": "get_weather",
		"parameters": map[string]any{"type": "object", "properties": map[string]any{"city": map[string]any{"type": "string"}}}}}
	call := tplCall{}
	call.Function.Name = "get_weather"
	call.Function.Arguments = tplArgs{"city": "Lisbon", "days": 3, "opts": map[string]any{"unit": "c"}}
	got := renderQwen3(t, "Be brief.", []tplTool{weather}, []tplMessage{
		{Role: "system", Content: "Be brief."},
		{Role: "user", Content: "Weather in Lisbon?"},
		{Role: "assistant", ToolCalls: []tplCall{call}},
		{Role: "tool", Content: `{"temp_c":17}`},
	})
	want := []string{
		"<|im_start|>system\n# Tools\n\nYou have access to the following functions:\n\n<tools>\n" + weather.String() + "\n</tools>",
		"</IMPORTANT>\n\nBe brief.<|im_end|>\n",
		"<|im_start|>user\nWeather in Lisbon?<|im_end|>\n",
		"<|im_start|>assistant\n\n<tool_call>\n<function=get_weather>\n<parameter=city>\nLisbon\n</parameter>\n" +
			"<parameter=days>\n3\n</parameter>\n<parameter=opts>\n{\"unit\":\"c\"}\n</parameter>\n</function>\n</tool_call><|im_end|>\n",
		"<|im_start|>user\n<tool_response>\n{\"temp_c\":17}\n</tool_response><|im_end|>\n",
	}
	for _, w := range want {
		if !strings.Contains(got, w) {
			t.Fatalf("missing %q in\n%s", w, got)
		}
	}
	if strings.Count(got, "Be brief.") != 1 {
		t.Fatal("the system prompt is written twice when tools are offered")
	}
	if !strings.HasSuffix(got, "<|im_start|>assistant\n<think>\n\n</think>\n\n") {
		t.Fatal("the answer does not open with an empty think block")
	}
	// Without tools it is the plain ChatML of before.
	plain := renderQwen3(t, "Be brief.", nil, []tplMessage{{Role: "system", Content: "Be brief."}, {Role: "user", Content: "Hi"}})
	if plain != "<|im_start|>system\nBe brief.<|im_end|>\n<|im_start|>user\nHi<|im_end|>\n<|im_start|>assistant\n<think>\n\n</think>\n\n" {
		t.Fatalf("plain chat renders as %q", plain)
	}
}

func TestChatRequestsToAQwen3ModelGoWithReasoningOff(t *testing.T) {
	a := &agent{placed: map[string]placed{
		"qwen3.5-9b": {Model: "qwen3.5-9b", ChatTemplate: "qwen3"},
		"other":      {Model: "other", ChatTemplate: "qwen3-plain"},
	}}
	out, why := a.thinkOffFor("/v1/chat/completions", []byte(`{"model":"qwen3.5-9b","messages":[],"reasoning_effort":"high"}`))
	var m map[string]any
	if why != "" || json.Unmarshal(out, &m) != nil || m["reasoning_effort"] != "none" {
		t.Fatalf("%s %s", out, why)
	}
	if _, why := a.thinkOffFor("/v1/completions", []byte(`{"model":"qwen3.5-9b","prompt":"Hi"}`)); !strings.Contains(why, "/v1/chat/completions only") {
		t.Fatalf("a plain completion on the qwen3 model: %q", why)
	}
	for _, body := range []string{`{"model":"other","messages":[]}`, `{"model":"mine","messages":[]}`} {
		if out, why := a.thinkOffFor("/v1/chat/completions", []byte(body)); why != "" || string(out) != body {
			t.Fatalf("%s changed to %s %s", body, out, why)
		}
	}
}

func TestFamilyOfAPlacedModelsTemplate(t *testing.T) {
	cases := []struct{ recorded, tpl, want string }{
		{"", qwen3PlainTemplate, "qwen3"}, // before 0.2.14 only Qwen3.5 had it
		{"qwen3-plain", qwen3PlainTemplate, "qwen3-plain"},
		{"", qwen3Template, "qwen3"},
		{"qwen3", qwen3Template, "qwen3"},
		{"", chatTemplates["chatml"].template, "chatml"},
		{"", "{{ .Prompt }}", ""},
		{"chatml", qwen3Template, ""},
	}
	for _, c := range cases {
		if got := familyOfTemplate(c.recorded, c.tpl); got != c.want {
			t.Errorf("recorded %q: got %q, want %q", c.recorded, got, c.want)
		}
	}
}

func upgradeAgent(t *testing.T, ollama *fakeOllama, records map[string]placed) *agent {
	t.Helper()
	t.Setenv("DYNAMIS_HOME", t.TempDir())
	engine := httptest.NewServer(ollama)
	t.Cleanup(engine.Close)
	return &agent{engine: engine.URL, engineTag: "ollama", engineVersion: "0.40.22", placed: records,
		showCache: map[string]map[string]any{"x": {}}}
}

func TestAModelPlacedBefore0214GetsTheToolTemplateWhenTheAgentStarts(t *testing.T) {
	ollama := &fakeOllama{blobs: map[string][]byte{}, created: map[string]any{"model": "qwen3.5-9b", "template": qwen3PlainTemplate,
		"parameters": map[string]any{"stop": []string{"<|im_end|>", "<|im_start|>"}}}}
	a := upgradeAgent(t, ollama, map[string]placed{"qwen3.5-9b": {Model: "qwen3.5-9b", Placement: "pl-1",
		EngineModel: "qwen3.5-9b:latest", Engine: "ollama"}})
	a.upgradePlacedTemplates(context.Background())
	if len(ollama.creates) != 1 || ollama.creates[0]["from"] != "qwen3.5-9b:latest" || ollama.creates[0]["model"] != "qwen3.5-9b:latest" {
		t.Fatalf("creates %v", ollama.creates)
	}
	if ollama.created["template"] != qwen3Template || ollama.created["parser"] != "qwen3.5" {
		t.Fatalf("engine model now %v", ollama.created)
	}
	if a.placed["qwen3.5-9b"].ChatTemplate != "qwen3" || a.showCache != nil {
		t.Fatalf("record %+v, show cache %v", a.placed["qwen3.5-9b"], a.showCache)
	}
	// A second start changes nothing.
	a.upgradePlacedTemplates(context.Background())
	if len(ollama.creates) != 1 {
		t.Fatalf("created again: %v", ollama.creates[1:])
	}
}

func TestTheStartUpgradeLeavesForeignTemplatesAndRevertsWhereTheParserIsMissing(t *testing.T) {
	foreign := &fakeOllama{blobs: map[string][]byte{}, created: map[string]any{"template": "{{ .Prompt }}"}}
	a := upgradeAgent(t, foreign, map[string]placed{"m": {Model: "m", EngineModel: "m:latest", Engine: "ollama"}})
	a.upgradePlacedTemplates(context.Background())
	if len(foreign.creates) != 0 {
		t.Fatalf("a template the agent did not set was replaced: %v", foreign.creates)
	}
	old := &fakeOllama{blobs: map[string][]byte{}, ignoreParser: true, created: map[string]any{"template": qwen3PlainTemplate}}
	b := upgradeAgent(t, old, map[string]placed{"q": {Model: "q", EngineModel: "q:latest", Engine: "ollama"}})
	b.upgradePlacedTemplates(context.Background())
	if len(old.creates) != 2 || old.created["template"] != qwen3PlainTemplate || b.placed["q"].ChatTemplate != "" {
		t.Fatalf("creates %d, template now %v, record %+v", len(old.creates), old.created["template"], b.placed["q"])
	}
	// Still served as before: no reasoning_effort forced while the engine has no parser for it.
	if out, _ := b.thinkOffFor("/v1/chat/completions", []byte(`{"model":"q"}`)); string(out) != `{"model":"q"}` {
		t.Fatalf("request changed to %s", out)
	}
}

func TestPlacedEmbeddingModelsStayLoadedNextToTheChatModel(t *testing.T) {
	var mu sync.Mutex
	running := map[string]bool{"qwen3.5-9b:latest": true}
	evictsChat := false
	var embeds []string
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		mu.Lock()
		defer mu.Unlock()
		switch r.URL.Path {
		case "/api/ps":
			list := []string{}
			for m := range running {
				list = append(list, fmt.Sprintf(`{"name":%q}`, m))
			}
			fmt.Fprintf(w, `{"models":[%s]}`, strings.Join(list, ","))
		case "/api/embed":
			var body map[string]any
			_ = json.NewDecoder(r.Body).Decode(&body)
			if in, ok := body["input"].([]any); !ok || len(in) != 0 {
				t.Errorf("the preload carries input: %v", body)
			}
			embeds = append(embeds, body["model"].(string))
			running[body["model"].(string)] = true
			if evictsChat {
				delete(running, "qwen3.5-9b:latest")
			}
			fmt.Fprint(w, `{"embeddings":[]}`)
		default:
			t.Errorf("unexpected Ollama endpoint: %s", r.URL.Path)
		}
	}))
	defer server.Close()
	a := &agent{engine: server.URL, engineTag: "ollama", cfg: Config{Schedule: defaultSchedule()}, stateChanged: make(chan struct{}, 1),
		placed: map[string]placed{
			"qwen3.5-9b": {Model: "qwen3.5-9b", EngineModel: "qwen3.5-9b:latest", Engine: "ollama"},
			"nomic":      {Model: "nomic", EngineModel: "nomic:latest", Engine: "ollama", Kind: "embed"},
		}}
	asked, noRoom := map[string]time.Time{}, map[string]time.Time{}
	warm := func() {
		a.warmEmbedModels(context.Background(), server.Client(), "qwen3.5-9b:latest", asked, noRoom)
	}
	warm()
	if len(embeds) != 1 || embeds[0] != "nomic:latest" {
		t.Fatalf("preloads %v", embeds)
	}
	warm() // loaded and asked a moment ago: nothing to do
	if len(embeds) != 1 {
		t.Fatalf("asked again at once: %v", embeds)
	}
	asked["nomic:latest"] = time.Now().Add(-2 * time.Minute)
	warm() // its keep-alive is restarted once a minute
	if len(embeds) != 2 {
		t.Fatalf("keep-alive not restarted: %v", embeds)
	}
	// It idles out while the chat model is out of memory too: the chat model is loaded first, by the chat warm-up.
	mu.Lock()
	running = map[string]bool{}
	mu.Unlock()
	warm()
	if len(embeds) != 2 {
		t.Fatalf("loaded ahead of the chat model: %v", embeds)
	}
	// On a GPU that holds only one of the two, the load pushes the chat model out: no more loads ahead for an hour.
	mu.Lock()
	running = map[string]bool{"qwen3.5-9b:latest": true}
	evictsChat = true
	mu.Unlock()
	warm()
	if _, ok := noRoom["nomic:latest"]; !ok || len(embeds) != 3 {
		t.Fatalf("no-room not noted: %v %v", noRoom, embeds)
	}
	mu.Lock()
	running = map[string]bool{"qwen3.5-9b:latest": true}
	mu.Unlock()
	warm()
	if len(embeds) != 3 {
		t.Fatalf("loaded again within the hour: %v", embeds)
	}
	// While paused nothing is loaded ahead.
	delete(noRoom, "nomic:latest")
	a.paused = true
	warm()
	if len(embeds) != 3 {
		t.Fatalf("loaded while paused: %v", embeds)
	}
}
