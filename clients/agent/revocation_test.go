package main

import (
	"context"
	"crypto/ed25519"
	"crypto/rand"
	"encoding/base64"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"testing"
	"time"

	"bytes"
)

func signedRevocations(t *testing.T, key ed25519.PrivateKey, serial int, entries ...map[string]any) []byte {
	t.Helper()
	signed, _ := json.Marshal(map[string]any{"schema": "dynamis-owner-revocations/1", "serial": serial, "issuedAt": 1,
		"entries": entries})
	frame, _ := json.Marshal(map[string]any{"type": "revocations", "document": map[string]any{
		"signed": base64.StdEncoding.EncodeToString(signed), "keyId": ownerKeyID(key.Public().(ed25519.PublicKey)),
		"signature": base64.StdEncoding.EncodeToString(ed25519.Sign(key, append([]byte(ownerRevocationPrefix), signed...)))}})
	return frame
}

func TestTheOwnersRevocationDropsAPlacedModelAndRefusesItAgain(t *testing.T) {
	pub, priv, _ := ed25519.GenerateKey(rand.Reader)
	weights := bytes.Repeat([]byte("GGUF-weights-"), 5000)
	store := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		http.ServeContent(w, r, "x", time.Time{}, bytes.NewReader(weights))
	}))
	defer store.Close()
	ollama := &fakeOllama{blobs: map[string][]byte{}}
	engine := httptest.NewServer(ollama)
	defer engine.Close()
	base := store.URL + "/store"
	a := placementAgent(t, base, engine.URL, pub, true)
	doc := signedManifest(t, priv, weights, nil)
	place := func() {
		raw, _ := json.Marshal(placeFrame{Placement: "pl-1", Document: doc, Token: "t", StoreBase: base})
		a.place(context.Background(), raw)
	}
	place()
	p, ok := a.placed["tiny-q4"]
	if !ok || p.OwnerKeyID != ownerKeyID(testOwnerPub) {
		t.Fatalf("placement without its owner key: %+v", a.placed)
	}

	// A list signed with another key changes nothing.
	_, stranger, _ := ed25519.GenerateKey(rand.Reader)
	a.onRevocations(signedRevocations(t, stranger, 1, map[string]any{"contentDigest": p.ContentDigest}))
	if _, ok := a.placed["tiny-q4"]; !ok {
		t.Fatal("a stranger's list removed a model")
	}

	a.onRevocations(signedRevocations(t, testOwner, 1, map[string]any{"contentDigest": p.ContentDigest, "reason": "bad build"}))
	if _, ok := a.placed["tiny-q4"]; ok || len(ollama.deleted) == 0 {
		t.Fatal("the revoked model is still placed or still in the engine")
	}
	if _, err := os.Stat(p.Dir); err == nil {
		t.Fatal("the revoked model's files were kept")
	}
	place()
	if _, ok := a.placed["tiny-q4"]; ok {
		t.Fatal("a revoked build was placed again")
	}

	// A later list without the entry does not take it back: the agent keeps every entry it has seen.
	a.onRevocations(signedRevocations(t, testOwner, 2))
	if reason := revokedReason(p.ContentDigest, ""); reason != "bad build" {
		t.Fatalf("a revocation was forgotten: %q", reason)
	}

	// Revoking the owner key drops models signed by it, and models placed before the key was recorded.
	a.placed["old"] = placed{Placement: "pl-old", Model: "old", EngineModel: "old:latest", Engine: "ollama",
		ContentDigest: "sha256:" + strings.Repeat("1", 64), Dir: t.TempDir()}
	a.onRevocations(signedRevocations(t, testOwner, 3, map[string]any{"keyId": ownerKeyID(testOwnerPub)}))
	if _, ok := a.placed["old"]; ok {
		t.Fatal("a model of the revoked key stayed")
	}
}
