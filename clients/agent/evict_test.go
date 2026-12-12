package main

import (
	"context"
	"net/http"
	"net/http/httptest"
	"testing"
)

func TestABuyerCannotMakeLMStudioLoadAModel(t *testing.T) {
	lm := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Write([]byte(`{"data":[{"id":"qwen","state":"loaded"},{"id":"big-27b","state":"not-loaded"}]}`))
	}))
	defer lm.Close()
	a := &agent{engine: lm.URL, engineTag: "lmstudio", inflight: map[string]context.CancelFunc{}}
	if !a.wouldLoadContext(context.Background(), []byte(`{"model":"big-27b"}`)) {
		t.Error("a model that is not loaded must not be loaded for a buyer")
	}
	if a.wouldLoadContext(context.Background(), []byte(`{"model":"qwen"}`)) {
		t.Error("the loaded model is served")
	}
	if !a.wouldLoadContext(context.Background(), []byte(`{"model":"unknown"}`)) {
		t.Error("an unknown model is not served")
	}
	a.engineTag = "ollama"
	if a.wouldLoadContext(context.Background(), []byte(`{"model":"big-27b"}`)) {
		t.Error("Ollama schedules loads itself")
	}
}

func TestReasoningIsSeenInTheAnswerNotGuessedFromTheName(t *testing.T) {
	if !sawReasoning([]byte(`{"choices":[{"message":{"content":"","reasoning_content":"let me think"}}]}`)) {
		t.Error("a whole answer with hidden thinking")
	}
	if sawReasoning([]byte(`{"choices":[{"message":{"content":"SAFE"}}]}`)) {
		t.Error("a plain answer")
	}
	if !sawReasoning([]byte("data: {\"choices\":[{\"delta\":{\"reasoning_content\":\"hm\"}}]}\n")) {
		t.Error("a streamed answer with hidden thinking")
	}
}

func TestOllamaFactsComeFromShow(t *testing.T) {
	ol := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Write([]byte(`{"capabilities":["completion","tools"],"model_info":{"qwen2.context_length":32768},"details":{"quantization_level":"Q4_K_M"}}`))
	}))
	defer ol.Close()
	a := &agent{engine: ol.URL, engineTag: "ollama"}
	f := a.ollamaShow(&http.Client{}, "qwen2.5:7b")
	if f["tools"] != true || f["contextLength"] != 32768 || f["quant"] != "Q4_K_M" || f["reasoning"] != nil {
		t.Errorf("facts: %v", f)
	}
}

func TestOllamaReportsActiveContextSeparately(t *testing.T) {
	active := make(chan bool, 2)
	ol := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/v1/models":
			_, _ = w.Write([]byte(`{"data":[{"id":"qwen2.5:7b"}]}`))
		case "/api/ps":
			if <-active {
				_, _ = w.Write([]byte(`{"models":[{"name":"qwen2.5:7b","context_length":4096}]}`))
			} else {
				_, _ = w.Write([]byte(`{"models":[]}`))
			}
		case "/api/show":
			_, _ = w.Write([]byte(`{"model_info":{"qwen2.context_length":32768}}`))
		}
	}))
	defer ol.Close()
	a := &agent{engine: ol.URL, engineTag: "ollama"}
	active <- false
	row := a.engineModels()[0]
	if row["loaded"] != false || row["contextLength"] != 32768 || row["activeContextLength"] != nil {
		t.Fatalf("unloaded model: %v", row)
	}
	active <- true
	row = a.engineModels()[0]
	if row["loaded"] != true || row["contextLength"] != 4096 || row["activeContextLength"] != 4096 || row["maxContext"] != 32768 {
		t.Fatalf("loaded model: %v", row)
	}
}
