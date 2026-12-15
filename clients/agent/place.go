package main

// Placement: the operator puts a model from the DYNAMIS store on this GPU, if and only if the owner allowed it
// (`-accept-placements on`, or the setting in config.json). The agent checks the store's signature on the manifest,
// downloads each file from the store (resuming), checks its size and SHA-256 against the manifest, and hands the file to
// the engine: Ollama gets it through its content-addressed blob API, LM Studio from a folder of its models directory.
// The model is then served under its store id. Pickle formats never arrive: the store refuses them, and this side
// accepts GGUF only.

import (
	"bytes"
	"context"
	"crypto/ed25519"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"net/http"
	"net/url"
	"os"
	"path"
	"path/filepath"
	"regexp"
	"sort"
	"strings"
	"time"
)

// Public keys of the DYNAMIS store that signs model manifests (GET https://dynamis.modelmarket.dev/store/v1/key).
// Placements trust only these, pinned in the build (from 0.2.3): config.json `storeKeys` and `storeBases` are ignored
// for placements, so a provider runs placed models from this hub's store only.
var builtinStoreKeys = []string{
	"uFO6p0UpYJ9xPaxXtyR/5i/wl32tdbU/QEa7XPBdBAQ=", // store-ba829204790677eb, dynamis.modelmarket.dev/store, 2026-12-12
}

// Public keys of the owner's offline model-signing key (dynamis-store keygen, on the owner's Mac; never on a server).
// From 0.2.4 a placement also needs the owner's signature over the store document's exact signed bytes: the store's
// own key lives on the server, so on its own it no longer suffices. Pinned identically in
// server/dynamis_server/ownerkey.py; a relay test keeps the two lists equal. Empty: no placements at all.
var builtinOwnerModelKeys = []string{
	"4v/UyszLCGCdBstgBoBs/kejrmZGwOko0wT7AeHxDak=", // owner-774a1abb62d8589e, made on the owner's Mac 2026-12-13
}

// The owner signs ownerModelPrefix followed by the signed bytes (domain separation from every other signature).
const ownerModelPrefix = "dynamis-owner-model/1\n"

// verifyOwner: the store document carries the owner's signature with a pinned key, over the same signed bytes. It
// returns the id of the key that signed.
func verifyOwner(doc map[string]any, keys []string) (string, error) {
	if len(keys) == 0 {
		return "", errors.New("this agent build pins no owner model key, so it takes no placements")
	}
	owner, _ := doc["owner"].(map[string]any)
	sigB64, _ := owner["signature"].(string)
	signedB64, _ := doc["signed"].(string)
	signed, err1 := base64.StdEncoding.DecodeString(signedB64)
	sig, err2 := base64.StdEncoding.DecodeString(sigB64)
	if owner == nil || err1 != nil || err2 != nil || len(sig) != ed25519.SignatureSize {
		return "", errors.New("the manifest carries no owner signature: the model is awaiting the owner's approval")
	}
	msg := append([]byte(ownerModelPrefix), signed...)
	for _, k := range keys {
		pub, err := base64.StdEncoding.DecodeString(k)
		if err == nil && len(pub) == ed25519.PublicKeySize && ed25519.Verify(pub, msg, sig) {
			return ownerKeyID(pub), nil
		}
	}
	return "", errors.New("the manifest is not signed by the owner's model key pinned in this agent")
}

var (
	storeModelID = regexp.MustCompile(`^[a-z0-9][a-z0-9._-]{0,63}$`)
	storeFile    = regexp.MustCompile(`^[A-Za-z0-9_.-][A-Za-z0-9_./-]{0,254}$`)
	sha256Hex    = regexp.MustCompile(`^[0-9a-f]{64}$`)
)

type manifestFile struct {
	Path         string `json:"path"`
	Size         int64  `json:"size"`
	SHA256       string `json:"sha256"`
	CipherSHA256 string `json:"cipherSha256,omitempty"`
	CipherSize   int64  `json:"cipherSize,omitempty"`
}

// Size ceilings for a placement: no file, and no model, larger than this is written.
const (
	maxPlacedFile  = 64 << 30
	maxPlacedModel = 128 << 30
)

type storeManifest struct {
	ChatTemplate  string            `json:"chatTemplate,omitempty"` // a vetted template family the store detected
	Schema        string            `json:"schema"`
	ID            string            `json:"id"`
	Kind          string            `json:"kind"`
	Format        string            `json:"format"`
	Files         []manifestFile    `json:"files"`
	Size          int64             `json:"size"`
	ContentDigest string            `json:"contentDigest"`
	Encrypted     *json.RawMessage  `json:"encrypted"`
	License       map[string]string `json:"license"`
}

