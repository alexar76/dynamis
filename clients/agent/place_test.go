package main

import (
	"bytes"
	"context"
	"crypto/ecdh"
	"crypto/ed25519"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"testing"
	"time"
)

type fakeOllama struct {
	mu      sync.Mutex
	blobs   map[string][]byte
	created map[string]any
	crash   bool
	deleted []string
	// templateSource is what /api/show reports; "" means go_template (the engine runs with OLLAMA_GO_TEMPLATE=1).
	templateSource string
	embedCalls     int
	showCalls      int
	// ignoreParser: an Ollama without the named built-in parser keeps the model on its Go template.
	ignoreParser bool
	// noToolCall: the model answers in prose when offered a tool.
	noToolCall bool
	creates    []map[string]any
	chats      []map[string]any
	// modelInfo is what /api/show reports as model_info (the GGUF's architecture fields).
	modelInfo map[string]any
}

func (f *fakeOllama) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	f.mu.Lock()
	defer f.mu.Unlock()
	switch {
	case strings.HasPrefix(r.URL.Path, "/api/blobs/sha256:"):
		b, _ := io.ReadAll(r.Body)
		sum := sha256.Sum256(b)
		if "sha256:"+hex.EncodeToString(sum[:]) != strings.TrimPrefix(r.URL.Path, "/api/blobs/") {
			w.WriteHeader(400) // Ollama checks the digest of what it receives
			return
		}
		f.blobs[strings.TrimPrefix(r.URL.Path, "/api/blobs/")] = b
		w.WriteHeader(201)
	case r.URL.Path == "/api/show":
		f.showCalls++
		src := f.templateSource
		if src == "" {
			src = "go_template"
		}
		parser, _ := f.created["parser"].(string)
		if parser != "" && !f.ignoreParser && f.templateSource == "" {
			src = "parser"
		}
		if f.ignoreParser {
			parser = ""
		}
		// As large as a real answer: Ollama sends the licence, template and modelfile too (Qwen's licence alone ~11 KB).
		// parameters as Ollama prints them: one "name value" line each.
		params := []string{}
		if ps, ok := f.created["parameters"].(map[string]any); ok {
			if stops, ok := ps["stop"].([]any); ok {
				for _, s := range stops {
					params = append(params, fmt.Sprintf("stop %q", s))
				}
			}
			if n, ok := ps["num_ctx"].(float64); ok {
				params = append(params, fmt.Sprintf("num_ctx %d", int(n)))
			}
		}
		json.NewEncoder(w).Encode(map[string]any{"license": strings.Repeat("Apache License 2.0. ", 1000),
			"template_source": src, "template": f.created["template"], "parser": parser,
			"parameters": strings.Join(params, "\n"), "model_info": f.modelInfo})
	case r.URL.Path == "/api/create":
		var c map[string]any
		_ = json.NewDecoder(r.Body).Decode(&c)
		f.creates = append(f.creates, c)
		if _, from := c["from"]; from && f.created != nil {
			// Created from itself: what the request leaves out stays as it was.
			for k, v := range c {
				f.created[k] = v
			}
			if _, has := c["parser"]; !has {
				delete(f.created, "parser")
			}
		} else {
			f.created = c
		}
		w.Write([]byte(`{"status":"success"}`))
	case r.URL.Path == "/v1/chat/completions":
		var c map[string]any
		_ = json.NewDecoder(r.Body).Decode(&c)
		f.chats = append(f.chats, c)
		if c["tools"] != nil && !f.noToolCall {
			w.Write([]byte(`{"choices":[{"message":{"role":"assistant","content":"","tool_calls":[{"id":"call_1","type":"function","function":{"name":"get_weather","arguments":"{\"city\":\"Lisbon\"}"}}]}}]}`))
			return
		}
		w.Write([]byte(`{"choices":[{"message":{"role":"assistant","content":"It is sunny."}}]}`))
	case r.URL.Path == "/api/generate":
		if f.crash {
			w.WriteHeader(500)
			w.Write([]byte(`{"error":"llama runner process has terminated: exit status 2"}`))
			return
		}
		w.Write([]byte(`{"response":"Hi","done":true}`))
	case r.URL.Path == "/api/embed":
		f.embedCalls++
		if f.crash {
			w.WriteHeader(500)
			w.Write([]byte(`{"error":"llama runner process has terminated: exit status 2"}`))
			return
		}
		// As nomic-embed-text-v1.5 answers: 768 numbers, about 15 KB.
		vec := make([]string, 768)
		for i := range vec {
			vec[i] = "-0.012345678901234567"
		}
		w.Write([]byte(`{"model":"x","embeddings":[[` + strings.Join(vec, ",") + `]]}`))
	case r.URL.Path == "/api/delete":
		f.deleted = append(f.deleted, "x")
		w.Write([]byte(`{}`))
	case r.URL.Path == "/v1/models":
		w.Write([]byte(`{"data":[{"id":"tiny-q4:latest"},{"id":"qwen2.5:7b"}]}`))
	default:
		w.WriteHeader(404)
	}
}

