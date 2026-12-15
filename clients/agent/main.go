// dynamis-agent: shares this computer's GPU with the DYNAMIS federation.
//
// One file, no installer: it finds the GPU and a local model engine (Ollama or LM Studio), creates its key on first
// run, keeps one outbound connection to the DYNAMIS server (no open ports), announces what it can run, and answers
// buyers' OpenAI-compatible requests with the local engine. Nothing else on this computer is reachable through it.
package main

import (
	"bytes"
	"context"
	"crypto/ed25519"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"log"
	"math"
	"net"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"os/signal"
	"path/filepath"
	"regexp"
	"runtime"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"
)

const version = "0.2.16"

const maxConcurrent = 16

type Config struct {
	Server string `json:"server"`
	Wallet string `json:"wallet,omitempty"`
	Site   string `json:"site,omitempty"`
	Region string `json:"region,omitempty"`
	Engine string `json:"engine,omitempty"` // base URL of an OpenAI-compatible engine; found automatically when empty
	// An installed Ollama model to preload when the engine is idle. Empty leaves loading to Ollama.
	OllamaWarmModel string `json:"ollamaWarmModel,omitempty"`
	// Price per 1M output tokens in USD shown in the catalogue. Pilot: requests are served without payment.
	PricePerMOut float64 `json:"pricePerMOut"`
	// Longest answer a buyer may ask for, and how many requests run at once.
	MaxTokens  int `json:"maxTokens"`
	Concurrent int `json:"concurrent"`
	// When buyers may come in, and the owner's electricity price (for the app's profit estimate).
	Schedule          Schedule `json:"schedule"`
	ElectricityPerKwh float64  `json:"electricityPerKwh"`
	// Paused by the owner (panel, app or -pause); kept across restarts.
	Paused bool `json:"paused,omitempty"`
	// Placements (place.go): whether the DYNAMIS operator may put store models on this GPU, within Schedule.DiskGb.
	AcceptPlacements  bool     `json:"acceptPlacements,omitempty"`
	StoreKeys         []string `json:"storeKeys,omitempty"`  // extra store signing keys (base64 Ed25519)
	StoreBases        []string `json:"storeBases,omitempty"` // extra store URLs besides the server's own /store
	LmstudioModelsDir string   `json:"lmstudioModelsDir,omitempty"`
	// Isolation (isolation.go): how the owner separated this agent and its engine from their own files: machine, vm
	// or user. Placements need it; the agent checks what it can, the rest is the owner's statement.
	Isolation string `json:"isolation,omitempty"`
	// Enclave mode (attest.go): only inside an AMD SEV-SNP confidential VM with an NVIDIA CC GPU.
	// PlacedOnly: serve store placements only, never the owner's own engine models (a dedicated store host).
	PlacedOnly         bool   `json:"placedOnly,omitempty"`
	Enclave            bool   `json:"enclave,omitempty"`
	TsmPath            string `json:"tsmPath,omitempty"`
	GpuEvidenceCommand string `json:"gpuEvidenceCommand,omitempty"`
}

type Gpu struct {
	Name         string  `json:"name"`
	VramTotalGb  float64 `json:"vramTotalGb"`
	VramFreeGb   float64 `json:"vramFreeGb"`
	BandwidthGbs float64 `json:"bandwidthGbs"`
	Unified      bool    `json:"unified,omitempty"`
}

type agent struct {
	cfg           Config
	key           ed25519.PrivateKey
	engine        string
	engineTag     string
	engineVersion string  // Ollama's /api/version at start; empty when unknown
	memoryGiB     float64 // memory for models; set by tests, else detectGpu (context_size.go)
	mu            sync.Mutex
	revocationsMu sync.Mutex // one writer of revocations.json at a time
	ws            *wsConn
	served        int
	tokens        int
	tokSec        float64
	providerID    string
	inflight      map[string]context.CancelFunc // rid -> stop the engine request when the buyer is gone
	reasoning     map[string]bool               // models seen answering with hidden thinking (reasoning_content)
	showCache     map[string]map[string]any     // Ollama /api/show facts per model
	jobs          []Job
	jobs_         map[string]job      // running requests, for the load view (load.go)
	samples       map[string][]sample // recent request sizes and times per model (load.go)
	paused        bool
	pilotOff      bool
	stateChanged  chan struct{}     // asks the tunnel heartbeat to publish refreshed model state
	seal          *sealKeys         // key for sealed requests (seal.go)
	placed        map[string]placed // store models placed here, by store id (place.go)
	cert          map[string]any    // the key broker's certificate, enclave mode only (attest.go)
	nextNonce     []byte
}

func homeDir() string {
	if d := os.Getenv("DYNAMIS_HOME"); d != "" {
		return d
	}
	h, _ := os.UserHomeDir()
	return filepath.Join(h, ".dynamis")
}

func loadKey(dir string) (ed25519.PrivateKey, error) {
	p := filepath.Join(dir, "key")
	if b, err := os.ReadFile(p); err == nil {
		seed, err := base64.StdEncoding.DecodeString(strings.TrimSpace(string(b)))
		if err != nil || len(seed) != ed25519.SeedSize {
			return nil, fmt.Errorf("%s is not a key this agent wrote", p)
		}
		return ed25519.NewKeyFromSeed(seed), nil
	}
	_, priv, err := ed25519.GenerateKey(rand.Reader)
	if err != nil {
		return nil, err
	}
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return nil, err
	}
	return priv, os.WriteFile(p, []byte(base64.StdEncoding.EncodeToString(priv.Seed())), 0o600)
}

// walletRe is an EVM address as used on Base. Payouts go there in USDC; the agent stores only the address.
var walletRe = regexp.MustCompile(`^0x[0-9a-fA-F]{40}$`)

func loadConfig(dir string) Config {
	c := Config{Server: "wss://dynamis.modelmarket.dev/v1/tunnel", PricePerMOut: 0.10, MaxTokens: 4096, Concurrent: 2, Schedule: defaultSchedule(), ElectricityPerKwh: 0.30}
	if b, err := os.ReadFile(filepath.Join(dir, "config.json")); err == nil {
		_ = json.Unmarshal(b, &c)
	}
	return c
}