type placed struct {
	Placement     string    `json:"placement"`
	Model         string    `json:"model"`
	EngineModel   string    `json:"engineModel"`
	Engine        string    `json:"engine"`
	ContentDigest string    `json:"contentDigest"`
	OwnerKeyID    string    `json:"ownerKeyId,omitempty"` // the owner key that signed it (from 0.2.12)
	Dir           string    `json:"dir"`
	Bytes         int64     `json:"bytes"`
	Instance      string    `json:"instance,omitempty"`
	Kind          string    `json:"kind,omitempty"`         // "embed" for an embedding model; "" or "chat" for chat
	ChatTemplate  string    `json:"chatTemplate,omitempty"` // the vetted template family it was created with (from 0.2.14)
	At            time.Time `json:"at"`
}

func (a *agent) placementsPath() string { return filepath.Join(homeDir(), "placements.json") }

func (a *agent) loadPlacements() {
	a.placed = map[string]placed{}
	if b, err := os.ReadFile(a.placementsPath()); err == nil {
		_ = json.Unmarshal(b, &a.placed)
	}
}

func (a *agent) savePlacements() {
	a.mu.Lock()
	b, _ := json.MarshalIndent(a.placed, "", " ")
	a.mu.Unlock()
	_ = os.WriteFile(a.placementsPath(), b, 0o600)
}

// storeID maps an engine's model id to the store id it was placed under (unchanged for the owner's own models).
func (a *agent) storeID(engineID string) string {
	a.mu.Lock()
	defer a.mu.Unlock()
	for _, p := range a.placed {
		if p.EngineModel == engineID || strings.TrimSuffix(engineID, ":latest") == p.EngineModel {
			return p.Model
		}
	}
	return engineID
}

// placedKind is the kind the store signed for a placed model ("embed" or "chat"), "" when id is not placed.
func (a *agent) placedKind(id string) string {
	a.mu.Lock()
	defer a.mu.Unlock()
	p, ok := a.placed[id]
	if !ok {
		return ""
	}
	if p.Kind == "embed" {
		return "embed"
	}
	return "chat"
}

func (a *agent) isPlaced(id string) bool {
	a.mu.Lock()
	defer a.mu.Unlock()
	_, ok := a.placed[id]
	return ok
}

// toEngine rewrites a buyer's model (a store id) to the engine's own name for it.
func (a *agent) toEngine(body []byte) []byte {
	var m map[string]json.RawMessage
	if json.Unmarshal(body, &m) != nil {
		return body
	}
	var id string
	if json.Unmarshal(m["model"], &id) != nil {
		return body
	}
	a.mu.Lock()
	p, ok := a.placed[id]
	a.mu.Unlock()
	if !ok || p.EngineModel == id {
		return body
	}
	m["model"], _ = json.Marshal(p.EngineModel)
	out, err := json.Marshal(m)
	if err != nil {
		return body
	}
	return out
}

func (a *agent) placementBytes() int64 {
	a.mu.Lock()
	defer a.mu.Unlock()
	var n int64
	for _, p := range a.placed {
		n += p.Bytes
	}
	return n
}

func (a *agent) placementCaps() map[string]any {
	a.mu.Lock()
	accept, budget, tag, isolation, engine := a.cfg.AcceptPlacements, a.cfg.Schedule.DiskGb, a.engineTag, a.cfg.Isolation, a.cfg.Engine
	a.mu.Unlock()
	free := budget - float64(a.placementBytes())/1e9
	if free < 0 {
		free = 0
	}
	accept = accept && isolationProblem(isolation, engine) == nil && a.engineProblem() == nil
	caps := map[string]any{"accept": accept, "engine": tag, "diskFreeGb": free}
	if isolation != "" {
		caps["isolation"] = isolation
	}
	return caps
}