// testOwner stands in for the owner's offline model-signing key; signedManifest signs with it as the owner would.
var testOwnerPub, testOwner, _ = ed25519.GenerateKey(rand.Reader)

func ownerSign(doc map[string]any, key ed25519.PrivateKey) map[string]any {
	signed, _ := base64.StdEncoding.DecodeString(doc["signed"].(string))
	doc["owner"] = map[string]any{"keyId": "owner-test",
		"signature": base64.StdEncoding.EncodeToString(ed25519.Sign(key, append([]byte(ownerModelPrefix), signed...)))}
	return doc
}

func signedManifest(t *testing.T, key ed25519.PrivateKey, weights []byte, mutate func(map[string]any)) map[string]any {
	return ownerSign(storeSigned(t, key, weights, mutate), testOwner)
}

func storeSigned(t *testing.T, key ed25519.PrivateKey, weights []byte, mutate func(map[string]any)) map[string]any {
	sum := sha256.Sum256(weights)
	files := []map[string]any{{"path": "tiny-q4.gguf", "sha256": hex.EncodeToString(sum[:]), "size": len(weights)}}
	canon, _ := canonicalJSON(map[string]any{"files": files})
	digest := sha256.Sum256(canon)
	m := map[string]any{"schema": "dynamis-model/1", "id": "tiny-q4", "kind": "chat", "format": "gguf", "size": len(weights),
		"files": files, "contentDigest": "sha256:" + hex.EncodeToString(digest[:]), "encrypted": nil,
		"license": map[string]string{"id": "apache-2.0"}, "chatTemplate": "chatml"}
	if mutate != nil {
		mutate(m)
	}
	signed, _ := canonicalJSON(m)
	return map[string]any{"manifest": m, "signed": base64.StdEncoding.EncodeToString(signed),
		"signature": base64.StdEncoding.EncodeToString(ed25519.Sign(key, signed))}
}

func placementAgent(t *testing.T, store, engine string, pub ed25519.PublicKey, accept bool) *agent {
	t.Setenv("DYNAMIS_HOME", t.TempDir())
	// The test store's key stands in for the pinned one, and its local URL for the relay's host.
	keys, owners, check := builtinStoreKeys, builtinOwnerModelKeys, storeBaseCheck
	builtinStoreKeys = []string{base64.StdEncoding.EncodeToString(pub)}
	builtinOwnerModelKeys = []string{base64.StdEncoding.EncodeToString(testOwnerPub)}
	storeBaseCheck = func(_ *agent, base string) bool { return strings.TrimRight(base, "/") == strings.TrimRight(store, "/") }
	t.Cleanup(func() { builtinStoreKeys, builtinOwnerModelKeys, storeBaseCheck = keys, owners, check })
	cfg := Config{Server: "wss://dynamis.example/v1/tunnel", AcceptPlacements: accept, Schedule: defaultSchedule(),
		Isolation: "vm"}
	a := &agent{cfg: cfg, engine: engine, engineTag: "ollama", engineVersion: "0.40.21", stateChanged: make(chan struct{}, 1),
		placed: map[string]placed{}}
	return a
}