func saveConfig(dir string, c Config) error {
	b, err := json.MarshalIndent(c, "", "  ")
	if err != nil {
		return err
	}
	f, err := os.CreateTemp(dir, ".config-*")
	if err != nil {
		return err
	}
	defer os.Remove(f.Name())
	_, writeErr := f.Write(b)
	closeErr := f.Close()
	if err := errors.Join(writeErr, closeErr); err != nil {
		return err
	}
	return os.Rename(f.Name(), filepath.Join(dir, "config.json"))
}

// ── hardware ───────────────────────────────────────────────────────────────

func detectGpu() Gpu {
	if out, err := nvidiaCommand("--query-gpu=name,memory.total,memory.used", "--format=csv,noheader,nounits").Output(); err == nil {
		f := strings.Split(strings.Split(strings.TrimSpace(string(out)), "\n")[0], ",")
		if len(f) >= 3 {
			total, _ := strconv.ParseFloat(strings.TrimSpace(f[1]), 64)
			used, _ := strconv.ParseFloat(strings.TrimSpace(f[2]), 64)
			name := strings.TrimSpace(f[0])
			return Gpu{Name: name, VramTotalGb: total / 1024, VramFreeGb: (total - used) / 1024, BandwidthGbs: nvidiaBandwidth(name)}
		}
	}
	if runtime.GOOS == "darwin" {
		chip, _ := exec.Command("sysctl", "-n", "machdep.cpu.brand_string").Output()
		mem, _ := exec.Command("sysctl", "-n", "hw.memsize").Output()
		bytes, _ := strconv.ParseFloat(strings.TrimSpace(string(mem)), 64)
		name := strings.TrimSpace(string(chip))
		total := bytes / (1 << 30)
		// macOS lets the GPU wire about 75 % of unified memory by default.
		return Gpu{Name: name, VramTotalGb: total * 0.75, VramFreeGb: total * 0.75, BandwidthGbs: appleBandwidth(name), Unified: true}
	}
	return Gpu{Name: "CPU only", BandwidthGbs: 40}
}

// Published memory bandwidth (GB/s) of common cards; an estimate is replaced by the measured speed later.
func nvidiaBandwidth(name string) float64 {
	n := strings.ToLower(name)
	table := []struct {
		k string
		v float64
	}{{"4090", 1008}, {"4080", 717}, {"4070 ti", 504}, {"4070 laptop", 256}, {"4070", 504}, {"4060 ti", 288}, {"4060 laptop", 256}, {"4060", 272}, {"4050", 192},
		{"3090", 936}, {"3080 laptop", 448}, {"3080", 760}, {"3070 laptop", 448}, {"3070", 448}, {"3060 laptop", 336}, {"3060", 360}, {"3050", 224}, {"2080", 448}, {"2070", 448}, {"2060", 336}}
	for _, t := range table {
		if strings.Contains(n, t.k) {
			return t.v
		}
	}
	return 256
}

func appleBandwidth(name string) float64 {
	n := strings.ToLower(name)
	switch {
	case strings.Contains(n, "ultra"):
		return 800
	case strings.Contains(n, "max"):
		return 400
	case strings.Contains(n, "pro"):
		return 200
	case strings.Contains(n, "m4"):
		return 120
	case strings.Contains(n, "m1"):
		return 68
	default:
		return 100
	}
}

// ── engine ─────────────────────────────────────────────────────────────────

var engineTransport = &http.Transport{
	DialContext: (&net.Dialer{
		Timeout: 4 * time.Second,
		Control: func(_, addr string, _ syscall.RawConn) error {
			host, _, err := net.SplitHostPort(addr)
			if err != nil || !net.ParseIP(host).IsLoopback() {
				return errors.New("engine connections must stay on loopback")
			}
			return nil
		},
	}).DialContext,
	MaxResponseHeaderBytes: 64 << 10,
	IdleConnTimeout:        30 * time.Second,
	TLSHandshakeTimeout:    4 * time.Second,
}

func engineClient(timeout time.Duration) *http.Client {
	return &http.Client{
		Transport: engineTransport,
		Timeout:   timeout,
		CheckRedirect: func(*http.Request, []*http.Request) error {
			return http.ErrUseLastResponse
		},
	}
}

var httpc = engineClient(0)

func validateEngine(raw string) bool {
	if raw == "" {
		return true
	}
	u, err := url.Parse(raw)
	if err != nil || (u.Scheme != "http" && u.Scheme != "https") || u.User != nil ||
		u.RawQuery != "" || u.Fragment != "" || (u.Path != "" && u.Path != "/") {
		return false
	}
	ip := net.ParseIP(u.Hostname())
	return u.Hostname() == "localhost" || (ip != nil && ip.IsLoopback())
}

func findEngine(cfg Config) (string, string) {
	c := engineClient(3 * time.Second)
	if cfg.Engine != "" {
		// An engine the owner named is the only one. Falling back to another port could reach an engine of another
		// account on this computer (127.0.0.1 is shared by all of them), which is what -isolation user keeps apart.
		url := strings.TrimRight(cfg.Engine, "/")
		if !engineAnswers(c, url+"/v1/models") {
			return "", ""
		}
		return url, engineKind(c, url)
	}
	cands := []struct{ url, tag string }{{"http://127.0.0.1:11434", "ollama"}, {"http://127.0.0.1:1234", "lmstudio"}, {"http://127.0.0.1:8080", "llama.cpp"}}
	for _, e := range cands {
		if engineAnswers(c, e.url+"/v1/models") {
			return e.url, e.tag
		}
	}
	return "", ""
}

func engineAnswers(c *http.Client, url string) bool {
	r, err := c.Get(url)
	if err != nil {
		return false
	}
	r.Body.Close()
	return r.StatusCode == 200
}

// engineKind tells Ollama and LM Studio apart by their own APIs, so a named engine still takes placements.
func engineKind(c *http.Client, url string) string {
	if r, err := c.Get(url + "/api/version"); err == nil {
		var v struct {
			Version string `json:"version"`
		}
		ok := r.StatusCode == 200 && json.NewDecoder(io.LimitReader(r.Body, 4096)).Decode(&v) == nil && v.Version != ""
		r.Body.Close()
		if ok {
			return "ollama"
		}
	}
	if r, err := c.Get(url + "/api/v1/models"); err == nil {
		var list struct {
			Models *[]json.RawMessage `json:"models"`
		}
		ok := r.StatusCode == 200 && json.NewDecoder(io.LimitReader(r.Body, maxBodyBytes)).Decode(&list) == nil && list.Models != nil
		r.Body.Close()
		if ok {
			return "lmstudio"
		}
	}
	return "custom"
}

