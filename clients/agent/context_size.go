package main

import (
	"math"
	"strconv"
	"strings"
)

// Context length of placed chat models (from 0.2.15).
//
// Ollama 0.40 picks a model's context from the GPU's total memory when neither the model nor OLLAMA_CONTEXT_LENGTH
// sets one: 4096 below 23 GiB, 32768 below 47 GiB. The owner's M4 (24 GiB for models) and RTX 4060 laptop (8 GiB) both
// served Qwen3.5-9B with 4096 tokens, too few for an agent's tool loop (2026-12-14). The agent now writes num_ctx into
// each placed chat model: the largest of 32K, 16K and 8K that the model was trained for and whose cache fits next to
// the weights of every placed model in the memory the GPU has. If none fits, the engine's choice stays.
var placedContextSteps = []int{32768, 16384, 8192}

// contextOverheadGiB covers the engine's compute buffers and the GPU runtime itself.
const contextOverheadGiB = 0.75

// modelShape is what the context choice needs from the engine's view of a model (/api/show model_info).
type modelShape struct {
	trained         int     // context length the model was trained with; 0 when not given
	kvBytesPerToken float64 // f16 K and V cache per token of context; 0 when unknown
}

// shapeOf reads a GGUF architecture's fields from model_info: "<arch>.context_length", "<arch>.block_count",
// "<arch>.attention.head_count_kv" (a number, or one number per layer), "<arch>.attention.key_length" and
// value_length (else embedding_length / head_count), and "<arch>.full_attention_interval": Qwen3.5 keeps a K/V cache
// in only one layer of four, the others hold a fixed-size state.
func shapeOf(info map[string]any) modelShape {
	arch, _ := info["general.architecture"].(string)
	if arch == "" {
		return modelShape{}
	}
	num := func(key string) float64 {
		switch v := info[arch+"."+key].(type) {
		case float64:
			return v
		case []any:
			s := 0.0
			for _, x := range v {
				if f, ok := x.(float64); ok {
					s += f
				}
			}
			return s
		}
		return 0
	}
	perLayer := func(key string) bool { _, ok := info[arch+"."+key].([]any); return ok }
	s := modelShape{trained: int(num("context_length"))}
	layers, heads, kvHeads := num("block_count"), num("attention.head_count"), num("attention.head_count_kv")
	if layers <= 0 {
		return s
	}
	if kvHeads <= 0 {
		kvHeads = heads
	}
	keyLen, valLen := num("attention.key_length"), num("attention.value_length")
	if keyLen <= 0 || valLen <= 0 {
		if heads <= 0 || perLayer("attention.head_count") {
			return s
		}
		keyLen = num("embedding_length") / heads
		valLen = keyLen
	}
	// kvHeads summed over the layers when given per layer (zero for layers without attention); else per layer.
	total := kvHeads
	if !perLayer("attention.head_count_kv") {
		kvLayers := layers
		if every := num("full_attention_interval"); every > 1 {
			kvLayers = math.Ceil(layers / every)
		}
		total = kvHeads * kvLayers
	}
	s.kvBytesPerToken = total * (keyLen + valLen) * 2
	return s
}

// chooseContext returns the context to write into a placed chat model, or 0 to leave the engine's choice. weightsGiB is
// this model's file, othersGiB the files of the other placed models (an embedding model stays loaded next to it), and
// budgetGiB the memory the GPU has for models.
func chooseContext(s modelShape, weightsGiB, othersGiB, budgetGiB float64) int {
	if s.kvBytesPerToken <= 0 || budgetGiB <= 0 {
		return 0
	}
	for _, c := range placedContextSteps {
		if s.trained > 0 && c > s.trained {
			continue
		}
		need := weightsGiB + othersGiB + s.kvBytesPerToken*float64(c)/(1<<30) + contextOverheadGiB
		if need <= budgetGiB {
			return c
		}
	}
	return 0
}

// numCtxParam reads num_ctx from the "parameters" text of /api/show ("num_ctx 32768" on its own line); 0 if unset.
func numCtxParam(parameters string) int {
	for _, line := range strings.Split(parameters, "\n") {
		f := strings.Fields(line)
		if len(f) == 2 && f[0] == "num_ctx" {
			n, _ := strconv.Atoi(f[1])
			return n
		}
	}
	return 0
}

// modelMemoryGiB is the memory the GPU has for models: a discrete card's total, or the share of unified memory macOS
// lets the GPU wire. 0 without a GPU: then no context is written.
func (a *agent) modelMemoryGiB() float64 {
	if a.memoryGiB > 0 {
		return a.memoryGiB
	}
	return detectGpu().VramTotalGb
}