func TestPlacementChecksSignatureAndEveryHashBeforeTheEngineSeesTheModel(t *testing.T) {
	pub, priv, _ := ed25519.GenerateKey(rand.Reader)
	weights := bytes.Repeat([]byte("GGUF-weights-"), 50000)
	served := weights
	var auth string
	store := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		auth = r.Header.Get("Authorization")
		if r.URL.Path != "/store/v1/models/tiny-q4/files/tiny-q4.gguf" {
			w.WriteHeader(404)
			return
		}
		http.ServeContent(w, r, "x", time.Time{}, bytes.NewReader(served))
	}))
	defer store.Close()
	ollama := &fakeOllama{blobs: map[string][]byte{}}
	engine := httptest.NewServer(ollama)
	defer engine.Close()
	base := store.URL + "/store"
	run := func(a *agent, doc map[string]any, storeBase string) {
		raw, _ := json.Marshal(placeFrame{Placement: "pl-1", Document: doc, Token: "dst1.t.k", StoreBase: storeBase})
		a.place(context.Background(), raw)
	}

	a := placementAgent(t, base, engine.URL, pub, false)
	run(a, signedManifest(t, priv, weights, nil), base)
	if len(a.placed) != 0 {
		t.Fatal("placed although the owner did not allow placements")
	}

	a = placementAgent(t, base, engine.URL, pub, true)
	_, other, _ := ed25519.GenerateKey(rand.Reader)
	run(a, signedManifest(t, other, weights, nil), base)
	run(a, signedManifest(t, priv, weights, func(m map[string]any) { m["contentDigest"] = "sha256:" + strings.Repeat("0", 64) }), base)
	run(a, signedManifest(t, priv, weights, nil), "https://elsewhere.example/store")
	served = append(append([]byte{}, weights[:len(weights)-1]...), 'X')
	run(a, signedManifest(t, priv, weights, nil), base)
	if len(a.placed) != 0 || len(ollama.blobs) != 0 {
		t.Fatal("a model with a wrong signature, digest, store or hash reached the engine")
	}
	if _, err := os.Stat(filepath.Join(homeDir(), "models", "tiny-q4", "tiny-q4.gguf.part")); err == nil {
		t.Fatal("a file that failed its hash check was kept")
	}

	served = weights
	run(a, signedManifest(t, priv, weights, nil), base)
	p, ok := a.placed["tiny-q4"]
	if !ok || p.EngineModel != "tiny-q4:latest" || auth != "Bearer dst1.t.k" {
		t.Fatalf("placement did not complete: %+v auth=%q", a.placed, auth)
	}
	sum := sha256.Sum256(weights)
	if !bytes.Equal(ollama.blobs["sha256:"+hex.EncodeToString(sum[:])], weights) {
		t.Fatal("ollama did not receive the verified blob")
	}
	if files := ollama.created["files"].(map[string]any); files["tiny-q4.gguf"] != "sha256:"+hex.EncodeToString(sum[:]) {
		t.Fatalf("ollama create got %v", ollama.created)
	}
	// Buyers name the store id; the engine gets its own name; the catalogue shows the store id with its digest.
	if got := string(a.toEngine([]byte(`{"model":"tiny-q4","messages":[]}`))); !strings.Contains(got, `"tiny-q4:latest"`) {
		t.Fatalf("toEngine: %s", got)
	}
	ids := map[string]bool{}
	for _, m := range a.models() {
		ids[m["id"].(string)] = true
	}
	if !ids["tiny-q4"] || !ids["qwen2.5:7b"] || ids["tiny-q4:latest"] {
		t.Fatalf("models: %v", ids)
	}
	a.cfg.PlacedOnly = true
	if ms := a.models(); len(ms) != 1 || ms[0]["id"] != "tiny-q4" {
		t.Fatalf("placed-only still lists the owner's models: %v", ms)
	}
	if caps := a.placementCaps(); caps["accept"] != true || caps["diskFreeGb"].(float64) >= 40 {
		t.Fatalf("caps %v", caps)
	}
}

func TestDecryptsWhatTheStoreEncryptedAndRefusesTruncation(t *testing.T) {
	raw, _ := os.ReadFile("testdata/attest-vector.json")
	var v struct {
		Key, Label, PlainSha256, Nonce, PublicKey, Binding, GpuNonce string
		Models                                                       []string
	}
	if err := json.Unmarshal(raw, &v); err != nil {
		t.Fatal(err)
	}
	key, _ := base64.StdEncoding.DecodeString(v.Key)
	dst := filepath.Join(t.TempDir(), "plain")
	if err := decryptChunked("testdata/dseal-vector.bin", dst, key, v.Label); err != nil {
		t.Fatal(err)
	}
	if got, _ := fileSHA256(dst); got != v.PlainSha256 {
		t.Fatal("decrypted bytes differ from what the store encrypted")
	}
	sealed, _ := os.ReadFile("testdata/dseal-vector.bin")
	cut := filepath.Join(t.TempDir(), "cut")
	_ = os.WriteFile(cut, sealed[:len(sealed)-(4096+16)], 0o600) // drop the last chunk exactly
	if decryptChunked(cut, dst, key, v.Label) == nil {
		t.Fatal("a file without its last chunk decrypted")
	}
	if decryptChunked("testdata/dseal-vector.bin", dst, key, "other/file.gguf") == nil {
		t.Fatal("a chunk decrypted under another file's label")
	}
}