func (a *agent) models() []map[string]any {
	return a.modelsContext(context.Background())
}

func (a *agent) modelsContext(ctx context.Context) []map[string]any {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, a.engine+"/v1/models", nil)
	if err != nil {
		return nil
	}
	r, err := engineClient(5 * time.Second).Do(req)
	if err != nil {
		return nil
	}
	defer r.Body.Close()
	var body struct {
		Data []struct {
			ID string `json:"id"`
		} `json:"data"`
	}
	if r.StatusCode != http.StatusOK || json.NewDecoder(io.LimitReader(r.Body, maxBodyBytes)).Decode(&body) != nil {
		return nil
	}
	out := []map[string]any{}
	for _, m := range body.Data {
		kind := "chat"
		if strings.Contains(strings.ToLower(m.ID), "embed") {
			kind = "embed"
		}
		id := a.storeID(m.ID)
		if a.cfg.PlacedOnly && id == m.ID && !a.isPlaced(id) {
			continue
		}
		if k := a.placedKind(id); k != "" {
			kind = k // a placed model's kind is the one the store signed, not a guess from its name
		}
		out = append(out, map[string]any{"id": id, "engine": a.engineTag, "kind": kind, "installed": true})
	}
	return out
}

// ── tunnel ─────────────────────────────────────────────────────────────────

type frame map[string]any

func (a *agent) send(f frame) error {
	b, _ := json.Marshal(f)
	a.mu.Lock()
	ws := a.ws
	a.mu.Unlock()
	if ws == nil {
		return errors.New("not connected")
	}
	return ws.WriteText(b)
}

func (a *agent) state() frame {
	gpu := detectGpu()
	a.mu.Lock()
	tokSec, cfg, pilot := a.tokSec, a.cfg, !a.pilotOff
	status := "serving"
	if a.paused || !cfg.Schedule.open(time.Now()) {
		status = "paused" // the market then sends nobody here
	}
	a.mu.Unlock()
	f := frame{"type": "state", "name": publicName(a.providerID), "status": status, "gpu": gpu, "models": a.engineModels(),
		"tariffs": []map[string]any{{"capability": "gpu.chat@v1", "price": cfg.PricePerMOut, "unit": "per_m_out"}},
		"agent":   version, "os": runtime.GOOS + "/" + runtime.GOARCH, "engine": a.engineTag, "pilot": pilot,
		"placements": a.placementCaps()}
	if a.seal != nil {
		f["seal"] = a.seal.announce(a.providerID, a.key)
	}
	if cfg.Wallet != "" {
		f["wallet"] = cfg.Wallet
	}
	if cfg.Site != "" {
		f["site"] = cfg.Site
	}
	if cfg.Region != "" {
		f["region"] = cfg.Region
	}
	if tokSec > 0 {
		f["measuredTokPerSec"] = tokSec
	}
	f["load"] = a.load()
	return f
}

func providerID(key ed25519.PrivateKey) string {
	digest := sha256.Sum256(key.Public().(ed25519.PublicKey))
	return fmt.Sprintf("p%x", digest[:10])
}

func publicName(id string) string {
	return "dynamis-" + strings.TrimPrefix(id, "p")
}

func (a *agent) connectOnce() error {
	ws, err := wsDial(a.cfg.Server)
	if err != nil {
		return err
	}
	defer ws.Close()
	connection, disconnect := context.WithCancel(context.Background())
	defer disconnect()
	raw, err := ws.ReadMessage()
	if err != nil {
		return err
	}
	var ch struct{ Challenge string }
	if json.Unmarshal(raw, &ch) != nil || ch.Challenge == "" {
		return errors.New("no challenge from the server")
	}
	pub := base64.StdEncoding.EncodeToString(a.key.Public().(ed25519.PublicKey))
	sig := ed25519.Sign(a.key, []byte("dynamis-tunnel-v1|"+ch.Challenge+"|"+pub))
	hello, _ := json.Marshal(frame{"publicKey": pub, "signature": base64.StdEncoding.EncodeToString(sig)})
	if err := ws.WriteText(hello); err != nil {
		return err
	}
	raw, err = ws.ReadMessage()
	if err != nil {
		return fmt.Errorf("the server refused the key: %w", err)
	}
	var w struct {
		Type, Provider, Path string
		Pilot                *bool
		AttestNonce          string
	}
	if json.Unmarshal(raw, &w) != nil || w.Type != "welcome" || w.Provider != providerID(a.key) || w.Path != "/p/"+w.Provider+"/" {
		return errors.New("invalid welcome from the server")
	}
	a.mu.Lock()
	a.ws = ws
	a.pilotOff = w.Pilot != nil && !*w.Pilot
	a.mu.Unlock()
	base := strings.Replace(strings.Replace(strings.TrimSuffix(a.cfg.Server, "/v1/tunnel"), "wss://", "https://", 1), "ws://", "http://", 1)
	log.Printf("connected as %s: buyers reach this computer at %s%s", w.Provider, base, w.Path)
	log.Printf("dashboard: %s/", base)
	if nonce, err := base64.StdEncoding.DecodeString(w.AttestNonce); err == nil && len(nonce) > 0 {
		go a.attest(nonce)
	}
	done := make(chan struct{})
	defer close(done)
	go func() {
		t := time.NewTicker(30 * time.Second)
		defer t.Stop()
		for {
			if err := a.send(a.state()); err != nil {
				return
			}
			select {
			case <-done:
				return
			case <-t.C:
			case <-a.stateChanged:
			}
		}
	}()
	for {
		raw, err := ws.ReadMessage()
		if err != nil {
			a.mu.Lock()
			a.ws = nil
			a.mu.Unlock()
			return err
		}
		var m frame
		if json.Unmarshal(raw, &m) != nil {
			continue
		}
		switch m["type"] {
		case "request":
			rid, _ := m["rid"].(string)
			if rid == "" || len(rid) > 64 {
				continue
			}
			a.startRequest(connection, rid, m, ws.WriteText)
		case "place":
			go a.place(connection, raw)
		case "unplace":
			go a.unplace(raw)
		case "revocations":
			go a.onRevocations(raw)
		case "attested":
			a.onAttested(raw)
		case "cancel": // the buyer went away or the server gave up waiting
			rid, _ := m["rid"].(string)
			a.mu.Lock()
			if stop := a.inflight[rid]; stop != nil {
				stop()
			}
			a.mu.Unlock()
		}
	}
}