// verifyManifest checks the store signature over the exact signed bytes and the manifest's own consistency.
func verifyManifest(doc map[string]any, keys []string) (*storeManifest, error) {
	signedB64, _ := doc["signed"].(string)
	sigB64, _ := doc["signature"].(string)
	signed, err1 := base64.StdEncoding.DecodeString(signedB64)
	sig, err2 := base64.StdEncoding.DecodeString(sigB64)
	if err1 != nil || err2 != nil {
		return nil, errors.New("malformed store document")
	}
	ok := false
	for _, k := range keys {
		pub, err := base64.StdEncoding.DecodeString(k)
		if err == nil && len(pub) == ed25519.PublicKeySize && ed25519.Verify(pub, signed, sig) {
			ok = true
			break
		}
	}
	if !ok {
		return nil, errors.New("the manifest is not signed by a store this agent trusts")
	}
	var m storeManifest
	if err := json.Unmarshal(signed, &m); err != nil || m.Schema != "dynamis-model/1" {
		return nil, errors.New("not a DYNAMIS model manifest")
	}
	if !storeModelID.MatchString(m.ID) || len(m.Files) == 0 || len(m.Files) > 64 {
		return nil, errors.New("invalid manifest")
	}
	type entry struct {
		Path   string `json:"path"`
		SHA256 string `json:"sha256"`
		Size   int64  `json:"size"`
	}
	content := []entry{}
	var total int64
	for _, f := range m.Files {
		clean := path.Clean(f.Path)
		if !storeFile.MatchString(f.Path) || clean != f.Path || strings.HasPrefix(clean, "../") || path.IsAbs(clean) ||
			strings.Contains(f.Path, "\\") || !sha256Hex.MatchString(f.SHA256) || f.Size < 0 || f.Size > maxPlacedFile {
			return nil, fmt.Errorf("invalid file entry %q", f.Path)
		}
		total += f.Size
		if f.CipherSHA256 != "" && !sha256Hex.MatchString(f.CipherSHA256) {
			return nil, fmt.Errorf("invalid file entry %q", f.Path)
		}
		content = append(content, entry{f.Path, f.SHA256, f.Size})
	}
	canon, _ := canonicalJSON(map[string]any{"files": content})
	digest := sha256.Sum256(canon)
	if m.ContentDigest != "sha256:"+hex.EncodeToString(digest[:]) {
		return nil, errors.New("the content digest does not match the files")
	}
	if m.Format != "gguf" {
		return nil, fmt.Errorf("this agent places GGUF models; this one is %s", m.Format)
	}
	if total > maxPlacedModel || m.Size != total {
		return nil, errors.New("the manifest's sizes do not add up or exceed the placement ceiling")
	}
	switch m.Kind {
	case "embed":
		// From 0.2.9: an embedding model never chats, so it has no template to replace. One that names a chat template
		// was not pulled as an embedding model and is refused rather than guessed at.
		if m.ChatTemplate != "" {
			return nil, errors.New("an embedding model's manifest names a chat template")
		}
		return &m, nil
	case "chat", "":
	default:
		return nil, fmt.Errorf("unknown model kind %q", m.Kind)
	}
	if m.ChatTemplate == "" {
		// From 0.2.4: without a family the engine would fall back to the template inside the file.
		return nil, errors.New("the manifest names no vetted chat template family (pulled before the store detected one)")
	}
	if chatTemplates[m.ChatTemplate].template == "" {
		return nil, fmt.Errorf("unknown chat template family %q", m.ChatTemplate)
	}
	return &m, nil
}

// storeBaseAllowed: the store must be on the DYNAMIS server's own host, over HTTPS. (Before 0.2.3 the owner could list
// other stores in storeBases; placements now come from this hub's store only.)
func (a *agent) storeBaseAllowed(base string) bool { return storeBaseCheck(a, base) }

// storeBaseCheck is a variable only so that tests can point placements at a local test store.
var storeBaseCheck = func(a *agent, base string) bool {
	u, err := url.Parse(base)
	if err != nil || u.User != nil || u.RawQuery != "" {
		return false
	}
	server, err := url.Parse(a.cfg.Server)
	return err == nil && u.Scheme == "https" && u.Host == server.Host
}

// withinDir: dst resolves inside dir (a second guard after the manifest's own path checks).
func withinDir(dir, dst string) bool {
	rel, err := filepath.Rel(dir, dst)
	return err == nil && rel != "." && !filepath.IsAbs(rel) && rel != ".." && !strings.HasPrefix(rel, ".."+string(filepath.Separator))
}

type placeFrame struct {
	Placement string         `json:"placement"`
	Document  map[string]any `json:"document"`
	Token     string         `json:"token"`
	StoreBase string         `json:"storeBase"`
}

func (a *agent) report(id, status string, extra map[string]any) {
	f := frame{"type": "placement", "placement": id, "status": status}
	for k, v := range extra {
		f[k] = v
	}
	_ = a.send(f)
}