func TestEnclaveEvidenceBindsNonceKeyAndModelsLikeTheBroker(t *testing.T) {
	raw, _ := os.ReadFile("testdata/attest-vector.json")
	var v struct {
		Nonce, PublicKey, Binding, GpuNonce string
		Models                              []string
	}
	_ = json.Unmarshal(raw, &v)
	nonce, _ := base64.StdEncoding.DecodeString(v.Nonce)
	pub, _ := base64.StdEncoding.DecodeString(v.PublicKey)
	if hex.EncodeToString(attestBinding(nonce, pub, v.Models)) != v.Binding {
		t.Fatal("report_data differs from attest.binding in Python")
	}
	priv, _ := ecdh.X25519().GenerateKey(rand.Reader)
	a := &agent{cfg: Config{Enclave: true, TsmPath: "/fake"}, seal: &sealKeys{priv: priv, tier: tierConfidental}, placed: map[string]placed{}}
	var got []byte
	tsmReportFn = func(root string, data []byte) (string, []byte, []byte, error) {
		got = data
		return "sev_guest", bytes.Repeat([]byte{1}, 1184), []byte("aux"), nil
	}
	defer func() { tsmReportFn = tsmReport }()
	ev, err := a.evidence(context.Background(), nonce)
	if err != nil {
		t.Fatal(err)
	}
	if !bytes.Equal(got, attestBinding(nonce, priv.PublicKey().Bytes(), nil)) || ev["cpu"].(map[string]any)["type"] != "sev-snp" {
		t.Fatalf("evidence %v", ev)
	}
	if ev["gpu"] != nil {
		t.Fatal("no GPU helper configured, yet GPU evidence appeared")
	}
	plain := &agent{cfg: Config{}, seal: &sealKeys{priv: priv, tier: tierVisible}}
	plain.attest(nonce) // outside enclave mode: nothing is sent, nothing panics
}

func TestPlacementsNeedAnIsolatedEngine(t *testing.T) {
	pub, priv, _ := ed25519.GenerateKey(rand.Reader)
	weights := bytes.Repeat([]byte("GGUF-weights-"), 1000)
	fetched := 0
	store := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		fetched++
		http.ServeContent(w, r, "x", time.Time{}, bytes.NewReader(weights))
	}))
	defer store.Close()
	ollama := &fakeOllama{blobs: map[string][]byte{}}
	engine := httptest.NewServer(ollama)
	defer engine.Close()
	base := store.URL + "/store"
	a := placementAgent(t, base, engine.URL, pub, true)
	if caps := a.placementCaps(); caps["accept"] != true || caps["isolation"] != "vm" {
		t.Fatalf("an isolated provider that allows placements: %v", caps)
	}
	a.cfg.Isolation = ""
	if caps := a.placementCaps(); caps["accept"] != false || caps["isolation"] != nil {
		t.Fatalf("placements offered without isolation: %v", caps)
	}
	raw, _ := json.Marshal(placeFrame{Placement: "pl-1", Document: signedManifest(t, priv, weights, nil),
		Token: "dst1.t.k", StoreBase: base})
	a.place(context.Background(), raw)
	if len(a.placed) != 0 || fetched != 0 || len(ollama.blobs) != 0 {
		t.Fatalf("a provider without isolation fetched or placed a model: placed %v, fetched %d", a.placed, fetched)
	}
	if isolationProblem("machine", "") != nil || isolationProblem("vm", "") != nil || isolationProblem("bogus", "") == nil ||
		!strings.Contains(isolationProblem("", "").Error(), "-isolation") {
		t.Fatal("isolation modes")
	}
	if err := isolationProblem("user", ""); err == nil || !strings.Contains(err.Error(), "-engine") {
		t.Fatalf("user mode without a named engine: %v", err)
	}
	const engineURL = "http://127.0.0.1:11435"
	groups := accountGroups
	defer func() { accountGroups = groups }()
	accountGroups = func() []string { return []string{"staff", "admin"} }
	if err := isolationProblem("user", engineURL); err == nil || !strings.Contains(err.Error(), "administrator") {
		t.Fatalf("user mode in an administrator account: %v", err)
	}
	accountGroups = func() []string { return nil }
	if err := isolationProblem("user", engineURL); runtime.GOOS != "windows" && (err == nil || !strings.Contains(err.Error(), "id -Gn")) {
		t.Fatalf("user mode where the groups are unknown: %v", err)
	}
	accountGroups = func() []string { return []string{"dynamis", "video", "render"} }
	if os.Geteuid() != 0 && isolationProblem("user", engineURL) != nil {
		t.Fatal("user mode in a separate standard account")
	}
}

