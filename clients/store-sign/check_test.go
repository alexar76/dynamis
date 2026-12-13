package main

import (
	"crypto/ed25519"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

const commit = "9217f5db79a29953eb74d5343926648285ec7e67"

var (
	weightsSHA = strings.Repeat("ab", 32)
	licence    = []byte("Apache License 2.0 text")
)

func hexSum(b []byte) string { s := sha256.Sum256(b); return hex.EncodeToString(s[:]) }

// fakeHF serves the model API and the small LICENSE file, as Hugging Face does.
func fakeHF(t *testing.T, lfsSHA string, licenceBody []byte, cardLicence string) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch {
		case r.URL.Path == "/api/models/Qwen/Test-GGUF/revision/"+commit:
			json.NewEncoder(w).Encode(map[string]any{"sha": commit, "cardData": map[string]any{"license": cardLicence},
				"siblings": []map[string]any{
					{"rfilename": "m-q4.gguf", "size": 1000, "lfs": map[string]any{"sha256": lfsSHA, "size": 1000}},
					{"rfilename": "LICENSE", "size": len(licence)},
				}})
		case r.URL.Path == "/Qwen/Test-GGUF/resolve/"+commit+"/LICENSE":
			w.Write(licenceBody)
		default:
			w.WriteHeader(404)
		}
	}))
	t.Cleanup(srv.Close)
	saved := hfBase
	hfBase = srv.URL
	t.Cleanup(func() { hfBase = saved })
}

func document(mutate func(map[string]any)) map[string]any {
	files := []map[string]any{
		{"path": "m-q4.gguf", "size": 1000, "sha256": weightsSHA, "checked": "hf-lfs-sha256",
			"structure": map[string]any{"ok": true, "templateFamily": "chatml"}},
		{"path": "LICENSE", "size": len(licence), "sha256": hexSum(licence), "checked": "hf-git-blob-sha1"},
	}
	content := []map[string]any{}
	for _, f := range files {
		content = append(content, map[string]any{"path": f["path"], "sha256": f["sha256"], "size": f["size"]})
	}
	m := map[string]any{"schema": "dynamis-model/1", "id": "m-q4", "format": "gguf", "size": 1000 + len(licence),
		"contentDigest": "sha256:" + hexSum(canonical(map[string]any{"files": content})), "chatTemplate": "chatml",
		"source":  map[string]any{"type": "huggingface", "repo": "Qwen/Test-GGUF", "revision": "main", "commit": commit},
		"license": map[string]any{"id": "apache-2.0"}, "files": files, "encrypted": nil}
	if mutate != nil {
		mutate(m)
	}
	return map[string]any{"manifest": m, "signed": base64.StdEncoding.EncodeToString(canonical(m)), "signature": "x"}
}

func TestEveryFileIsCheckedAgainstHuggingFaceBeforeSigning(t *testing.T) {
	fakeHF(t, weightsSHA, licence, "apache-2.0")
	if _, err := check(document(nil)); err != nil {
		t.Fatalf("a matching model was refused: %v", err)
	}
	cases := map[string]map[string]any{
		"wrong LFS hash": document(func(m map[string]any) {
			f := m["files"].([]map[string]any)
			f[0]["sha256"] = strings.Repeat("cd", 32)
			c := []map[string]any{{"path": f[0]["path"], "sha256": f[0]["sha256"], "size": f[0]["size"]},
				{"path": f[1]["path"], "sha256": f[1]["sha256"], "size": f[1]["size"]}}
			m["contentDigest"] = "sha256:" + hexSum(canonical(map[string]any{"files": c}))
		}),
		"file missing on HF": document(func(m map[string]any) {
			f := m["files"].([]map[string]any)
			f[1]["path"] = "NOTICE"
			c := []map[string]any{{"path": f[0]["path"], "sha256": f[0]["sha256"], "size": f[0]["size"]},
				{"path": "NOTICE", "sha256": f[1]["sha256"], "size": f[1]["size"]}}
			m["contentDigest"] = "sha256:" + hexSum(canonical(map[string]any{"files": c}))
		}),
		"digest does not match":     document(func(m map[string]any) { m["contentDigest"] = "sha256:" + strings.Repeat("0", 64) }),
		"short commit":              document(func(m map[string]any) { m["source"].(map[string]any)["commit"] = "main" }),
		"other licence":             document(func(m map[string]any) { m["license"] = map[string]any{"id": "mit"} }),
		"no template family":        document(func(m map[string]any) { delete(m, "chatTemplate") }),
		"embedding with a template": document(func(m map[string]any) { m["kind"] = "embed" }),
		"unknown kind":              document(func(m map[string]any) { m["kind"] = "rerank" }),
		"no structure check": document(func(m map[string]any) {
			delete(m["files"].([]map[string]any)[0], "structure")
		}),
	}
	for name, doc := range cases {
		if _, err := check(doc); err == nil {
			t.Errorf("%s: would have signed", name)
		}
	}
	// An embedding model has no chat template and is signed without one.
	if r, err := check(document(func(m map[string]any) { m["kind"] = "embed"; delete(m, "chatTemplate") })); err != nil || r.manifest.Kind != "embed" {
		t.Fatalf("an embedding model without a template was refused: %v", err)
	}
	// The relay's "manifest" copy is ignored: only the signed bytes count.
	doc := document(nil)
	doc["manifest"] = map[string]any{"id": "something-else"}
	if r, err := check(doc); err != nil || r.manifest.ID != "m-q4" {
		t.Fatalf("checked the unsigned copy: %v", err)
	}
	fakeHF(t, weightsSHA, []byte("a different licence"), "apache-2.0") // a small file changed on HF
	if _, err := check(document(nil)); err == nil {
		t.Fatal("a small file that differs from Hugging Face was accepted")
	}
}