func (a *agent) place(ctx context.Context, raw []byte) {
	var f placeFrame
	if json.Unmarshal(raw, &f) != nil || f.Placement == "" || len(f.Placement) > 64 {
		return
	}
	fail := func(err error) {
		log.Printf("placement %s failed: %v", f.Placement, err)
		a.report(f.Placement, "failed", map[string]any{"error": err.Error()})
	}
	a.mu.Lock()
	accept, keys, ownerKeys, tag, isolation, engine := a.cfg.AcceptPlacements, builtinStoreKeys, builtinOwnerModelKeys,
		a.engineTag, a.cfg.Isolation, a.cfg.Engine
	a.mu.Unlock()
	if !accept {
		fail(errors.New("the owner of this computer has not allowed placements"))
		return
	}
	// The engine parses every file we place: a flaw in it must not reach the owner's own files.
	if err := isolationProblem(isolation, engine); err != nil {
		fail(err)
		return
	}
	if err := a.engineProblem(); err != nil {
		fail(err)
		return
	}
	m, err := verifyManifest(f.Document, keys)
	if err != nil {
		fail(err)
		return
	}
	ownerKey, err := verifyOwner(f.Document, ownerKeys)
	if err != nil {
		fail(err)
		return
	}
	if reason := revokedReason(m.ContentDigest, ownerKey); reason != "" {
		fail(fmt.Errorf("the owner revoked the signature on this model: %s", reason))
		return
	}
	if !a.storeBaseAllowed(f.StoreBase) {
		fail(fmt.Errorf("store %q is not on the DYNAMIS server's host", f.StoreBase))
		return
	}
	var key []byte
	if m.Encrypted != nil && string(*m.Encrypted) != "null" {
		if key, err = a.modelKey(ctx, f, m); err != nil {
			fail(err)
			return
		}
	}
	caps := a.placementCaps()
	if float64(m.Size)/1e9 > caps["diskFreeGb"].(float64) {
		fail(fmt.Errorf("the model needs %.1f GB; the owner gave %.1f GB more to models", float64(m.Size)/1e9, caps["diskFreeGb"]))
		return
	}
	dir := filepath.Join(homeDir(), "models", m.ID)
	if tag == "lmstudio" {
		dir = filepath.Join(a.lmstudioDir(), "dynamis", m.ID)
	}
	if err := os.MkdirAll(dir, 0o700); err != nil {
		fail(err)
		return
	}
	var done int64
	for _, file := range m.Files {
		dst := filepath.Join(dir, filepath.FromSlash(file.Path))
		if !withinDir(dir, dst) {
			fail(fmt.Errorf("%s resolves outside the model's folder", file.Path))
			return
		}
		if err := os.MkdirAll(filepath.Dir(dst), 0o700); err != nil {
			fail(err)
			return
		}
		src := dst
		if key != nil && file.CipherSHA256 != "" {
			src = dst + ".sealed"
			if err := a.download(ctx, f, m.ID, file.Path, src, file.CipherSHA256, file.CipherSize, &done); err != nil {
				fail(err)
				return
			}
			a.report(f.Placement, "verifying", map[string]any{"progress": file.Path})
			if err := decryptChunked(src, dst, key, file.Path); err != nil {
				fail(fmt.Errorf("%s: %w", file.Path, err))
				return
			}
			_ = os.Remove(src)
			if got, err := fileSHA256(dst); err != nil || got != file.SHA256 {
				fail(fmt.Errorf("%s: decrypted weights do not match the manifest", file.Path))
				return
			}
			continue
		}
		if err := a.download(ctx, f, m.ID, file.Path, dst, file.SHA256, file.Size, &done); err != nil {
			fail(err)
			return
		}
	}
	a.report(f.Placement, "loading", nil)
	engineModel, instance, err := a.importModel(ctx, m, dir)
	if err != nil {
		fail(err)
		return
	}
	// Our template must be the one the engine chats with, not the one embedded in the file. An embedding model does not
	// chat, so it has none.
	if m.Kind != "embed" {
		if err := a.templateProblem(ctx, engineModel, chatTemplates[m.ChatTemplate].parser); err != nil {
			a.dropFromEngine(engineModel, tag, instance)
			_ = os.RemoveAll(dir)
			fail(fmt.Errorf("removed again: %w", err))
			return
		}
		a.applyPlacedContext(ctx, placed{Model: m.ID, EngineModel: engineModel, Engine: tag, Bytes: m.Size, Kind: m.Kind, ChatTemplate: m.ChatTemplate})
	}
	// One token (or one embedding) before we announce it: an engine that crashes on this file must crash here, not on
	// a buyer.
	if err := a.smokeTest(ctx, engineModel, m.Kind == "embed"); err != nil {
		a.dropFromEngine(engineModel, tag, instance)
		_ = os.RemoveAll(dir)
		fail(fmt.Errorf("the engine could not run this model, so it was removed again: %w", err))
		return
	}
	// A family that offers tools must call one before it is announced with tool support (from 0.2.14).
	if t := chatTemplates[m.ChatTemplate]; m.Kind != "embed" && t.parser != "" {
		if err := a.toolSmokeTest(ctx, engineModel, t.thinkOff); err != nil {
			a.dropFromEngine(engineModel, tag, instance)
			_ = os.RemoveAll(dir)
			fail(fmt.Errorf("the model did not call a tool through the engine, so it was removed again: %w", err))
			return
		}
	}
	// A revocation may have arrived during the download (a 9B took hours).
	if reason := revokedReason(m.ContentDigest, ownerKey); reason != "" {
		a.dropFromEngine(engineModel, tag, instance)
		_ = os.RemoveAll(dir)
		fail(fmt.Errorf("the owner revoked the signature on this model: %s", reason))
		return
	}
	a.mu.Lock()
	a.placed[m.ID] = placed{Placement: f.Placement, Model: m.ID, EngineModel: engineModel, Engine: tag, ContentDigest: m.ContentDigest,
		OwnerKeyID: ownerKey, Dir: dir, Bytes: m.Size, Instance: instance, Kind: m.Kind, ChatTemplate: m.ChatTemplate, At: time.Now()}
	a.showCache = nil
	a.mu.Unlock()
	a.savePlacements()
	log.Printf("placed %s (%s) as %s on %s", m.ID, m.ContentDigest, engineModel, tag)
	a.report(f.Placement, "ready", map[string]any{"servedAs": m.ID})
	a.stateNow()
	a.reattest()
}