func TestANamedEngineIsTheOnlyOneAndKeepsItsKind(t *testing.T) {
	serve := func(paths map[string]string) *httptest.Server {
		return httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if body, ok := paths[r.URL.Path]; ok {
				w.Write([]byte(body))
				return
			}
			w.WriteHeader(404)
		}))
	}
	ollama := serve(map[string]string{"/v1/models": `{"data":[]}`, "/api/version": `{"version":"0.13.0"}`})
	defer ollama.Close()
	lmstudio := serve(map[string]string{"/v1/models": `{"data":[]}`, "/api/v1/models": `{"models":[]}`})
	defer lmstudio.Close()
	other := serve(map[string]string{"/v1/models": `{"data":[]}`})
	defer other.Close()
	for _, c := range []struct{ url, kind string }{{ollama.URL, "ollama"}, {lmstudio.URL + "/", "lmstudio"}, {other.URL, "custom"}} {
		if url, kind := findEngine(Config{Engine: c.url}); url != strings.TrimRight(c.url, "/") || kind != c.kind {
			t.Fatalf("%s: got %s %s, want %s", c.url, url, kind, c.kind)
		}
	}
	// A named engine that does not answer is waited for: the agent must not reach for another port, which on a
	// shared computer may be the owner's own LM Studio on 127.0.0.1:1234.
	down := serve(nil)
	gone := down.URL
	down.Close()
	if url, kind := findEngine(Config{Engine: gone}); url != "" || kind != "" {
		t.Fatalf("fell back to %s (%s) while the named engine was down", url, kind)
	}
}

func TestStageTwoGuards(t *testing.T) {
	// Engine floors: Ollama from 0.17.1, never LM Studio.
	for v, ok := range map[string]bool{"0.17.1": true, "0.40.21": true, "v1.0.0": true, "0.17.0": false, "0.1.46": false, "": false} {
		if versionAtLeast(v, minOllama) != ok {
			t.Fatalf("version %q", v)
		}
	}
	a := &agent{engineTag: "lmstudio"}
	if err := a.engineProblem(); err == nil || !strings.Contains(err.Error(), "LM Studio") {
		t.Fatalf("LM Studio: %v", err)
	}
	a = &agent{engineTag: "ollama", engineVersion: "0.16.3"}
	if err := a.engineProblem(); err == nil || !strings.Contains(err.Error(), "CVE-2026-7482") {
		t.Fatalf("old Ollama: %v", err)
	}
	// sandbox mode is declared, and needs the named engine.
	if isolationProblem("sandbox", "") == nil || isolationProblem("sandbox", "http://127.0.0.1:11435") != nil {
		t.Fatal("sandbox mode")
	}
	// Paths: a second guard after the manifest's own checks.
	dir := t.TempDir()
	for p, ok := range map[string]bool{"m.gguf": true, "sub/m.gguf": true, "../m.gguf": false, "a/../../m.gguf": false} {
		if withinDir(dir, filepath.Join(dir, filepath.FromSlash(p))) != ok {
			t.Fatalf("withinDir %q", p)
		}
	}
	if withinDir(dir, dir) {
		t.Fatal("the folder itself is not a file inside it")
	}
}