// Reserve request capacity before starting a goroutine or consulting the engine.
func (a *agent) startRequest(connection context.Context, rid string, m frame, write func([]byte) error) {
	send := func(f frame) error {
		b, _ := json.Marshal(f)
		return write(b)
	}
	a.mu.Lock()
	if a.inflight[rid] != nil {
		a.mu.Unlock()
		return
	}
	if len(a.inflight) >= a.cfg.Concurrent {
		a.mu.Unlock()
		_ = send(frame{"type": "response", "rid": rid, "status": 429, "headers": map[string]string{"retry-after": "2"}})
		return
	}
	ctx, cancel := context.WithTimeout(connection, requestDeadline)
	a.inflight[rid] = cancel
	a.mu.Unlock()
	go func() {
		defer func() {
			cancel()
			a.mu.Lock()
			delete(a.inflight, rid)
			a.mu.Unlock()
		}()
		a.handle(ctx, rid, m, send)
	}()
}

// Paths a buyer may reach. Everything else answers 404: the tunnel opens the model engine and nothing more.
var allowed = map[string]bool{"/v1/models": true, "/v1/chat/completions": true, "/v1/completions": true, "/v1/embeddings": true}

func (a *agent) handle(ctx context.Context, rid string, m frame, send func(frame) error) {
	method, _ := m["method"].(string)
	path, _ := m["path"].(string)
	plain := strings.SplitN(path, "?", 2)[0]
	if plain == "/" || plain == "/.well-known/ai-market.json" {
		a.mu.Lock()
		pilot := !a.pilotOff
		a.mu.Unlock()
		doc, _ := json.Marshal(map[string]any{"name": publicName(a.providerID), "provider": a.providerID, "agent": "dynamis-agent/" + version,
			"endpoints": []string{"/v1/models", "/v1/chat/completions", "/v1/embeddings"}, "models": a.modelsContext(ctx), "pilot": pilot,
			"note": "The provider sees the contents of inference requests."})
		_ = send(frame{"type": "response", "rid": rid, "status": 200, "headers": map[string]string{"content-type": "application/json"}, "body": base64.StdEncoding.EncodeToString(doc)})
		return
	}
	a.mu.Lock()
	closed := a.paused || !a.cfg.Schedule.open(time.Now())
	a.mu.Unlock()
	if closed {
		_ = send(frame{"type": "response", "rid": rid, "status": 503, "headers": map[string]string{"content-type": "application/json", "retry-after": "600"}, "body": base64.StdEncoding.EncodeToString([]byte(`{"error":"paused","detail":"the owner has paused this provider or it is outside its working hours"}`))})
		return
	}
	if plain == "/dynamis/sealed" && method == "POST" && a.seal != nil {
		encoded, _ := m["body"].(string)
		raw, err := base64.StdEncoding.DecodeString(encoded)
		if err != nil || len(raw) > maxBodyBytes*2 {
			_ = send(frame{"type": "response", "rid": rid, "status": 400})
			return
		}
		a.handleSealed(ctx, rid, raw, send)
		return
	}
	if !allowed[plain] || (plain == "/v1/models" && method != "GET") || (plain != "/v1/models" && method != "POST") {
		_ = send(frame{"type": "response", "rid": rid, "status": 404, "headers": map[string]string{"content-type": "application/json"}, "body": base64.StdEncoding.EncodeToString([]byte(`{"error":"not_found"}`))})
		return
	}
	encoded, _ := m["body"].(string)
	if len(encoded) > base64.StdEncoding.EncodedLen(maxBodyBytes) {
		_ = send(frame{"type": "response", "rid": rid, "status": 413})
		return
	}
	body, err := base64.StdEncoding.DecodeString(encoded)
	if err != nil || len(body) > maxBodyBytes {
		_ = send(frame{"type": "response", "rid": rid, "status": 400})
		return
	}
	if method == "POST" {
		checked, reason := a.checkBodyContext(ctx, plain, body)
		if reason != "" {
			msg, _ := json.Marshal(map[string]string{"error": "refused", "detail": reason})
			_ = send(frame{"type": "response", "rid": rid, "status": 400, "headers": map[string]string{"content-type": "application/json"}, "body": base64.StdEncoding.EncodeToString(msg)})
			return
		}
		body = a.toEngine(checked)
	}
	if method == "POST" && a.wouldLoadContext(ctx, body) {
		_ = send(frame{"type": "response", "rid": rid, "status": 503, "headers": map[string]string{"content-type": "application/json", "retry-after": "60"}, "body": base64.StdEncoding.EncodeToString([]byte(`{"error":"model_not_loaded","detail":"this provider serves only the models its owner has loaded; this one is not loaded now"}`))})
		return
	}
	var mreq struct{ Model string }
	_ = json.Unmarshal(body, &mreq)
	expect := 0.5
	if method == "POST" {
		expect = a.estimate(mreq.Model, body)
	}
	if ok, freeIn := a.admit(rid, mreq.Model, expect); !ok {
		busy, _ := json.Marshal(map[string]any{"error": "busy", "freeInSec": freeIn, "load": a.load(),
			"detail": "every slot this request may use is taken; retry after freeInSec"})
		_ = send(frame{"type": "response", "rid": rid, "status": 429, "headers": map[string]string{"content-type": "application/json", "retry-after": fmt.Sprint(int(freeIn))}, "body": base64.StdEncoding.EncodeToString(busy)})
		return
	}
	a.sendLoad()
	defer func() {
		a.release(rid)
		a.sendLoad()
	}()
	req, err := http.NewRequestWithContext(ctx, method, a.engine+plain, bytes.NewReader(body))
	if err != nil {
		_ = send(frame{"type": "error", "rid": rid, "error": "invalid engine URL"})
		return
	}
	req.Header.Set("Content-Type", "application/json")
	start := time.Now()
	resp, err := httpc.Do(req)
	if err != nil {
		_ = send(frame{"type": "error", "rid": rid, "error": "the local engine did not answer"})
		return
	}
	defer resp.Body.Close()
	headers := map[string]string{"content-type": resp.Header.Get("Content-Type"), "x-dynamis-provider": a.providerID}
	_ = send(frame{"type": "head", "rid": rid, "status": resp.StatusCode, "headers": headers})
	buf := make([]byte, 16*1024)
	var all []byte
	relayed := 0
	for {
		n, err := resp.Body.Read(buf)
		if relayed += n; relayed > maxAnswerBytes {
			_ = send(frame{"type": "error", "rid": rid, "error": "engine response too large"})
			return
		}
		if n > 0 {
			if len(all) < 1<<20 {
				all = append(all, buf[:n]...)
			}
			_ = send(frame{"type": "chunk", "rid": rid, "data": base64.StdEncoding.EncodeToString(buf[:n])})
		}
		if err != nil {
			if err != io.EOF {
				_ = send(frame{"type": "error", "rid": rid, "error": "engine response interrupted"})
				return
			}
			break
		}
	}
	_ = send(frame{"type": "end", "rid": rid})
	if resp.StatusCode >= 500 {
		a.crashed(mreq.Model, all)
	}
	tokens := a.account(all, time.Since(start))
	if resp.StatusCode == 200 {
		var u struct {
			Usage struct {
				PromptTokens     int `json:"prompt_tokens"`
				CompletionTokens int `json:"completion_tokens"`
			} `json:"usage"`
		}
		if json.Unmarshal(all, &u) == nil {
			a.learn(mreq.Model, u.Usage.PromptTokens, u.Usage.CompletionTokens, time.Since(start))
		}
	}
	if method == "POST" {
		var mb struct{ Model string }
		_ = json.Unmarshal(body, &mb)
		if plain == "/v1/chat/completions" && sawReasoning(all) {
			a.mu.Lock()
			a.reasoning[mb.Model] = true
			a.mu.Unlock()
		}
		a.record(Job{At: time.Now(), Model: mb.Model, Path: plain, Tokens: tokens, Seconds: time.Since(start).Seconds(), USD: 0, Status: resp.StatusCode})
	}
}

