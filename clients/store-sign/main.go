// dynamis-store: the owner's offline signature on models of the DYNAMIS store (stage 3, 2026-12-12).
//
// The store checks and signs every approved model with its own key, which lives on the server. Agents from 0.2.4 also
// need the owner's signature, made here, on the owner's computer, with a key that never leaves it:
//
//	dynamis-store keygen [-backup DIR]   create the model-signing key in ~/.dynamis-model-signing (once)
//	dynamis-store sign                   list models awaiting signature, re-check each against Hugging Face, ask, sign
//	dynamis-store check -document FILE   re-check one store document against Hugging Face; signs nothing
//	dynamis-store revoke -model ID | -key owner-…  [-reason TEXT]   take an owner signature back (see revoke.go)
//
// Before signing, every file of a model is checked against Hugging Face directly from this computer, at the commit the
// manifest names: what the server says about the files is not trusted. Standard library only.
package main

import (
	"bufio"
	"bytes"
	"crypto/ed25519"
	"crypto/rand"
	"crypto/sha256"
	"crypto/x509"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"encoding/pem"
	"errors"
	"flag"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"time"
)

const (
	version          = "0.2.0"
	ownerModelPrefix = "dynamis-owner-model/1\n" // the same in the agent (place.go) and the relay (ownerkey.py)
	keyFile          = "model-signing.key"
	pubFile          = "model-signing.pub"
	backupName       = "dynamis-model-signing.key"
)

var client = &http.Client{Timeout: 60 * time.Second}

func main() {
	if len(os.Args) < 2 {
		usage()
	}
	switch os.Args[1] {
	case "keygen":
		fs := flag.NewFlagSet("keygen", flag.ExitOnError)
		dir := fs.String("dir", defaultDir(), "folder for the key")
		backup := fs.String("backup", "", "also write a copy of the private key into this folder (mode 600)")
		_ = fs.Parse(os.Args[2:])
		die(keygen(*dir, *backup))
	case "sign":
		fs := flag.NewFlagSet("sign", flag.ExitOnError)
		dir := fs.String("dir", defaultDir(), "folder of the key")
		server := fs.String("server", "https://dynamis.modelmarket.dev", "the DYNAMIS relay")
		all := fs.Bool("all", false, "also list models already signed")
		_ = fs.Parse(os.Args[2:])
		die(sign(*dir, strings.TrimRight(*server, "/"), *all))
	case "check":
		fs := flag.NewFlagSet("check", flag.ExitOnError)
		doc := fs.String("document", "", "a store document (JSON) to re-check against Hugging Face")
		_ = fs.Parse(os.Args[2:])
		die(checkFile(*doc))
	case "revoke":
		fs := flag.NewFlagSet("revoke", flag.ExitOnError)
		dir := fs.String("dir", defaultDir(), "folder of the key")
		server := fs.String("server", "https://dynamis.modelmarket.dev", "the DYNAMIS relay")
		model := fs.String("model", "", "revoke this store model's current build")
		digest := fs.String("digest", "", "with -model: revoke this build (sha256:…) instead of the current one")
		key := fs.String("key", "", "revoke every model signed with this owner key (owner-…)")
		reason := fs.String("reason", "", "why, shown to the operator and providers (at most 300 characters)")
		_ = fs.Parse(os.Args[2:])
		die(revoke(*dir, strings.TrimRight(*server, "/"), *model, *digest, *key, *reason))
	case "-version", "version":
		fmt.Println("dynamis-store", version)
	default:
		usage()
	}
}

func usage() {
	fmt.Fprintln(os.Stderr, "usage: dynamis-store keygen [-backup DIR] | sign [-server URL] [-all] | check -document FILE | "+
		"revoke (-model ID [-digest sha256:…] | -key owner-…) [-reason TEXT]")
	os.Exit(2)
}

func die(err error) {
	if err != nil {
		fmt.Fprintln(os.Stderr, "dynamis-store:", err)
		os.Exit(1)
	}
}

func defaultDir() string {
	home, _ := os.UserHomeDir()
	return filepath.Join(home, ".dynamis-model-signing")
}

func keyID(pub ed25519.PublicKey) string {
	sum := sha256.Sum256(pub)
	return "owner-" + hex.EncodeToString(sum[:])[:16]
}

// ── keygen ──