func (a *agent) stateNow() {
	select {
	case a.stateChanged <- struct{}{}:
	default:
	}
}

func fileSHA256(p string) (string, error) {
	f, err := os.Open(p)
	if err != nil {
		return "", err
	}
	defer f.Close()
	h := sha256.New()
	if _, err := io.Copy(h, f); err != nil {
		return "", err
	}
	return hex.EncodeToString(h.Sum(nil)), nil
}

var storeHTTP = &http.Client{Timeout: 0, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}

func (a *agent) lmstudioDir() string {
	if a.cfg.LmstudioModelsDir != "" {
		return a.cfg.LmstudioModelsDir
	}
	h, _ := os.UserHomeDir()
	return filepath.Join(h, ".lmstudio", "models")
}

func ggufOf(m *storeManifest, dir string) (string, manifestFile, error) {
	for _, f := range m.Files {
		if strings.HasSuffix(strings.ToLower(f.Path), ".gguf") {
			return filepath.Join(dir, filepath.FromSlash(f.Path)), f, nil
		}
	}
	return "", manifestFile{}, errors.New("no GGUF file in the manifest")
}

// importModel registers the verified file with the engine and returns the engine's name for it.
func (a *agent) importModel(ctx context.Context, m *storeManifest, dir string) (string, string, error) {
	file, entry, err := ggufOf(m, dir)
	if err != nil {
		return "", "", err
	}
	c := engineClient(10 * time.Minute)
	switch a.engineTag {
	case "ollama":
		fh, err := os.Open(file)
		if err != nil {
			return "", "", err
		}
		defer fh.Close()
		digest := "sha256:" + entry.SHA256
		req, _ := http.NewRequestWithContext(ctx, http.MethodPost, a.engine+"/api/blobs/"+digest, streamBody(fh))
		req.ContentLength = entry.Size
		resp, err := c.Do(req)
		if err != nil {
			return "", "", fmt.Errorf("ollama blob upload: %w", err)
		}
		resp.Body.Close()
		if resp.StatusCode != http.StatusCreated && resp.StatusCode != http.StatusOK {
			return "", "", fmt.Errorf("ollama refused the blob (%d): its own SHA-256 check failed or the disk is full", resp.StatusCode)
		}
		create := map[string]any{"model": m.ID, "files": map[string]string{path.Base(entry.Path): digest}, "stream": false}
		if t, ok := chatTemplates[m.ChatTemplate]; ok {
			// Our vetted template replaces the one embedded in the file: the file's own template is never used.
			create["template"] = t.template
			create["parameters"] = map[string]any{"stop": t.stop}
			if t.parser != "" {
				create["parser"] = t.parser
			}
		}
		body, _ := json.Marshal(create)
		resp, err = c.Post(a.engine+"/api/create", "application/json", bytes.NewReader(body))
		if err != nil {
			return "", "", fmt.Errorf("ollama create: %w", err)
		}
		msg, _ := io.ReadAll(io.LimitReader(resp.Body, 4096))
		resp.Body.Close()
		if resp.StatusCode != http.StatusOK {
			return "", "", fmt.Errorf("ollama create (%d): %s", resp.StatusCode, msg)
		}
		_ = os.Remove(file) // Ollama keeps its own copy of the blob
		return m.ID + ":latest", "", nil
	case "lmstudio":
		key, err := a.lmstudioKey(ctx, filepath.Base(dir))
		if err != nil {
			return "", "", err
		}
		body, _ := json.Marshal(map[string]any{"model": key})
		resp, err := c.Post(a.engine+"/api/v1/models/load", "application/json", bytes.NewReader(body))
		if err != nil {
			return "", "", fmt.Errorf("LM Studio load: %w", err)
		}
		msg, _ := io.ReadAll(io.LimitReader(resp.Body, 8192))
		resp.Body.Close()
		if resp.StatusCode != http.StatusOK {
			return "", "", fmt.Errorf("LM Studio load (%d): %s", resp.StatusCode, msg)
		}
		var loaded struct {
			InstanceID string `json:"instance_id"`
		}
		_ = json.Unmarshal(msg, &loaded)
		id := loaded.InstanceID
		if id == "" {
			id = key
		}
		return id, loaded.InstanceID, nil
	}
	return "", "", fmt.Errorf("placement needs Ollama or LM Studio; this engine is %s", a.engineTag)
}