// checkBody applies guardRequest with the models the engine offers right now.
func (a *agent) checkBodyContext(ctx context.Context, path string, body []byte) ([]byte, string) {
	// A chat path takes chat models only and embeddings take embedding models only: some engines (LM Studio) answer
	// a request for an unsuitable model with whatever model is loaded.
	wantEmbed := path == "/v1/embeddings"
	models := map[string]bool{}
	for _, m := range a.modelsContext(ctx) {
		if (m["kind"] == "embed") == wantEmbed {
			models[m["id"].(string)] = true
		}
	}
	out, why := guardRequest(path, body, models, a.cfg.MaxTokens)
	if why != "" {
		return out, why
	}
	return a.thinkOffFor(path, out)
}

// thinkOffFor: a placed model whose family turns reasoning off gets reasoning_effort "none" on every chat request,
// whatever the buyer sent. Its engine parser would otherwise file the whole answer under reasoning and return empty
// content. A plain completion cannot turn reasoning off in Ollama, so such a model answers on the chat path only.
func (a *agent) thinkOffFor(path string, body []byte) ([]byte, string) {
	var req map[string]any
	if json.Unmarshal(body, &req) != nil {
		return body, ""
	}
	model, _ := req["model"].(string)
	a.mu.Lock()
	p, ok := a.placed[model]
	a.mu.Unlock()
	if !ok || !chatTemplates[p.ChatTemplate].thinkOff {
		return body, ""
	}
	switch path {
	case "/v1/completions":
		return nil, "model " + fmt.Sprintf("%q", model) + " answers on /v1/chat/completions only"
	case "/v1/chat/completions":
		req["reasoning_effort"] = "none"
		b, _ := json.Marshal(req)
		return b, ""
	}
	return body, ""
}

// Count output tokens from the engine's own usage report (whole answers) to show a measured speed.
func (a *agent) account(body []byte, d time.Duration) int {
	var u struct {
		Usage struct {
			CompletionTokens int `json:"completion_tokens"`
			PromptTokens     int `json:"prompt_tokens"`
		} `json:"usage"`
	}
	a.mu.Lock()
	defer a.mu.Unlock()
	a.served++
	if json.Unmarshal(body, &u) != nil {
		return 0
	}
	if u.Usage.CompletionTokens > 0 && d > 0 {
		a.tokens += u.Usage.CompletionTokens
		a.tokSec = float64(u.Usage.CompletionTokens) / d.Seconds()
	}
	return u.Usage.CompletionTokens + u.Usage.PromptTokens
}

// wouldLoad says whether serving this body would make LM Studio load a model just in time. A buyer must not decide
// what occupies the owner's memory: on the pilot Mac a request for a 27B model next to a loaded 7B ran 24 GB out and
// froze the computer, and with auto-evict a load also kills the request running on the evicted model. So on LM Studio
// only models the owner loaded are served. Ollama schedules loads against free memory itself and is not asked.
func (a *agent) wouldLoadContext(ctx context.Context, body []byte) bool {
	if a.engineTag != "lmstudio" {
		return false
	}
	var b struct {
		Model string `json:"model"`
	}
	if json.Unmarshal(body, &b) != nil || b.Model == "" {
		return false
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, a.engine+"/api/v0/models", nil)
	if err != nil {
		return true
	}
	r, err := engineClient(2 * time.Second).Do(req)
	if err != nil {
		return true // cannot tell: do not risk a load
	}
	defer r.Body.Close()
	var list struct {
		Data []struct{ ID, State string } `json:"data"`
	}
	if r.StatusCode != http.StatusOK || json.NewDecoder(io.LimitReader(r.Body, maxBodyBytes)).Decode(&list) != nil {
		return true
	}
	for _, m := range list.Data {
		if m.ID == b.Model {
			return m.State != "loaded"
		}
	}
	return true
}

func contains(list []string, want string) bool {
	for _, v := range list {
		if v == want {
			return true
		}
	}
	return false
}

// sawReasoning says whether a chat answer carried hidden thinking (reasoning_content), whole or streamed.
func sawReasoning(answer []byte) bool {
	var whole struct {
		Choices []struct {
			Message struct {
				Reasoning string `json:"reasoning_content"`
			} `json:"message"`
		} `json:"choices"`
	}
	if json.Unmarshal(answer, &whole) == nil && len(whole.Choices) > 0 {
		return whole.Choices[0].Message.Reasoning != ""
	}
	return bytes.Contains(answer, []byte(`"reasoning_content":"`)) && !bytes.Contains(answer, []byte(`"reasoning_content":""`))
}