func writeNew(path string, data []byte, mode os.FileMode) error {
	f, err := os.OpenFile(path, os.O_WRONLY|os.O_CREATE|os.O_EXCL, mode)
	if err != nil {
		return err
	}
	if _, err = f.Write(data); err == nil {
		err = f.Sync()
	}
	if cerr := f.Close(); err == nil {
		err = cerr
	}
	if err == nil {
		err = os.Chmod(path, mode)
	}
	return err
}

func keygen(dir, backup string) error {
	if _, err := os.Stat(filepath.Join(dir, keyFile)); err == nil {
		return fmt.Errorf("a key already exists in %s; it is not replaced", dir)
	}
	if backup != "" {
		if _, err := os.Stat(filepath.Join(backup, backupName)); err == nil {
			return fmt.Errorf("%s already holds %s; it is not replaced", backup, backupName)
		}
		if st, err := os.Stat(backup); err != nil || !st.IsDir() {
			return fmt.Errorf("backup folder %s does not exist", backup)
		}
	}
	pub, priv, err := ed25519.GenerateKey(rand.Reader)
	if err != nil {
		return err
	}
	der, err := x509.MarshalPKCS8PrivateKey(priv)
	if err != nil {
		return err
	}
	block := pem.EncodeToMemory(&pem.Block{Type: "PRIVATE KEY", Bytes: der})
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return err
	}
	if err := os.Chmod(dir, 0o700); err != nil {
		return err
	}
	if err := writeNew(filepath.Join(dir, keyFile), block, 0o600); err != nil {
		return err
	}
	pubB64 := base64.StdEncoding.EncodeToString(pub)
	if err := writeNew(filepath.Join(dir, pubFile), []byte(keyID(pub)+" "+pubB64+"\n"), 0o644); err != nil {
		return err
	}
	if backup != "" {
		if err := writeNew(filepath.Join(backup, backupName), block, 0o600); err != nil {
			return fmt.Errorf("the key is in %s, but the backup failed: %w", dir, err)
		}
	}
	fmt.Printf("Model-signing key created in %s (private key: %s, mode 600; never print or share it).\n", dir, keyFile)
	if backup != "" {
		fmt.Printf("Backup copy: %s (mode 600).\n", filepath.Join(backup, backupName))
	}
	fmt.Printf("Public key (safe to share; it gets pinned in the agent and the relay):\n  %s %s\n", keyID(pub), pubB64)
	return nil
}

func loadKey(dir string) (ed25519.PrivateKey, error) {
	path := filepath.Join(dir, keyFile)
	st, err := os.Stat(path)
	if err != nil {
		return nil, fmt.Errorf("no model-signing key in %s (run: dynamis-store keygen)", dir)
	}
	if st.Mode().Perm()&0o077 != 0 {
		return nil, fmt.Errorf("%s is readable by others (mode %o); chmod 600 it first", path, st.Mode().Perm())
	}
	raw, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	block, _ := pem.Decode(raw)
	if block == nil || block.Type != "PRIVATE KEY" {
		return nil, errors.New("the key file is not a PEM private key")
	}
	k, err := x509.ParsePKCS8PrivateKey(block.Bytes)
	if err != nil {
		return nil, err
	}
	priv, ok := k.(ed25519.PrivateKey)
	if !ok {
		return nil, errors.New("the key file is not an Ed25519 key")
	}
	return priv, nil
}

// ── sign ──

type listing struct {
	OwnerKeys []struct {
		KeyID string `json:"keyId"`
	} `json:"ownerKeys"`
	Models []struct {
		ID       string         `json:"id"`
		Status   string         `json:"status"`
		Document map[string]any `json:"document"`
		Policy   map[string]any `json:"policy"`
	} `json:"models"`
}

func credential() (string, error) {
	if v := os.Getenv("DYNAMIS_ADMIN_TOKEN"); v != "" {
		return v, nil
	}
	tty, err := os.OpenFile("/dev/tty", os.O_RDWR, 0)
	if err != nil {
		return "", errors.New("set DYNAMIS_ADMIN_TOKEN or run in a terminal")
	}
	defer tty.Close()
	fmt.Fprint(tty, "Admin password of the relay (the /admin page's; not shown): ")
	off := exec.Command("stty", "-echo")
	off.Stdin = tty
	_ = off.Run()
	line, err := bufio.NewReader(tty).ReadString('\n')
	on := exec.Command("stty", "echo")
	on.Stdin = tty
	_ = on.Run()
	fmt.Fprintln(tty)
	return strings.TrimSpace(line), err
}