func TestPlacementsTrustOnlyThePinnedStoreUseOurTemplateAndRemoveACrash(t *testing.T) {
	pub, priv, _ := ed25519.GenerateKey(rand.Reader)
	weights := bytes.Repeat([]byte("GGUF-weights-"), 2000)
	store := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		http.ServeContent(w, r, "x", time.Time{}, bytes.NewReader(weights))
	}))
	defer store.Close()
	ollama := &fakeOllama{blobs: map[string][]byte{}}
	engine := httptest.NewServer(ollama)
	defer engine.Close()
	base := store.URL + "/store"
	a := placementAgent(t, base, engine.URL, pub, true)
	run := func(doc map[string]any) {
		raw, _ := json.Marshal(placeFrame{Placement: "pl-1", Document: doc, Token: "dst1.t.k", StoreBase: base})
		a.place(context.Background(), raw)
	}
	// A key the owner lists in their own settings no longer counts.
	_, other, _ := ed25519.GenerateKey(rand.Reader)
	a.cfg.StoreKeys = []string{base64.StdEncoding.EncodeToString(other.Public().(ed25519.PublicKey))}
	run(signedManifest(t, other, weights, nil))
	if len(a.placed) != 0 || len(ollama.blobs) != 0 {
		t.Fatal("a manifest signed by an owner-listed store key was placed")
	}
	// The vetted template replaces the file's own.
	run(signedManifest(t, priv, weights, func(m map[string]any) { m["chatTemplate"] = "chatml" }))
	if len(a.placed) != 1 || ollama.created["template"] != chatTemplates["chatml"].template {
		t.Fatalf("placed %v, created %v", a.placed, ollama.created)
	}
	// A crash while serving: unplaced and removed from the engine.
	a.crashed("tiny-q4:latest", []byte(`{"error":"llama runner process has terminated: exit status 2"}`))
	if len(a.placed) != 0 || len(ollama.deleted) != 1 {
		t.Fatalf("after a crash: placed %v, deleted %v", a.placed, ollama.deleted)
	}
	a.crashed("tiny-q4:latest", []byte(`{"error":"busy"}`)) // not a crash, nothing placed: no effect
	// A model the engine cannot run is removed again before it is announced.
	ollama.crash = true
	run(signedManifest(t, priv, weights, nil))
	if len(a.placed) != 0 || len(ollama.deleted) != 2 {
		t.Fatalf("a model that crashed on its first token stayed: %v", a.placed)
	}
	// An unknown template family is refused outright.
	ollama.crash = false
	if _, err := verifyManifest(signedManifest(t, priv, weights, func(m map[string]any) { m["chatTemplate"] = "jinja-free-for-all" }),
		[]string{base64.StdEncoding.EncodeToString(pub)}); err == nil {
		t.Fatal("unknown template family accepted")
	}
}

func TestAPlacementNeedsTheOwnersOfflineSignatureNotOnlyTheStores(t *testing.T) {
	pub, priv, _ := ed25519.GenerateKey(rand.Reader)
	weights := bytes.Repeat([]byte("GGUF-weights-"), 2000)
	store := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		http.ServeContent(w, r, "x", time.Time{}, bytes.NewReader(weights))
	}))
	defer store.Close()
	ollama := &fakeOllama{blobs: map[string][]byte{}}
	engine := httptest.NewServer(ollama)
	defer engine.Close()
	base := store.URL + "/store"
	a := placementAgent(t, base, engine.URL, pub, true)
	run := func(doc map[string]any) {
		raw, _ := json.Marshal(placeFrame{Placement: "pl-1", Document: doc, Token: "dst1.t.k", StoreBase: base})
		a.place(context.Background(), raw)
	}
	other := storeSigned(t, priv, weights, func(m map[string]any) { m["id"] = "other-q4" })
	refused := []map[string]any{
		signedManifest(t, priv, weights, func(m map[string]any) { delete(m, "chatTemplate") }), // no vetted template
		storeSigned(t, priv, weights, nil),                  // the store's signature alone
		ownerSign(storeSigned(t, priv, weights, nil), priv), // "owner" signature made with the store's (server's) key
		func() map[string]any { // the owner's signature of another manifest, moved onto this one
			d := storeSigned(t, priv, weights, nil)
			d["owner"] = ownerSign(other, testOwner)["owner"]
			return d
		}(),
		func() map[string]any { // the owner's key over the bare signed bytes, without the prefix
			d := storeSigned(t, priv, weights, nil)
			signed, _ := base64.StdEncoding.DecodeString(d["signed"].(string))
			d["owner"] = map[string]any{"signature": base64.StdEncoding.EncodeToString(ed25519.Sign(testOwner, signed))}
			return d
		}(),
	}
	for i, doc := range refused {
		run(doc)
		if len(a.placed) != 0 || len(ollama.blobs) != 0 {
			t.Fatalf("case %d: placed without a valid owner signature", i)
		}
	}
	saved := builtinOwnerModelKeys
	builtinOwnerModelKeys = nil
	run(signedManifest(t, priv, weights, nil))
	builtinOwnerModelKeys = saved
	if len(a.placed) != 0 {
		t.Fatal("a build without a pinned owner key placed a model")
	}
	run(signedManifest(t, priv, weights, nil))
	if len(a.placed) != 1 {
		t.Fatalf("the owner-signed manifest was not placed: %v", a.placed)
	}
}

