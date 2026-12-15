package main

import (
	"context"
	"testing"
)

// qwen35Info is model_info of the placed Qwen3.5-9B (Ollama 0.40.22 /api/show, 2026-12-14).
func qwen35Info() map[string]any {
	return map[string]any{"general.architecture": "qwen35", "qwen35.context_length": 262144.0, "qwen35.block_count": 32.0,
		"qwen35.attention.head_count": 16.0, "qwen35.attention.head_count_kv": 4.0, "qwen35.attention.key_length": 256.0,
		"qwen35.attention.value_length": 256.0, "qwen35.embedding_length": 4096.0, "qwen35.full_attention_interval": 4.0}
}

const gib = 1 << 30

func TestTheContextFitsTheCacheNextToTheWeights(t *testing.T) {
	s := shapeOf(qwen35Info())
	// 8 of 32 layers keep K and V: 8 x 4 heads x (256+256) x 2 bytes.
	if s.trained != 262144 || s.kvBytesPerToken != 32768 {
		t.Fatalf("shape %+v", s)
	}
	weights, nomic := 5680522464.0/gib, 274290560.0/gib
	cases := []struct {
		budget float64
		want   int
	}{
		{24, 32768},    // the M4
		{7.996, 32768}, // the RTX 4060 laptop: 5.29 + 0.26 + 1 + 0.75 GiB
		{7.0, 16384},
		{6.6, 8192},
		{6.0, 0}, // nothing fits better: the engine's choice stays
		{0, 0},   // no GPU
	}
	for _, c := range cases {
		if got := chooseContext(s, weights, nomic, c.budget); got != c.want {
			t.Errorf("budget %.3f GiB: got %d, want %d", c.budget, got, c.want)
		}
	}
	// Never more than the model was trained for.
	short := modelShape{trained: 8192, kvBytesPerToken: 32768}
	if got := chooseContext(short, 1, 0, 24); got != 8192 {
		t.Errorf("trained 8192: got %d", got)
	}
	if got := chooseContext(modelShape{trained: 4096, kvBytesPerToken: 32768}, 1, 0, 24); got != 0 {
		t.Errorf("trained 4096: got %d", got)
	}
}

func TestModelShapesFromOtherArchitectures(t *testing.T) {
	// Every layer has attention, key length from embedding_length / head_count (Llama 3 8B: 32 x 8 x (128+128) x 2).
	llama := shapeOf(map[string]any{"general.architecture": "llama", "llama.context_length": 131072.0, "llama.block_count": 32.0,
		"llama.attention.head_count": 32.0, "llama.attention.head_count_kv": 8.0, "llama.embedding_length": 4096.0})
	if llama.kvBytesPerToken != 131072 {
		t.Errorf("llama %+v", llama)
	}
	// K/V heads given per layer, zero where a layer has none.
	perLayer := shapeOf(map[string]any{"general.architecture": "x", "x.block_count": 4.0, "x.attention.head_count": 8.0,
		"x.attention.head_count_kv": []any{2.0, 0.0, 2.0, 0.0}, "x.attention.key_length": 64.0, "x.attention.value_length": 64.0})
	if perLayer.kvBytesPerToken != 4*128*2 {
		t.Errorf("per layer %+v", perLayer)
	}
	if s := shapeOf(map[string]any{"x.block_count": 4.0}); s.kvBytesPerToken != 0 {
		t.Errorf("no architecture: %+v", s)
	}
	if s := shapeOf(nil); s.kvBytesPerToken != 0 {
		t.Errorf("nil: %+v", s)
	}
}

func TestNumCtxIsReadFromTheParametersText(t *testing.T) {
	if n := numCtxParam("stop \"<|im_end|>\"\nnum_ctx 32768\nstop \"<|im_start|>\""); n != 32768 {
		t.Fatalf("got %d", n)
	}
	if n := numCtxParam("stop \"<|im_end|>\""); n != 0 {
		t.Fatalf("got %d", n)
	}
}