// lmstudioKey finds the key LM Studio gave the model folder dynamis/<id> after it noticed the new file.
func (a *agent) lmstudioKey(ctx context.Context, id string) (string, error) {
	deadline := time.Now().Add(60 * time.Second)
	for time.Now().Before(deadline) {
		req, _ := http.NewRequestWithContext(ctx, http.MethodGet, a.engine+"/api/v1/models", nil)
		if resp, err := engineClient(5 * time.Second).Do(req); err == nil {
			var list struct {
				Models []struct {
					Key, Publisher string
				} `json:"models"`
			}
			_ = json.NewDecoder(io.LimitReader(resp.Body, maxBodyBytes)).Decode(&list)
			resp.Body.Close()
			cands := []string{}
			for _, m := range list.Models {
				if m.Publisher == "dynamis" && (m.Key == id || strings.Contains(m.Key, id) || strings.Contains(id, m.Key)) {
					cands = append(cands, m.Key)
				}
			}
			sort.Slice(cands, func(i, j int) bool { return len(cands[i]) > len(cands[j]) })
			if len(cands) > 0 {
				return cands[0], nil
			}
		}
		select {
		case <-ctx.Done():
			return "", ctx.Err()
		case <-time.After(2 * time.Second):
		}
	}
	return "", errors.New("LM Studio did not list the placed model within 60 s")
}

func (a *agent) unplace(raw []byte) {
	var f struct{ Placement, Model string }
	if json.Unmarshal(raw, &f) != nil {
		return
	}
	a.mu.Lock()
	p, ok := a.placed[f.Model]
	if ok && p.Placement == f.Placement {
		delete(a.placed, f.Model)
	}
	a.mu.Unlock()
	if !ok || p.Placement != f.Placement {
		return
	}
	a.dropFromEngine(p.EngineModel, p.Engine, p.Instance)
	if strings.HasPrefix(p.Dir, homeDir()) || strings.HasPrefix(p.Dir, filepath.Join(a.lmstudioDir(), "dynamis")) {
		_ = os.RemoveAll(p.Dir)
	}
	a.savePlacements()
	a.report(f.Placement, "removed", nil)
	a.stateNow()
	a.reattest()
}

func (a *agent) dropFromEngine(engineModel, engine, instance string) {
	c := engineClient(30 * time.Second)
	switch engine {
	case "ollama":
		body, _ := json.Marshal(map[string]string{"model": engineModel})
		req, _ := http.NewRequest(http.MethodDelete, a.engine+"/api/delete", bytes.NewReader(body))
		if resp, err := c.Do(req); err == nil {
			resp.Body.Close()
		}
	case "lmstudio":
		if instance != "" {
			body, _ := json.Marshal(map[string]string{"instance_id": instance})
			if resp, err := c.Post(a.engine+"/api/v1/models/unload", "application/json", bytes.NewReader(body)); err == nil {
				resp.Body.Close()
			}
		}
	}
}

