package main

// Enclave mode (`-enclave`): this agent runs inside a confidential VM (AMD SEV-SNP) whose GPU is in NVIDIA
// confidential-computing mode. Its seal key exists only in the VM's encrypted memory. For each nonce the relay sends,
// the agent asks the CPU for a report whose report_data binds the nonce, the seal key and the models it holds (Linux
// configfs-tsm, /sys/kernel/config/tsm/report), and asks the GPU helper for NVIDIA evidence with the matching nonce.
// The relay's key broker verifies both and certifies the key; until then the provider counts as provider-visible.
//
// What this mode does not do: make an ordinary computer confidential. Without SEV-SNP the report cannot be produced,
// and the relay refuses evidence that does not chain to AMD's root and a published image measurement.

import (
	"bytes"
	"context"
	"crypto/aes"
	"crypto/cipher"
	"crypto/rand"
	"crypto/sha256"
	"crypto/sha512"
	"encoding/base64"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"sort"
	"strings"
	"time"
)

func attestBinding(nonce, pub []byte, models []string) []byte {
	sorted := append([]string{}, models...)
	sort.Strings(sorted)
	list, _ := canonicalJSON(sorted)
	h := sha512.Sum512(cat([]byte("dynamis-attest/1|"), nonce, pub, list))
	return h[:]
}

var tsmReportFn = tsmReport

// tsmReport asks the kernel's configfs-tsm interface for a confidential-computing report over reportData.
func tsmReport(root string, reportData []byte) (provider string, outblob, auxblob []byte, err error) {
	name := make([]byte, 6)
	_, _ = rand.Read(name)
	dir := filepath.Join(root, "dynamis-"+hex.EncodeToString(name))
	if err = os.Mkdir(dir, 0o700); err != nil {
		return "", nil, nil, fmt.Errorf("no confidential-computing report interface at %s: %w", root, err)
	}
	defer os.Remove(dir)
	if err = os.WriteFile(filepath.Join(dir, "inblob"), reportData, 0o600); err != nil {
		return "", nil, nil, err
	}
	if outblob, err = os.ReadFile(filepath.Join(dir, "outblob")); err != nil {
		return "", nil, nil, err
	}
	p, _ := os.ReadFile(filepath.Join(dir, "provider"))
	auxblob, _ = os.ReadFile(filepath.Join(dir, "auxblob"))
	return strings.TrimSpace(string(p)), outblob, auxblob, nil
}

// evidence collects the CPU report and the GPU evidence for one nonce.
func (a *agent) evidence(ctx context.Context, nonce []byte) (map[string]any, error) {
	models := a.placedDigests()
	pub := a.seal.public()
	bind := attestBinding(nonce, pub, models)
	root := a.cfg.TsmPath
	if root == "" {
		root = "/sys/kernel/config/tsm/report"
	}
	provider, report, aux, err := tsmReportFn(root, bind)
	if err != nil {
		return nil, err
	}
	cpu := map[string]any{"report": base64.StdEncoding.EncodeToString(report)}
	switch provider {
	case "sev_guest":
		cpu["type"] = "sev-snp"
		if len(aux) > 0 {
			cpu["auxblob"] = base64.StdEncoding.EncodeToString(aux)
		}
	case "tdx_guest":
		cpu["type"] = "tdx"
	default:
		return nil, fmt.Errorf("unknown report provider %q", provider)
	}
	ev := map[string]any{"publicKey": base64.StdEncoding.EncodeToString(pub), "models": models, "cpu": cpu, "gpu": nil}
	if a.cfg.GpuEvidenceCommand != "" {
		gn := sha256.Sum256(bind)
		args := strings.Fields(a.cfg.GpuEvidenceCommand)
		cctx, cancel := context.WithTimeout(ctx, 90*time.Second)
		defer cancel()
		out, err := exec.CommandContext(cctx, args[0], append(args[1:], hex.EncodeToString(gn[:]))...).Output()
		if err != nil {
			return nil, fmt.Errorf("GPU evidence helper: %w", err)
		}
		var gpu map[string]any
		if err := json.Unmarshal(out, &gpu); err != nil {
			return nil, errors.New("GPU evidence helper did not print a JSON object")
		}
		ev["gpu"] = gpu
	}
	return ev, nil
}

func (a *agent) placedDigests() []string {
	a.mu.Lock()
	defer a.mu.Unlock()
	out := []string{}
	for _, p := range a.placed {
		out = append(out, p.ContentDigest)
	}
	sort.Strings(out)
	return out
}