func TestTheBlobUploadNeverHandsNetHTTPAFile(t *testing.T) {
	f, err := os.CreateTemp(t.TempDir(), "blob")
	if err != nil {
		t.Fatal(err)
	}
	defer f.Close()
	body := streamBody(f)
	if _, isFile := body.(*os.File); isFile {
		t.Fatal("the body is the file itself")
	}
	if _, ok := body.(io.WriterTo); ok {
		t.Fatal("the body exposes WriteTo, which lets the copy use sendfile")
	}
}

func TestAPlacedModelIsRemovedWhenTheEngineWouldUseTheFilesOwnTemplate(t *testing.T) {
	pub, priv, _ := ed25519.GenerateKey(rand.Reader)
	weights := bytes.Repeat([]byte("GGUF-weights-"), 2000)
	store := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		http.ServeContent(w, r, "x", time.Time{}, bytes.NewReader(weights))
	}))
	defer store.Close()
	ollama := &fakeOllama{blobs: map[string][]byte{}, templateSource: "gguf_chat_template"}
	engine := httptest.NewServer(ollama)
	defer engine.Close()
	base := store.URL + "/store"
	a := placementAgent(t, base, engine.URL, pub, true)
	raw, _ := json.Marshal(placeFrame{Placement: "pl-1", Document: signedManifest(t, priv, weights, nil), Token: "dst1.t.k", StoreBase: base})
	a.place(context.Background(), raw)
	if len(a.placed) != 0 || len(ollama.deleted) != 1 {
		t.Fatalf("a model the engine would chat with through the file's template stayed: placed %v, deleted %v", a.placed, ollama.deleted)
	}
	ollama.templateSource = "go_template"
	a.place(context.Background(), raw)
	if len(a.placed) != 1 {
		t.Fatalf("not placed with our template in use: %v", a.placed)
	}
}

func TestAnEmbeddingModelIsPlacedWithoutATemplateAndAnnouncedAsEmbed(t *testing.T) {
	pub, priv, _ := ed25519.GenerateKey(rand.Reader)
	weights := bytes.Repeat([]byte("GGUF-embed-"), 2000)
	store := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		http.ServeContent(w, r, "x", time.Time{}, bytes.NewReader(weights))
	}))
	defer store.Close()
	ollama := &fakeOllama{blobs: map[string][]byte{}, templateSource: "gguf_chat_template"}
	engine := httptest.NewServer(ollama)
	defer engine.Close()
	base := store.URL + "/store"
	a := placementAgent(t, base, engine.URL, pub, true)
	embed := func(m map[string]any) { m["kind"] = "embed"; m["id"] = "nomic-x"; delete(m, "chatTemplate") }
	// An embedding model that names a chat template, or a kind the agent does not know, is refused.
	keys := []string{base64.StdEncoding.EncodeToString(pub)}
	if _, err := verifyManifest(signedManifest(t, priv, weights, func(m map[string]any) { embed(m); m["chatTemplate"] = "chatml" }), keys); err == nil {
		t.Fatal("an embedding manifest with a chat template was accepted")
	}
	if _, err := verifyManifest(signedManifest(t, priv, weights, func(m map[string]any) { m["kind"] = "rerank" }), keys); err == nil {
		t.Fatal("an unknown kind was accepted")
	}
	// A chat model still needs its template family.
	if _, err := verifyManifest(signedManifest(t, priv, weights, func(m map[string]any) { delete(m, "chatTemplate") }), keys); err == nil {
		t.Fatal("a chat model without a template family was accepted")
	}
	raw, _ := json.Marshal(placeFrame{Placement: "pl-e", Document: signedManifest(t, priv, weights, embed), Token: "dst1.t.k", StoreBase: base})
	// The engine cannot embed with it: removed again before it is announced.
	ollama.crash = true
	a.place(context.Background(), raw)
	if len(a.placed) != 0 || len(ollama.deleted) != 1 {
		t.Fatalf("an embedding model the engine could not run stayed: placed %v, deleted %v", a.placed, ollama.deleted)
	}
	ollama.crash = false
	a.place(context.Background(), raw)
	if len(a.placed) != 1 || a.placed["nomic-x"].Kind != "embed" {
		t.Fatalf("embedding model not placed: %v", a.placed)
	}
	// No template was set and none was checked (the engine's answer about templates does not apply); one embedding was asked.
	if _, ok := ollama.created["template"]; ok || ollama.showCalls != 0 || ollama.embedCalls != 2 {
		t.Fatalf("created %v, show calls %d, embed calls %d", ollama.created, ollama.showCalls, ollama.embedCalls)
	}
	if a.placedKind("nomic-x") != "embed" || a.placedKind("tiny-q4") != "" {
		t.Fatal("placed kind")
	}
}