// templateProblem: newer Ollama chooses between the model's Go TEMPLATE (ours) and the chat template embedded in the
// GGUF, and picks the embedded one when it claims more capabilities (seen with Ollama 0.40.22 on 2026-12-13:
// "template selection ... selected=gguf_chat_template" despite our TEMPLATE). OLLAMA_GO_TEMPLATE=1 on the engine forces
// ours; the isolated installers set it. /api/show reports the choice as template_source (from Ollama 0.40.7).
//
// From 0.2.14 a family may name one of Ollama's built-in output parsers. Ollama then reports template_source "parser":
// with a parser and no renderer it still renders the prompt with the model's Go template (ours), turns llama-server's
// own template off, and reads the answer with that parser (Ollama 0.40.22, server/prompt.go renderPrompt).
func (a *agent) templateProblem(ctx context.Context, engineModel, parser string) error {
	if a.engineTag != "ollama" {
		return nil
	}
	body, _ := json.Marshal(map[string]any{"model": engineModel})
	req, _ := http.NewRequestWithContext(ctx, http.MethodPost, a.engine+"/api/show", bytes.NewReader(body))
	resp, err := engineClient(30 * time.Second).Do(req)
	if err != nil {
		return fmt.Errorf("the engine did not say which chat template it uses: %w", err)
	}
	var show struct {
		TemplateSource string `json:"template_source"`
		Parser         string `json:"parser"`
		Renderer       string `json:"renderer"`
	}
	err = json.NewDecoder(io.LimitReader(resp.Body, 4<<20)).Decode(&show)
	resp.Body.Close()
	switch {
	case err != nil || resp.StatusCode != http.StatusOK:
		return fmt.Errorf("the engine did not say which chat template it uses (%d)", resp.StatusCode)
	case parser != "" && show.TemplateSource == "parser" && show.Parser == parser && show.Renderer == "":
		return nil
	case parser != "":
		return fmt.Errorf("the engine does not read this model's answers with its built-in %s parser (template source %q, "+
			"parser %q): Ollama %s may be too old for it; the isolated installers bring one that has it", parser,
			show.TemplateSource, show.Parser, a.engineVersion)
	case show.TemplateSource == "go_template":
		return nil
	case show.TemplateSource == "" && !versionAtLeast(a.engineVersion, [3]int{0, 30, 0}):
		return nil // before Ollama chose between templates, the model's TEMPLATE was always the one used
	case show.TemplateSource == "":
		return fmt.Errorf("Ollama %s does not report which chat template it uses; update it to 0.40.7 or later", a.engineVersion)
	default:
		return fmt.Errorf("the engine would chat with the template embedded in the file (%s), not ours: start the engine "+
			"with OLLAMA_GO_TEMPLATE=1 (the isolated installers do)", show.TemplateSource)
	}
}

// smokeTest asks the engine for one token from a just-placed chat model, or one embedding from an embedding model.
func (a *agent) smokeTest(ctx context.Context, engineModel string, embed bool) error {
	if a.engineTag != "ollama" {
		return nil
	}
	body, _ := json.Marshal(map[string]any{"model": engineModel, "prompt": "Hi", "stream": false,
		"options": map[string]any{"num_predict": 1}})
	endpoint := "/api/generate"
	if embed {
		body, _ = json.Marshal(map[string]any{"model": engineModel, "input": "Hi"})
		endpoint = "/api/embed"
	}
	ctx, cancel := context.WithTimeout(ctx, 5*time.Minute)
	defer cancel()
	req, _ := http.NewRequestWithContext(ctx, http.MethodPost, a.engine+endpoint, bytes.NewReader(body))
	resp, err := engineClient(5 * time.Minute).Do(req)
	if err != nil {
		return fmt.Errorf("the engine did not answer the first request: %w", err)
	}
	// An embedding is large: nomic-embed-text-v1.5 answers 768 numbers, about 15 KB (agents before 0.2.12 read 4 KB of
	// it, could not parse the cut answer and removed the model again, 2026-12-14).
	msg, _ := io.ReadAll(io.LimitReader(resp.Body, 4<<20))
	resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return fmt.Errorf("first request %d: %s", resp.StatusCode, strings.TrimSpace(string(msg[:min(len(msg), 2048)])))
	}
	if embed {
		var out struct {
			Embeddings [][]float64 `json:"embeddings"`
		}
		if json.Unmarshal(msg, &out) != nil || len(out.Embeddings) != 1 || len(out.Embeddings[0]) == 0 {
			return errors.New("the engine gave no embedding for the first request")
		}
	}
	return nil
}

