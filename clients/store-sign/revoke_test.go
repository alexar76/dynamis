package main

import (
	"crypto/ed25519"
	"encoding/base64"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"strings"
	"testing"
)

func TestRevokeSignsAGrowingListWithTheOfflineKey(t *testing.T) {
	dir := filepath.Join(t.TempDir(), "key")
	if err := keygen(dir, ""); err != nil {
		t.Fatal(err)
	}
	priv, _ := loadKey(dir)
	pub := priv.Public().(ed25519.PublicKey)
	doc := document(nil)
	digest := doc["manifest"].(map[string]any)["contentDigest"].(string)
	var current map[string]string
	posts := 0
	relaySrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch {
		case r.URL.Path == "/v1/owner/revocations": // public
			json.NewEncoder(w).Encode(map[string]any{"document": current, "ownerKeys": []map[string]any{
				{"keyId": keyID(pub), "publicKey": base64.StdEncoding.EncodeToString(pub)}}})
		case r.Header.Get("Authorization") != "Bearer test-admin":
			w.WriteHeader(401)
		case r.URL.Path == "/v1/operator/store/signatures":
			json.NewEncoder(w).Encode(map[string]any{"models": []map[string]any{{"id": "m-q4", "status": "signed", "document": doc}}})
		case r.URL.Path == "/v1/operator/revocations":
			posts++
			json.NewDecoder(r.Body).Decode(&current)
			json.NewEncoder(w).Encode(map[string]any{"serial": posts, "removedPlacements": []string{"pl-1"}, "sentToProviders": 2})
		}
	}))
	defer relaySrv.Close()
	t.Setenv("DYNAMIS_ADMIN_TOKEN", "test-admin")
	saved := ask
	t.Cleanup(func() { ask = saved })
	ask = func(string) bool { return false }
	if err := revoke(dir, relaySrv.URL, "m-q4", "", "", "bad build"); err != nil || posts != 0 {
		t.Fatalf("revoked without a yes: %v", err)
	}
	ask = func(string) bool { return true }
	if err := revoke(dir, relaySrv.URL, "m-q4", "", "", "bad build"); err != nil || posts != 1 {
		t.Fatalf("not revoked after a yes: %v", err)
	}
	read := func() revocationList {
		signed, _ := base64.StdEncoding.DecodeString(current["signed"])
		sig, _ := base64.StdEncoding.DecodeString(current["signature"])
		if current["keyId"] != keyID(pub) || !ed25519.Verify(pub, append([]byte(ownerRevocationPrefix), signed...), sig) {
			t.Fatalf("list not signed with the owner's revocation prefix: %v", current)
		}
		var l revocationList
		json.Unmarshal(signed, &l)
		return l
	}
	if l := read(); l.Serial != 1 || len(l.Entries) != 1 || l.Entries[0]["contentDigest"] != digest || l.Entries[0]["model"] != "m-q4" {
		t.Fatalf("first list %+v", l)
	}
	// The same build again: nothing new is signed.
	if err := revoke(dir, relaySrv.URL, "m-q4", "", "", ""); err != nil || posts != 1 {
		t.Fatalf("a repeated revocation was sent: %v", err)
	}
	// A key revocation builds on the list: serial 2, both entries.
	if err := revoke(dir, relaySrv.URL, "", "", "owner-0123456789abcdef", "key lost"); err != nil || posts != 2 {
		t.Fatal(err)
	}
	if l := read(); l.Serial != 2 || len(l.Entries) != 2 || l.Entries[1]["keyId"] != "owner-0123456789abcdef" {
		t.Fatalf("second list %+v", l)
	}
	// A current list that does not verify is not built on.
	current["signature"] = base64.StdEncoding.EncodeToString(make([]byte, 64))
	if err := revoke(dir, relaySrv.URL, "", "", "owner-fedcba9876543210", ""); err == nil || !strings.Contains(err.Error(), "does not verify") {
		t.Fatalf("built on a forged list: %v", err)
	}
	if err := revoke(dir, relaySrv.URL, "m-q4", "", "owner-0123456789abcdef", ""); err == nil {
		t.Fatal("a model and a key at once were accepted")
	}
}