// ollamaShow reads a model's capabilities and context length from Ollama once and keeps them.
func (a *agent) ollamaShow(c *http.Client, id string) map[string]any {
	a.mu.Lock()
	if f, ok := a.showCache[id]; ok {
		a.mu.Unlock()
		return f
	}
	a.mu.Unlock()
	body, _ := json.Marshal(map[string]string{"model": id})
	r, err := c.Post(a.engine+"/api/show", "application/json", bytes.NewReader(body))
	if err != nil {
		return nil
	}
	defer r.Body.Close()
	var s struct {
		Capabilities []string       `json:"capabilities"`
		ModelInfo    map[string]any `json:"model_info"`
		Details      struct {
			QuantizationLevel string `json:"quantization_level"`
		} `json:"details"`
	}
	if r.StatusCode != 200 || json.NewDecoder(io.LimitReader(r.Body, maxBodyBytes)).Decode(&s) != nil {
		return nil
	}
	f := map[string]any{"tools": contains(s.Capabilities, "tools"), "quant": s.Details.QuantizationLevel}
	if contains(s.Capabilities, "thinking") {
		f["reasoning"] = true
	}
	for k, v := range s.ModelInfo {
		if strings.HasSuffix(k, ".context_length") {
			if n, ok := v.(float64); ok {
				f["contextLength"] = int(n)
			}
		}
	}
	a.mu.Lock()
	if a.showCache == nil {
		a.showCache = map[string]map[string]any{}
	}
	a.showCache[id] = f
	a.mu.Unlock()
	return f
}

// engineModels describes the engine's models for the app: loaded or not, architecture and quant when the engine
// says (LM Studio's /api/v0/models, Ollama's /api/ps); the plain list otherwise.
func (a *agent) engineModels() []map[string]any {
	base := a.models()
	c := engineClient(4 * time.Second)
	loaded := map[string]bool{}
	activeContext := map[string]int{}
	extra := map[string]map[string]any{}
	switch a.engineTag {
	case "lmstudio":
		if r, err := c.Get(a.engine + "/api/v0/models"); err == nil {
			var b struct {
				Data []struct {
					ID, State, Arch, Quantization string
					MaxContextLength              int      `json:"max_context_length"`
					LoadedContextLength           int      `json:"loaded_context_length"`
					Capabilities                  []string `json:"capabilities"`
				} `json:"data"`
			}
			if json.NewDecoder(io.LimitReader(r.Body, maxBodyBytes)).Decode(&b) == nil {
				for _, m := range b.Data {
					m.ID = a.storeID(m.ID)
					loaded[m.ID] = m.State == "loaded"
					ctx := m.MaxContextLength
					if m.LoadedContextLength > 0 {
						ctx = m.LoadedContextLength // what a request can use right now
						if loaded[m.ID] {
							activeContext[m.ID] = m.LoadedContextLength
						}
					}
					extra[m.ID] = map[string]any{"arch": m.Arch, "quant": m.Quantization, "maxContext": m.MaxContextLength,
						"contextLength": ctx, "tools": contains(m.Capabilities, "tool_use")}
				}
			}
			r.Body.Close()
		}
	case "ollama":
		if running, err := a.ollamaRunning(context.Background(), c); err == nil {
			for _, m := range running {
				m.Name, m.Model = a.storeID(m.Name), a.storeID(m.Model)
				loaded[m.Name], loaded[m.Model] = true, true
				activeContext[m.Name], activeContext[m.Model] = m.ContextLength, m.ContextLength
			}
		}
	}
	if a.engineTag == "ollama" {
		for _, m := range base {
			id := m["id"].(string)
			if f := a.ollamaShow(c, id); f != nil {
				extra[id] = f
			}
		}
	}
	a.mu.Lock()
	thinks := map[string]bool{}
	for k, v := range a.reasoning {
		thinks[k] = v
	}
	a.mu.Unlock()
	out := []map[string]any{}
	for _, m := range base {
		id := m["id"].(string)
		row := map[string]any{"id": id, "name": id, "installed": true, "loaded": loaded[id], "engine": a.engineTag, "kind": m["kind"], "license": "", "source": a.engineTag}
		a.mu.Lock()
		if p, ok := a.placed[id]; ok {
			row["source"], row["storeModel"], row["contentDigest"] = "store", p.Model, p.ContentDigest
		}
		a.mu.Unlock()
		for k, v := range extra[id] {
			row[k] = v
		}
		if ctx := activeContext[id]; ctx > 0 {
			if a.engineTag == "ollama" {
				if limit, ok := row["contextLength"]; ok {
					row["maxContext"] = limit
				}
			}
			row["activeContextLength"] = ctx
			row["contextLength"] = ctx
		}
		if thinks[id] {
			row["reasoning"] = true // seen answering with hidden thinking: short answers may come back empty
		}
		a.mu.Lock()
		if p, ok := a.placed[id]; ok && chatTemplates[p.ChatTemplate].thinkOff {
			// The engine reports "thinking" because of the family's parser, but the agent turns reasoning off on
			// every request to this model, so buyers get plain answers.
			row["reasoning"] = false
		}
		n := len(a.samples[id])
		prefill, gen := speeds(a.samples[id])
		a.mu.Unlock()
		if n > 0 {
			row["prefillTokPerSec"], row["genTokPerSec"] = math.Round(prefill), math.Round(gen*10)/10
		}
		out = append(out, row)
	}
	return out
}

