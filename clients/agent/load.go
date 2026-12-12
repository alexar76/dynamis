package main

import (
	"encoding/json"
	"math"
	"sort"
	"time"
)

// Load: how busy this provider is and when it frees, so buyers and the market route around a long job instead of
// queueing blindly behind it.
//
//   - Each model's prompt speed and generation speed are fitted from its recent finished requests
//     (seconds ≈ promptTokens/prefill + outputTokens/gen, least squares over the last 24).
//   - Each incoming request is estimated from its size before it runs.
//   - A request expected to take more than heavySeconds is heavy. Heavy requests may hold at most slots-1 slots, so
//     one slot always stays for light requests and a short question never waits behind a long agent prompt.
//   - The agent reports its load the moment it changes: slots, running, seconds until a slot frees (for a light and
//     for a heavy request) and until all work drains.

const (
	heavySeconds   = 20.0
	defaultPrefill = 150.0 // tokens per second, until measured
	defaultGen     = 20.0
	sampleWindow   = 24
)

type sample struct{ prompt, out, seconds float64 }

type job struct {
	model   string
	started time.Time
	expect  float64
	heavy   bool
}

// speeds fits tokens per second for prompt and output from recent samples; defaults until two samples disagree enough.
func speeds(samples []sample) (prefill, gen float64) {
	var spp, spc, scc, spt, sct float64
	for _, s := range samples {
		spp += s.prompt * s.prompt
		spc += s.prompt * s.out
		scc += s.out * s.out
		spt += s.prompt * s.seconds
		sct += s.out * s.seconds
	}
	det := spp*scc - spc*spc
	if len(samples) >= 2 && det > 1e-6*spp*scc {
		x := (spt*scc - sct*spc) / det // seconds per prompt token
		y := (spp*sct - spc*spt) / det // seconds per output token
		if x > 0 && y > 0 {
			return 1 / x, 1 / y
		}
	}
	// One kind of sample only: attribute the time in proportion, with the default ratio between the two speeds.
	var t, wp, wc float64
	for _, s := range samples {
		t += s.seconds
		wp += s.prompt / defaultPrefill
		wc += s.out / defaultGen
	}
	if t > 0 && wp+wc > 0 {
		k := t / (wp + wc)
		return defaultPrefill / k, defaultGen / k
	}
	return defaultPrefill, defaultGen
}

// estimate is the expected seconds for a request body on this model: prompt from the body's size, output as a third of
// its max_tokens (most answers stop well before the cap), at least 64 tokens.
func (a *agent) estimate(model string, body []byte) float64 {
	var b struct {
		MaxTokens int `json:"max_tokens"`
	}
	_ = json.Unmarshal(body, &b)
	prompt := float64(len(body)) / 4
	out := math.Max(64, float64(b.MaxTokens)/3)
	a.mu.Lock()
	prefill, gen := speeds(a.samples[model])
	a.mu.Unlock()
	return prompt/prefill + out/gen
}

// learn records a finished request's size and time for its model.
func (a *agent) learn(model string, prompt, out int, d time.Duration) {
	if prompt+out <= 0 || d <= 0 {
		return
	}
	a.mu.Lock()
	defer a.mu.Unlock()
	if a.samples == nil {
		a.samples = map[string][]sample{}
	}
	s := append(a.samples[model], sample{float64(prompt), float64(out), d.Seconds()})
	if len(s) > sampleWindow {
		s = s[len(s)-sampleWindow:]
	}
	a.samples[model] = s
}

type loadView struct {
	Slots          int     `json:"slots"`
	Running        int     `json:"running"`
	HeavyRunning   int     `json:"heavyRunning"`
	FreeInSec      float64 `json:"freeInSec"`      // until a light request can start
	HeavyFreeInSec float64 `json:"heavyFreeInSec"` // until a heavy request can start
	DrainSec       float64 `json:"drainSec"`       // until everything running now is done
}

// loadLocked computes the load view; a.mu must be held.
func (a *agent) loadLocked(now time.Time) loadView {
	slots := a.cfg.Concurrent
	heavyCap := slots
	if slots >= 2 {
		heavyCap = slots - 1
	}
	v := loadView{Slots: slots, Running: len(a.jobs_)}
	var left, heavyLeft []float64
	for _, j := range a.jobs_ {
		r := math.Max(0, j.expect-now.Sub(j.started).Seconds())
		left = append(left, r)
		if j.heavy {
			v.HeavyRunning++
			heavyLeft = append(heavyLeft, r)
		}
		v.DrainSec = math.Max(v.DrainSec, r)
	}
	sort.Float64s(left)
	sort.Float64s(heavyLeft)
	// A light request starts when the running count drops below the slots; a heavy one also needs the heavy count
	// below its cap. Each wait is the remaining time of the job whose end makes room.
	if v.Running >= slots {
		v.FreeInSec = left[v.Running-slots]
	}
	v.HeavyFreeInSec = v.FreeInSec
	if v.HeavyRunning >= heavyCap {
		v.HeavyFreeInSec = math.Max(v.HeavyFreeInSec, heavyLeft[v.HeavyRunning-heavyCap])
	}
	round := func(x float64) float64 { return math.Ceil(x) }
	v.FreeInSec, v.HeavyFreeInSec, v.DrainSec = round(v.FreeInSec), round(v.HeavyFreeInSec), round(v.DrainSec)
	return v
}

func (a *agent) load() loadView {
	a.mu.Lock()
	defer a.mu.Unlock()
	return a.loadLocked(time.Now())
}

// admit takes a slot for this request or says when one frees. Heavy requests leave one slot to light ones.
func (a *agent) admit(rid, model string, expect float64) (ok bool, freeIn float64) {
	a.mu.Lock()
	defer a.mu.Unlock()
	if a.jobs_ == nil {
		a.jobs_ = map[string]job{}
	}
	now := time.Now()
	v := a.loadLocked(now)
	heavy := expect > heavySeconds
	wait := v.FreeInSec
	if heavy {
		wait = v.HeavyFreeInSec
	}
	full := v.Running >= v.Slots
	if heavy && v.Slots >= 2 && v.HeavyRunning >= v.Slots-1 {
		full = true
	}
	if full {
		return false, math.Max(1, wait)
	}
	a.jobs_[rid] = job{model: model, started: now, expect: expect, heavy: heavy}
	return true, 0
}

func (a *agent) release(rid string) {
	a.mu.Lock()
	delete(a.jobs_, rid)
	a.mu.Unlock()
}

// sendLoad tells the server the load right away (also part of every state frame).
func (a *agent) sendLoad() {
	_ = a.send(frame{"type": "load", "load": a.load()})
}
