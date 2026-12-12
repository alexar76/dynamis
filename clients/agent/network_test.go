package main

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"
)

func TestEngineMetadataDoesNotFollowRedirects(t *testing.T) {
	target := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		t.Error("engine request followed a redirect")
		w.WriteHeader(http.StatusBadRequest)
	}))
	defer target.Close()
	engine := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		http.Redirect(w, r, target.URL, http.StatusFound)
	}))
	defer engine.Close()

	a := &agent{engine: engine.URL, engineTag: "lmstudio"}
	if got := a.models(); len(got) != 0 {
		t.Fatalf("unexpected models: %v", got)
	}
	if !a.wouldLoadContext(context.Background(), []byte(`{"model":"test"}`)) {
		t.Fatal("the model must be refused when its load state is unavailable")
	}
}

func TestTunnelCapacityIncludesModelLookup(t *testing.T) {
	started := make(chan struct{})
	cancelled := make(chan struct{})
	engine := httptest.NewServer(http.HandlerFunc(func(_ http.ResponseWriter, r *http.Request) {
		close(started)
		<-r.Context().Done()
		close(cancelled)
	}))
	defer engine.Close()

	connection, closeConnection := context.WithCancel(context.Background())
	defer closeConnection()
	a := &agent{
		cfg: Config{Concurrent: 1, Schedule: defaultSchedule()}, engine: engine.URL,
		inflight: map[string]context.CancelFunc{},
	}
	responses := make(chan frame, 2)
	write := func(b []byte) error {
		var f frame
		err := json.Unmarshal(b, &f)
		responses <- f
		return err
	}
	m := frame{"path": "/v1/chat/completions", "method": "POST"}
	a.startRequest(connection, "first", m, write)
	select {
	case <-started:
	case <-time.After(5 * time.Second):
		t.Fatal("request did not reach the engine")
	}
	a.startRequest(connection, "first", m, write)
	a.startRequest(connection, "second", m, write)
	select {
	case reply := <-responses:
		if reply["rid"] != "second" || reply["status"] != float64(http.StatusTooManyRequests) {
			t.Fatalf("unexpected response: %v", reply)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("second request was not refused")
	}
	closeConnection()
	select {
	case <-cancelled:
	case <-time.After(5 * time.Second):
		t.Fatal("closing the tunnel did not cancel the model lookup")
	}
}