func TestAPlacedQwen35GetsA32KContext(t *testing.T) {
	ollama := &fakeOllama{blobs: map[string][]byte{}, modelInfo: qwen35Info()}
	a := placeQwen3(t, ollama, "qwen3")
	if len(a.placed) != 1 {
		t.Fatalf("placed %v", a.placed)
	}
	params, _ := ollama.created["parameters"].(map[string]any)
	if params["num_ctx"] != 32768.0 || params["stop"] == nil {
		t.Fatalf("parameters %v", params)
	}
	if ollama.created["template"] != qwen3Template || ollama.created["parser"] != "qwen3.5" {
		t.Fatalf("the context change lost the template or parser: %v", ollama.created)
	}
}

func TestTheStartUpgradeGivesAPlacedModelItsContextOnce(t *testing.T) {
	// Placed by 0.2.14: current template and parser, no num_ctx.
	ollama := &fakeOllama{blobs: map[string][]byte{}, modelInfo: qwen35Info(), created: map[string]any{"model": "qwen3.5-9b",
		"template": qwen3Template, "parser": "qwen3.5", "parameters": map[string]any{"stop": []any{"<|im_end|>", "<|im_start|>"}}}}
	a := upgradeAgent(t, ollama, map[string]placed{"qwen3.5-9b": {Model: "qwen3.5-9b", Placement: "pl-1",
		EngineModel: "qwen3.5-9b:latest", Engine: "ollama", ChatTemplate: "qwen3", Bytes: 5680522464},
		"nomic": {Model: "nomic", EngineModel: "nomic:latest", Engine: "ollama", Kind: "embed", Bytes: 274290560}})
	a.memoryGiB = 7.996
	a.upgradePlacedTemplates(context.Background())
	if len(ollama.creates) != 1 {
		t.Fatalf("creates %v", ollama.creates)
	}
	params, _ := ollama.created["parameters"].(map[string]any)
	if params["num_ctx"] != 32768.0 || ollama.created["template"] != qwen3Template || ollama.created["parser"] != "qwen3.5" {
		t.Fatalf("engine model now %v", ollama.created)
	}
	a.upgradePlacedTemplates(context.Background())
	if len(ollama.creates) != 1 {
		t.Fatalf("created again: %v", ollama.creates[1:])
	}
	// A smaller card: a later start lowers it, and does not drop it when nothing fits.
	a.memoryGiB = 7.0
	a.upgradePlacedTemplates(context.Background())
	if params, _ := ollama.created["parameters"].(map[string]any); params["num_ctx"] != 16384.0 {
		t.Fatalf("on 7 GiB: %v", params)
	}
	a.memoryGiB = 5
	a.upgradePlacedTemplates(context.Background())
	if len(ollama.creates) != 2 {
		t.Fatalf("nothing fits, yet created: %v", ollama.creates[2:])
	}
}

func TestAPlacedModelFromBefore0214GetsTemplateAndContextInOneCreate(t *testing.T) {
	ollama := &fakeOllama{blobs: map[string][]byte{}, modelInfo: qwen35Info(), created: map[string]any{"model": "qwen3.5-9b",
		"template": qwen3PlainTemplate, "parameters": map[string]any{"stop": []any{"<|im_end|>", "<|im_start|>"}}}}
	a := upgradeAgent(t, ollama, map[string]placed{"qwen3.5-9b": {Model: "qwen3.5-9b", Placement: "pl-1",
		EngineModel: "qwen3.5-9b:latest", Engine: "ollama", Bytes: 5680522464}})
	a.memoryGiB = 24
	a.upgradePlacedTemplates(context.Background())
	params, _ := ollama.created["parameters"].(map[string]any)
	if len(ollama.creates) != 1 || ollama.created["template"] != qwen3Template || params["num_ctx"] != 32768.0 {
		t.Fatalf("creates %d, engine model now %v", len(ollama.creates), ollama.created)
	}
}
