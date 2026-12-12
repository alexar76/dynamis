package main

import (
	"math"
	"testing"
	"time"
)

func TestSpeedsAreFittedFromRecentRequests(t *testing.T) {
	// 200 prompt tok/s and 25 output tok/s, exactly.
	var s []sample
	for _, p := range [][2]float64{{1000, 50}, {13000, 60}, {300, 200}, {5000, 20}} {
		s = append(s, sample{p[0], p[1], p[0]/200 + p[1]/25})
	}
	prefill, gen := speeds(s)
	if math.Abs(prefill-200) > 1 || math.Abs(gen-25) > 0.2 {
		t.Errorf("prefill %.1f gen %.2f", prefill, gen)
	}
	if p, g := speeds(nil); p != defaultPrefill || g != defaultGen {
		t.Error("defaults until measured")
	}
}

func TestOneSlotStaysForLightRequests(t *testing.T) {
	a := &agent{cfg: Config{Concurrent: 2}}
	if ok, _ := a.admit("h1", "m", 100); !ok {
		t.Fatal("the first heavy request runs")
	}
	ok, freeIn := a.admit("h2", "m", 100)
	if ok || freeIn < 99 || freeIn > 101 {
		t.Errorf("a second heavy request waits for the first: ok=%v freeIn=%v", ok, freeIn)
	}
	if ok, _ := a.admit("l1", "m", 2); !ok {
		t.Error("a light request takes the slot kept for it")
	}
	ok, freeIn = a.admit("l2", "m", 2)
	if ok || freeIn > 3 {
		t.Errorf("all slots taken: the next light request waits for the light one: ok=%v freeIn=%v", ok, freeIn)
	}
	v := a.load()
	if v.Running != 2 || v.HeavyRunning != 1 || v.Slots != 2 || v.DrainSec < 99 || v.HeavyFreeInSec < 99 {
		t.Errorf("load: %+v", v)
	}
	a.release("l1")
	if v := a.load(); v.FreeInSec != 0 || v.HeavyFreeInSec < 99 {
		t.Errorf("after the light one: a light request starts now, a heavy one still waits: %+v", v)
	}
}

func TestASingleSlotProviderTakesHeavyRequests(t *testing.T) {
	a := &agent{cfg: Config{Concurrent: 1}}
	if ok, _ := a.admit("h1", "m", 100); !ok {
		t.Error("with one slot there is nothing to keep back")
	}
}

func TestEstimateUsesTheModelsMeasuredSpeed(t *testing.T) {
	a := &agent{}
	body := []byte(`{"model":"m","max_tokens":300,"messages":[{"role":"user","content":"` + string(make([]byte, 0)) + `hi"}]}`)
	before := a.estimate("m", body)
	a.learn("m", 4000, 100, 4*time.Second)
	a.learn("m", 100, 400, 8*time.Second)
	if after := a.estimate("m", body); after >= before {
		t.Errorf("a fast measured model is expected sooner: before %.2f after %.2f", before, after)
	}
}