// toolSmokeTest offers the just-placed model one tool and expects it to call that tool, read back by the engine as an
// OpenAI tool call. A model announced with tool support that cannot call tools would fail every agent step it is
// sent.
func (a *agent) toolSmokeTest(ctx context.Context, engineModel string, thinkOff bool) error {
	if a.engineTag != "ollama" {
		return nil
	}
	req := map[string]any{"model": engineModel, "max_tokens": 200, "temperature": 0,
		"messages": []map[string]any{{"role": "user", "content": "What is the weather in Lisbon? Use the tool."}},
		"tools": []map[string]any{{"type": "function", "function": map[string]any{"name": "get_weather",
			"description": "Current weather for a city", "parameters": map[string]any{"type": "object",
				"properties": map[string]any{"city": map[string]any{"type": "string"}}, "required": []string{"city"}}}}}}
	if thinkOff {
		req["reasoning_effort"] = "none"
	}
	body, _ := json.Marshal(req)
	ctx, cancel := context.WithTimeout(ctx, 5*time.Minute)
	defer cancel()
	hr, _ := http.NewRequestWithContext(ctx, http.MethodPost, a.engine+"/v1/chat/completions", bytes.NewReader(body))
	hr.Header.Set("Content-Type", "application/json")
	resp, err := engineClient(5 * time.Minute).Do(hr)
	if err != nil {
		return fmt.Errorf("the engine did not answer the tool request: %w", err)
	}
	msg, _ := io.ReadAll(io.LimitReader(resp.Body, 4<<20))
	resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return fmt.Errorf("tool request %d: %s", resp.StatusCode, strings.TrimSpace(string(msg[:min(len(msg), 2048)])))
	}
	var out struct {
		Choices []struct {
			Message struct {
				Content   string `json:"content"`
				ToolCalls []struct {
					Function struct {
						Name      string `json:"name"`
						Arguments string `json:"arguments"`
					} `json:"function"`
				} `json:"tool_calls"`
			} `json:"message"`
		} `json:"choices"`
	}
	if json.Unmarshal(msg, &out) != nil || len(out.Choices) == 0 {
		return errors.New("the engine's answer to the tool request does not parse")
	}
	m := out.Choices[0].Message
	if len(m.ToolCalls) == 0 || m.ToolCalls[0].Function.Name != "get_weather" {
		return fmt.Errorf("no get_weather call came back (content %q)", m.Content[:min(len(m.Content), 200)])
	}
	var args map[string]any
	if json.Unmarshal([]byte(m.ToolCalls[0].Function.Arguments), &args) != nil {
		return fmt.Errorf("the tool call's arguments are not a JSON object: %q", m.ToolCalls[0].Function.Arguments)
	}
	return nil
}

// engineCrash: what Ollama says when the runner process behind a model died.
var engineCrash = regexp.MustCompile(`(?i)runner process (has terminated|no longer running)|runner has unexpectedly stopped|` +
	`exit status [0-9]+|segmentation fault|SIGSEGV|SIGABRT`)

// crashed handles an engine crash while serving a placed model: unplace it and tell the relay, so no buyer meets
// that model on this computer again until it is placed anew.
func (a *agent) crashed(engineModel string, answer []byte) {
	if !engineCrash.Match(answer) {
		return
	}
	a.mu.Lock()
	var hit *placed
	for id, p := range a.placed {
		if p.EngineModel == engineModel || p.Model == engineModel {
			cp := p
			hit = &cp
			delete(a.placed, id)
			break
		}
	}
	a.mu.Unlock()
	if hit == nil {
		return
	}
	log.Printf("the engine crashed serving placed model %s: unplacing it", hit.Model)
	a.dropFromEngine(hit.EngineModel, hit.Engine, hit.Instance)
	_ = os.RemoveAll(hit.Dir)
	a.savePlacements()
	a.report(hit.Placement, "failed", map[string]any{"error": "the engine crashed serving this model; the agent removed it"})
	a.stateNow()
}

// streamBody hides the file from net/http so the upload is plain reads and writes. Given an *os.File, Go sends it with
// sendfile(2), which a macOS sandbox profile refuses whatever it allows ("sendfile: operation not permitted", found on
// the first isolated placement on 2026-12-13).
func streamBody(f *os.File) io.Reader { return struct{ io.Reader }{f} }