func main() {
	wallet := flag.String("wallet", "", "payout wallet address (Base, USDC); only the address is stored")
	server := flag.String("server", "", "DYNAMIS tunnel URL")
	engine := flag.String("engine", "", "OpenAI-compatible engine URL (default: find Ollama or LM Studio)")
	warmModel := flag.String("warm-model", "", "installed local Ollama model to preload when idle; off disables it")
	site := flag.String("site", "", "site label: providers with the same label are one LAN (for splitting a model)")
	showID := flag.Bool("id", false, "print this provider’s public ID without starting the agent")
	idFile := flag.String("id-file", "", "write the public provider ID to this file without starting the agent")
	showVersion := flag.Bool("version", false, "print the version")
	cliStatus := flag.Bool("status", false, "show the running agent's status")
	cliPause := flag.Bool("pause", false, "pause: turn buyers away until -resume")
	cliResume := flag.Bool("resume", false, "serve buyers again")
	cliPanel := flag.Bool("panel", false, "open the web panel (or print how to reach it over SSH)")
	setOnly := flag.Bool("set", false, "save the given settings (-wallet, -site, ...) and exit; -wallet clear removes the address")
	acceptPlacements := flag.String("accept-placements", "", "on: let the DYNAMIS operator place store models on this GPU (within the disk you gave); off: refuse")
	placedOnly := flag.String("placed-only", "", "on: serve only models placed from the DYNAMIS store, never this computer's own models")
	serviceName := flag.String("service", "", "run as the Windows service of this name (the Windows isolated install)")
	engineExe := flag.String("engine-exe", "", "with -service: start this engine (ollama.exe serve) as the service's child and keep it running")
	isolation := flag.String("isolation", "", "how this agent and its engine are kept from your own files: machine (a computer of their own), vm (a VM without shared folders), user (a separate OS account running both) or sandbox (the engine under an OS sandbox in your account); off clears it. Placements need one")
	enclave := flag.Bool("enclave", false, "run as the agent inside an AMD SEV-SNP confidential VM (keeps the seal key in memory, attests)")
	flag.Parse()
	if *cliStatus || *cliPause || *cliResume || *cliPanel || *setOnly || *showID || *showVersion {
		attachConsole()
	}
	if cli(*cliStatus, *cliPause, *cliResume, *cliPanel) {
		return
	}
	if *showVersion {
		fmt.Println("dynamis-agent", version)
		return
	}
	dir := homeDir()
	if err := os.MkdirAll(dir, 0o700); err != nil {
		log.Fatal(err)
	}
	if *showID || *idFile != "" {
		key, err := loadKey(dir)
		if err != nil {
			log.Fatal(err)
		}
		id := providerID(key)
		if *idFile != "" {
			if err := os.WriteFile(*idFile, []byte(id+"\n"), 0o600); err != nil {
				log.Fatal(err)
			}
		}
		if *showID {
			fmt.Println(id)
		}
		return
	}
	// The agent keeps its own log (installers and the app read it); the file comes first so a missing console on
	// Windows (built without one) does not stop the file from being written. Rotated at 5 MB.
	logPath := filepath.Join(dir, "agent.log")
	if st, err := os.Stat(logPath); err == nil && st.Size() > 5<<20 {
		_ = os.Rename(logPath, logPath+".1")
	}
	if f, err := os.OpenFile(logPath, os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o600); err == nil {
		log.SetOutput(io.MultiWriter(f, os.Stderr))
	}
	cfg := loadConfig(dir)
	for _, kv := range []struct {
		v *string
		f *string
	}{{wallet, &cfg.Wallet}, {server, &cfg.Server}, {engine, &cfg.Engine}, {site, &cfg.Site}} {
		if *kv.v != "" {
			*kv.f = *kv.v
		}
	}
	if *wallet == "clear" {
		cfg.Wallet = ""
	} else if cfg.Wallet != "" && !walletRe.MatchString(cfg.Wallet) {
		log.Fatalf("the payout address %q is not an address on Base: 0x followed by 40 hexadecimal characters", cfg.Wallet)
	}
	if !validateEngine(cfg.Engine) {
		log.Fatal("engine URL must be an HTTP(S) loopback origin")
	}
	if *warmModel != "" {
		cfg.OllamaWarmModel = *warmModel
		if *warmModel == "off" {
			cfg.OllamaWarmModel = ""
		} else if !validWarmModel(*warmModel) {
			log.Fatal("-warm-model must be an installed local Ollama model name or off")
		}
	}
	switch *acceptPlacements {
	case "on":
		cfg.AcceptPlacements = true
	case "off":
		cfg.AcceptPlacements = false
	case "":
	default:
		log.Fatal("-accept-placements takes on or off")
	}
	if *enclave {
		cfg.Enclave = true
	}
	if *placedOnly != "" {
		cfg.PlacedOnly = *placedOnly == "on"
	}
	switch *isolation {
	case "":
	case "off":
		cfg.Isolation = ""
	case "machine", "vm", "user", "sandbox":
		cfg.Isolation = *isolation
	default:
		log.Fatal("-isolation takes machine, vm, user, sandbox or off")
	}
	if cfg.AcceptPlacements {
		if err := isolationProblem(cfg.Isolation, cfg.Engine); err != nil {
			if *acceptPlacements == "on" || *isolation != "" {
				log.Fatalf("placements stay off: %v", err)
			}
			log.Printf("placements stay off: %v", err)
		}
	}
	if *setOnly {
		if err := saveConfig(dir, cfg); err != nil {
			log.Fatal(err)
		}
		if cfg.Wallet != "" {
			fmt.Printf("Saved provider settings (payout address: %s).\n", cfg.Wallet)
		} else {
			fmt.Println("Saved provider settings.")
		}
		return
	}
	if *serviceName != "" {
		// The Windows isolated install: the service control manager runs the agent, and the agent runs the engine.
		err := runService(*serviceName, func() {
			if *engineExe != "" {
				go superviseEngine(*engineExe)
			}
			runAgent(dir, cfg)
		}, stopEngine)
		if err != nil {
			log.Fatalf("-service: %v (start it with sc.exe or Start-Service, not from a console)", err)
		}
		return
	}
	runAgent(dir, cfg)
}