func TestKeygenWritesAPrivateKeyAndABackupOnlyOnce(t *testing.T) {
	dir, backup := filepath.Join(t.TempDir(), "keys"), t.TempDir()
	if err := keygen(dir, backup); err != nil {
		t.Fatal(err)
	}
	for _, p := range []string{filepath.Join(dir, keyFile), filepath.Join(backup, backupName)} {
		st, err := os.Stat(p)
		if err != nil || st.Mode().Perm() != 0o600 {
			t.Fatalf("%s: %v %v", p, err, st)
		}
	}
	if st, _ := os.Stat(dir); st.Mode().Perm() != 0o700 {
		t.Fatalf("key folder mode %o", st.Mode().Perm())
	}
	a, _ := os.ReadFile(filepath.Join(dir, keyFile))
	b, _ := os.ReadFile(filepath.Join(backup, backupName))
	if string(a) != string(b) {
		t.Fatal("the backup differs from the key")
	}
	priv, err := loadKey(dir)
	if err != nil {
		t.Fatal(err)
	}
	pub, _ := os.ReadFile(filepath.Join(dir, pubFile))
	want := keyID(priv.Public().(ed25519.PublicKey)) + " " + base64.StdEncoding.EncodeToString(priv.Public().(ed25519.PublicKey))
	if strings.TrimSpace(string(pub)) != want {
		t.Fatalf("public file %q", pub)
	}
	if keygen(dir, "") == nil {
		t.Fatal("an existing key was replaced")
	}
	os.Chmod(filepath.Join(dir, keyFile), 0o644)
	if _, err := loadKey(dir); err == nil {
		t.Fatal("a key readable by others was used")
	}
}

func TestSignUploadsTheOwnersSignatureOverTheSignedBytes(t *testing.T) {
	fakeHF(t, weightsSHA, licence, "apache-2.0")
	dir := filepath.Join(t.TempDir(), "keys")
	if err := keygen(dir, ""); err != nil {
		t.Fatal(err)
	}
	priv, _ := loadKey(dir)
	pub := priv.Public().(ed25519.PublicKey)
	doc := document(nil)
	var got map[string]string
	relaySrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer test-admin" {
			w.WriteHeader(401)
			return
		}
		if r.Method == "GET" {
			json.NewEncoder(w).Encode(map[string]any{"ownerKeys": []map[string]any{{"keyId": keyID(pub)}},
				"models": []map[string]any{{"id": "m-q4", "status": "awaiting-signature", "document": doc}}})
			return
		}
		json.NewDecoder(r.Body).Decode(&got)
		json.NewEncoder(w).Encode(map[string]any{"status": "signed"})
	}))
	defer relaySrv.Close()
	t.Setenv("DYNAMIS_ADMIN_TOKEN", "test-admin")
	saved := ask
	t.Cleanup(func() { ask = saved })
	ask = func(string) bool { return false }
	if err := sign(dir, relaySrv.URL, false); err != nil || got != nil {
		t.Fatalf("signed without a yes: %v %v", err, got)
	}
	ask = func(string) bool { return true }
	if err := sign(dir, relaySrv.URL, false); err != nil || got == nil {
		t.Fatalf("not signed after a yes: %v", err)
	}
	signed, _ := base64.StdEncoding.DecodeString(doc["signed"].(string))
	sig, _ := base64.StdEncoding.DecodeString(got["signature"])
	if got["keyId"] != keyID(pub) || got["contentDigest"] != doc["manifest"].(map[string]any)["contentDigest"] ||
		!ed25519.Verify(pub, append([]byte(ownerModelPrefix), signed...), sig) || ed25519.Verify(pub, signed, sig) {
		t.Fatalf("uploaded %v", got)
	}
	// A key the relay does not pin is refused before anything is asked.
	other := filepath.Join(t.TempDir(), "other")
	keygen(other, "")
	got = nil
	if err := sign(other, relaySrv.URL, false); err == nil || got != nil {
		t.Fatal("signed with a key the relay does not pin")
	}
}