func placeQwen3(t *testing.T, ollama *fakeOllama, family string) *agent {
	t.Helper()
	pub, priv, _ := ed25519.GenerateKey(rand.Reader)
	weights := bytes.Repeat([]byte("GGUF-qwen3-"), 2000)
	store := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		http.ServeContent(w, r, "x", time.Time{}, bytes.NewReader(weights))
	}))
	t.Cleanup(store.Close)
	engine := httptest.NewServer(ollama)
	t.Cleanup(engine.Close)
	base := store.URL + "/store"
	a := placementAgent(t, base, engine.URL, pub, true)
	if ollama.modelInfo != nil {
		a.memoryGiB = 8 // the owner's RTX 4060 laptop
	}
	raw, _ := json.Marshal(placeFrame{Placement: "pl-q", Document: signedManifest(t, priv, weights, func(m map[string]any) { m["chatTemplate"] = family }),
		Token: "dst1.t.k", StoreBase: base})
	a.place(context.Background(), raw)
	return a
}

func TestAQwen3ModelIsPlacedWithToolsItsParserAndReasoningOff(t *testing.T) {
	ollama := &fakeOllama{blobs: map[string][]byte{}}
	a := placeQwen3(t, ollama, "qwen3")
	tmpl, _ := ollama.created["template"].(string)
	if len(a.placed) != 1 || !strings.HasSuffix(tmpl, "<|im_start|>assistant\n<think>\n\n</think>\n\n") {
		t.Fatalf("placed %v, template %q", a.placed, tmpl)
	}
	if !strings.Contains(tmpl, "{{- if .Tools }}") || !strings.Contains(tmpl, "<function={{ .Function.Name }}>") {
		t.Fatal("the qwen3 template offers no tools")
	}
	if ollama.created["parser"] != "qwen3.5" {
		t.Fatalf("created with parser %v, want Ollama's qwen3.5", ollama.created["parser"])
	}
	if p := a.placed["tiny-q4"]; p.ChatTemplate != "qwen3" {
		t.Fatalf("the record keeps family %q", p.ChatTemplate)
	}
	// One tool call before it is announced, asked with reasoning off.
	if len(ollama.chats) != 1 || ollama.chats[0]["tools"] == nil || ollama.chats[0]["reasoning_effort"] != "none" {
		t.Fatalf("tool check requests %v", ollama.chats)
	}
}

func TestAQwen3PlainModelKeepsTheTemplateWithoutTools(t *testing.T) {
	ollama := &fakeOllama{blobs: map[string][]byte{}}
	a := placeQwen3(t, ollama, "qwen3-plain")
	tmpl, _ := ollama.created["template"].(string)
	if len(a.placed) != 1 || tmpl != qwen3PlainTemplate || ollama.created["parser"] != nil || len(ollama.chats) != 0 {
		t.Fatalf("placed %v, template %q, parser %v, chats %d", a.placed, tmpl, ollama.created["parser"], len(ollama.chats))
	}
	// The same ChatML turns otherwise: only the opening of the answer differs.
	if strings.TrimSuffix(tmpl, "<think>\n\n</think>\n\n") != chatTemplates["chatml"].template {
		t.Fatal("qwen3-plain is not ChatML with an empty thinking block")
	}
}

func TestAQwen3PlacementIsRemovedWhenTheEngineHasNoSuchParser(t *testing.T) {
	ollama := &fakeOllama{blobs: map[string][]byte{}, ignoreParser: true}
	a := placeQwen3(t, ollama, "qwen3")
	if len(a.placed) != 0 || len(ollama.deleted) != 1 {
		t.Fatalf("placed %v, deleted %v", a.placed, ollama.deleted)
	}
}

func TestAQwen3PlacementIsRemovedWhenNoToolCallComesBack(t *testing.T) {
	ollama := &fakeOllama{blobs: map[string][]byte{}, noToolCall: true}
	a := placeQwen3(t, ollama, "qwen3")
	if len(a.placed) != 0 || len(ollama.deleted) != 1 {
		t.Fatalf("placed %v, deleted %v", a.placed, ollama.deleted)
	}
}