// runAgent is the agent's life after its settings are read: identity, engine, then the tunnel, forever.
func runAgent(dir string, cfg Config) {
	key, err := loadKey(dir)
	if err != nil {
		log.Fatal(err)
	}
	_ = saveConfig(dir, cfg)
	if cfg.Concurrent < 1 {
		cfg.Concurrent = 1
	}
	cfg.Concurrent = min(cfg.Concurrent, maxConcurrent)
	if cfg.MaxTokens < 16 {
		cfg.MaxTokens = 4096
	}
	if cfg.Schedule.Days == nil {
		cfg.Schedule = defaultSchedule()
	}
	if cfg.ElectricityPerKwh <= 0 {
		cfg.ElectricityPerKwh = 0.30
	}
	a := &agent{cfg: cfg, key: key, providerID: providerID(key), inflight: map[string]context.CancelFunc{}, reasoning: map[string]bool{}, paused: cfg.Paused, stateChanged: make(chan struct{}, 1)}
	if a.seal, err = loadSealKey(dir, cfg.Enclave); err != nil {
		log.Fatal(err)
	}
	a.loadJobs()
	a.loadPlacements()
	go a.serveLocal()
	gpu := detectGpu()
	log.Printf("dynamis-agent %s · %s · %.1f GB for models · provider %s", version, gpu.Name, gpu.VramFreeGb, providerID(key))
	for {
		engine, tag := findEngine(cfg)
		if engine != "" {
			a.mu.Lock()
			a.engine, a.engineTag = engine, tag
			a.engineVersion = engineVersionOf(engine, tag)
			a.mu.Unlock()
			break
		}
		if cfg.Engine != "" {
			log.Printf("the engine set with -engine (%s) does not answer; other engines on this computer are not tried. Checking again in 20 s", cfg.Engine)
		} else {
			log.Printf("no model engine found. Install Ollama (https://ollama.com/download) and run: ollama pull llama3.1:8b. Checking again in 20 s")
		}
		time.Sleep(20 * time.Second)
	}
	log.Printf("engine: %s at %s, %d models", a.engineTag, a.engine, len(a.models()))
	// An engine reachable from the network would bypass every check: refuse to serve until it listens on 127.0.0.1.
	for {
		exposed := engineExposed(a.engine)
		if exposed == "" {
			break
		}
		log.Printf("the engine also answers at %s, so others on the network can use it without the agent. Set it to listen on 127.0.0.1 only (LM Studio: Developer > Server settings > uncheck 'Serve on Local Network'; Ollama: unset OLLAMA_HOST). Checking again in 30 s", exposed)
		time.Sleep(30 * time.Second)
	}
	sig := make(chan os.Signal, 1)
	signal.Notify(sig, os.Interrupt)
	go func() { <-sig; log.Print("stopped"); os.Exit(0) }()
	if a.engineTag == "ollama" {
		a.upgradePlacedTemplates(context.Background()) // before the first offer goes out (0.2.14: Qwen3.5 gains tools)
		go a.keepOllamaWarm(context.Background())      // the owner's -warm-model, else the newest placed chat model
	}
	backoff := 2 * time.Second
	for {
		start := time.Now()
		err := a.connectOnce()
		if time.Since(start) > time.Minute {
			backoff = 2 * time.Second
		}
		log.Printf("disconnected (%v), reconnecting in %s", err, backoff)
		time.Sleep(backoff)
		if backoff < time.Minute {
			backoff *= 2
		}
	}
}

// handleSealed serves one sealed request: open it with this agent's seal key, apply the same guard as a clear request,
// run it whole (no streaming) and seal the answer to the key only the sender holds.
func (a *agent) handleSealed(ctx context.Context, rid string, raw []byte, send func(frame) error) {
	clear := func(status int, msg string) {
		b, _ := json.Marshal(map[string]string{"error": "sealed_refused", "detail": msg})
		_ = send(frame{"type": "response", "rid": rid, "status": status, "headers": map[string]string{"content-type": "application/json"}, "body": base64.StdEncoding.EncodeToString(b)})
	}
	aad, body, rkey, err := a.seal.open(raw, a.providerID, time.Now())
	if err != nil {
		clear(400, err.Error())
		return
	}
	answer := func(status int, b []byte) {
		env, err := sealAnswer(rkey, aad, status, b)
		if err != nil {
			_ = send(frame{"type": "error", "rid": rid, "error": "could not seal the answer"})
			return
		}
		_ = send(frame{"type": "response", "rid": rid, "status": 200, "headers": map[string]string{"content-type": "application/json"}, "body": base64.StdEncoding.EncodeToString(env)})
	}
	path, _ := aad["path"].(string)
	if path != "/v1/chat/completions" && path != "/v1/embeddings" {
		clear(404, "sealed requests are for chat or embeddings")
		return
	}
	var req map[string]any
	if json.Unmarshal(body, &req) != nil {
		clear(400, "the sealed body is not JSON")
		return
	}
	req["stream"] = false
	body, _ = json.Marshal(req)
	checked, reason := a.checkBodyContext(ctx, path, body)
	if reason != "" {
		msg, _ := json.Marshal(map[string]string{"error": "refused", "detail": reason})
		answer(400, msg)
		return
	}
	model, _ := req["model"].(string)
	body = a.toEngine(checked)
	if a.wouldLoadContext(ctx, body) {
		answer(503, []byte(`{"error":"model_not_loaded","detail":"this provider serves only the models its owner has loaded"}`))
		return
	}
	if ok, freeIn := a.admit(rid, model, a.estimate(model, body)); !ok {
		busy, _ := json.Marshal(map[string]any{"error": "busy", "freeInSec": freeIn})
		_ = send(frame{"type": "response", "rid": rid, "status": 429, "headers": map[string]string{"content-type": "application/json", "retry-after": fmt.Sprint(int(freeIn))}, "body": base64.StdEncoding.EncodeToString(busy)})
		return
	}
	a.sendLoad()
	defer func() {
		a.release(rid)
		a.sendLoad()
	}()
	er, err := http.NewRequestWithContext(ctx, http.MethodPost, a.engine+path, bytes.NewReader(body))
	if err != nil {
		_ = send(frame{"type": "error", "rid": rid, "error": "invalid engine URL"})
		return
	}
	er.Header.Set("Content-Type", "application/json")
	start := time.Now()
	resp, err := httpc.Do(er)
	if err != nil {
		_ = send(frame{"type": "error", "rid": rid, "error": "the local engine did not answer"})
		return
	}
	defer resp.Body.Close()
	all, err := io.ReadAll(io.LimitReader(resp.Body, maxAnswerBytes+1))
	if err != nil || len(all) > maxAnswerBytes {
		_ = send(frame{"type": "error", "rid": rid, "error": "engine response too large or interrupted"})
		return
	}
	answer(resp.StatusCode, all)
	tokens := a.account(all, time.Since(start))
	a.record(Job{At: time.Now(), Model: model, Path: path + " (sealed)", Tokens: tokens, Seconds: time.Since(start).Seconds(), Status: resp.StatusCode})
}