// ask is a variable only so that tests can answer it.
var ask = func(question string) bool {
	tty, err := os.OpenFile("/dev/tty", os.O_RDWR, 0)
	if err != nil {
		return false
	}
	defer tty.Close()
	fmt.Fprint(tty, question+" [y/N] ")
	line, _ := bufio.NewReader(tty).ReadString('\n')
	return strings.EqualFold(strings.TrimSpace(line), "y") || strings.EqualFold(strings.TrimSpace(line), "yes")
}

func relay(method, server, path, token string, body any, out any) error {
	var rd io.Reader
	if body != nil {
		b, _ := json.Marshal(body)
		rd = bytes.NewReader(b)
	}
	req, err := http.NewRequest(method, server+path, rd)
	if err != nil {
		return err
	}
	if token != "" {
		req.Header.Set("Authorization", "Bearer "+token)
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("User-Agent", "dynamis-store/"+version)
	resp, err := client.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	data, _ := io.ReadAll(io.LimitReader(resp.Body, 64<<20))
	if resp.StatusCode != 200 {
		return fmt.Errorf("%s %s: %d %s", method, path, resp.StatusCode, strings.TrimSpace(string(data[:min(len(data), 400)])))
	}
	return json.Unmarshal(data, out)
}

func sign(dir, server string, all bool) error {
	priv, err := loadKey(dir)
	if err != nil {
		return err
	}
	pub := priv.Public().(ed25519.PublicKey)
	kid := keyID(pub)
	token, err := credential()
	if err != nil {
		return err
	}
	path := "/v1/operator/store/signatures"
	if all {
		path += "?all=true"
	}
	var l listing
	if err := relay("GET", server, path, token, nil, &l); err != nil {
		return err
	}
	pinned := false
	for _, k := range l.OwnerKeys {
		pinned = pinned || k.KeyID == kid
	}
	if !pinned {
		return fmt.Errorf("the relay does not pin this key (%s) yet: it would refuse the signature", kid)
	}
	if len(l.Models) == 0 {
		fmt.Println("No model is awaiting your signature.")
		return nil
	}
	signedCount := 0
	for _, m := range l.Models {
		fmt.Printf("\n━━ %s (%s)\n", m.ID, m.Status)
		r, err := check(m.Document)
		if r != nil {
			r.print(m.Policy)
		}
		if err != nil {
			fmt.Printf("REFUSED, not signed: %v\n", err)
			continue
		}
		if r.manifest.ID != m.ID {
			fmt.Printf("REFUSED, not signed: the listing says %q, the signed manifest says %q\n", m.ID, r.manifest.ID)
			continue
		}
		if !ask(fmt.Sprintf("Sign %s for placement on providers?", m.ID)) {
			fmt.Println("Skipped.")
			continue
		}
		sig := ed25519.Sign(priv, append([]byte(ownerModelPrefix), r.signed...))
		var out map[string]any
		err = relay("POST", server, "/v1/operator/store/models/"+url.PathEscape(m.ID)+"/owner-signature", token,
			map[string]string{"keyId": kid, "signature": base64.StdEncoding.EncodeToString(sig),
				"contentDigest": r.manifest.ContentDigest}, &out)
		if err != nil {
			fmt.Printf("The relay refused the signature: %v\n", err)
			continue
		}
		signedCount++
		fmt.Printf("Signed: %s is now %v.\n", m.ID, out["status"])
	}
	fmt.Printf("\n%d of %d signed.\n", signedCount, len(l.Models))
	return nil
}

func checkFile(path string) error {
	if path == "" {
		return errors.New("name the store document: -document FILE")
	}
	raw, err := os.ReadFile(path)
	if err != nil {
		return err
	}
	var doc map[string]any
	if err := json.Unmarshal(raw, &doc); err != nil {
		return err
	}
	r, err := check(doc)
	if r != nil {
		r.print(nil)
	}
	if err != nil {
		return fmt.Errorf("would refuse to sign: %w", err)
	}
	fmt.Println("All files match Hugging Face; this document could be signed.")
	return nil
}

func getenv(k string) string { return os.Getenv(k) }