// attest answers one nonce. Outside enclave mode it does nothing: the provider stays provider-visible.
func (a *agent) attest(nonce []byte) {
	if !a.cfg.Enclave || len(nonce) == 0 {
		return
	}
	ev, err := a.evidence(context.Background(), nonce)
	if err != nil {
		log.Printf("attestation: %v (this provider stays provider-visible)", err)
		return
	}
	_ = a.send(frame{"type": "attest", "evidence": ev})
}

// onAttested keeps the certificate (or logs the refusal) and the next nonce.
func (a *agent) onAttested(raw []byte) {
	var r struct {
		Certificate map[string]any `json:"certificate"`
		Error       string         `json:"error"`
		Nonce       string         `json:"nonce"`
	}
	if json.Unmarshal(raw, &r) != nil {
		return
	}
	next, _ := base64.StdEncoding.DecodeString(r.Nonce)
	a.mu.Lock()
	a.cert, a.nextNonce = r.Certificate, next
	a.mu.Unlock()
	if r.Error != "" {
		log.Printf("the key broker refused this enclave: %s", r.Error)
	} else if r.Certificate != nil {
		log.Printf("attested: prompts sealed to this enclave's key are unreadable to the host")
	}
}

// reattest proves the new model list after a placement change, with the nonce the broker sent last.
func (a *agent) reattest() {
	a.mu.Lock()
	nonce := a.nextNonce
	a.nextNonce = nil
	a.mu.Unlock()
	go a.attest(nonce)
}

// modelKey asks the store for an encrypted model's key with this enclave's certificate; it arrives sealed to our key.
func (a *agent) modelKey(ctx context.Context, f placeFrame, m *storeManifest) ([]byte, error) {
	a.mu.Lock()
	cert := a.cert
	a.mu.Unlock()
	if !a.cfg.Enclave || cert == nil {
		return nil, errors.New("encrypted models are released only to an attested enclave, and this host is not one")
	}
	body, _ := json.Marshal(map[string]any{"certificate": cert})
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, strings.TrimRight(f.StoreBase, "/")+"/v1/models/"+m.ID+"/key", bytes.NewReader(body))
	if err != nil {
		return nil, err
	}
	req.Header.Set("Authorization", "Bearer "+f.Token)
	req.Header.Set("Content-Type", "application/json")
	resp, err := storeHTTP.Do(req)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	var out struct {
		Sealed struct{ Enc, CT string } `json:"sealed"`
	}
	if resp.StatusCode != http.StatusOK || json.NewDecoder(io.LimitReader(resp.Body, 1<<16)).Decode(&out) != nil {
		return nil, fmt.Errorf("the store refused the model key (%d)", resp.StatusCode)
	}
	return a.seal.openFrom(append([]byte("dynamis-model-key/1 "), m.ID...), out.Sealed.Enc, out.Sealed.CT)
}

// decryptChunked reverses the store's DSEAL1 format (store.py _encrypt_file): every chunk authenticated with its index
// and whether it is the last, so a truncated or reordered file never decrypts.
func decryptChunked(src, dst string, key []byte, label string) error {
	in, err := os.Open(src)
	if err != nil {
		return err
	}
	defer in.Close()
	head := make([]byte, 20)
	if _, err := io.ReadFull(in, head); err != nil || !bytes.Equal(head[:8], []byte("DSEAL1\x00\x00")) {
		return errors.New("not a DYNAMIS sealed file")
	}
	chunk := int(binary.BigEndian.Uint32(head[8:12]))
	if chunk <= 0 || chunk > 64<<20 {
		return errors.New("invalid chunk size")
	}
	prefix := head[12:20]
	block, err := aes.NewCipher(key)
	if err != nil {
		return err
	}
	gcm, err := cipher.NewGCM(block)
	if err != nil {
		return err
	}
	out, err := os.OpenFile(dst, os.O_CREATE|os.O_TRUNC|os.O_WRONLY, 0o600)
	if err != nil {
		return err
	}
	defer out.Close()
	read := func() ([]byte, error) {
		b := make([]byte, chunk+16)
		n, err := io.ReadFull(in, b)
		if err == io.ErrUnexpectedEOF || err == io.EOF {
			return b[:n], nil
		}
		return b[:n], err
	}
	cur, err := read()
	if err != nil {
		return err
	}
	for n := uint32(0); len(cur) > 0; n++ {
		next, err := read()
		if err != nil {
			return err
		}
		last := 0
		if len(next) == 0 {
			last = 1
		}
		nonce := cat(prefix, binary.BigEndian.AppendUint32(nil, n))
		pt, err := gcm.Open(nil, nonce, cur, []byte(fmt.Sprintf("%s|%d|%d", label, n, last)))
		if err != nil {
			return errors.New("the sealed file does not decrypt: changed, truncated or another key")
		}
		if _, err := out.Write(pt); err != nil {
			return err
		}
		cur = next
	}
	return nil
}
