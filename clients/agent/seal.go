package main

// Sealed requests: HPKE (RFC 9180) base mode, DHKEM(X25519, HKDF-SHA256), HKDF-SHA256, AES-256-GCM — the same
// construction as the relay's seal.py, written with the standard library only so the agent keeps building with Go 1.22.
//
// A sealed request is opened here, on this computer. On an ordinary host that means the owner of this computer can read
// it; the relay cannot. Only in enclave mode (attest.go), where this key never leaves an attested confidential VM, is
// the host's owner kept out as well.

import (
	"bytes"
	"crypto/aes"
	"crypto/cipher"
	"crypto/ecdh"
	"crypto/ed25519"
	"crypto/hmac"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"time"
)

const (
	sealVersion     = "dynamis-seal/1"
	sealSuite       = "x25519-hkdf-sha256-aes256gcm"
	kemX25519       = 0x0020
	kdfHKDFSHA256   = 0x0001
	aeadAES128GCM   = 0x0001
	aeadAES256GCM   = 0x0002
	sealMaxSkew     = 600
	tierVisible     = "provider-visible"
	tierConfidental = "confidential"
)

var (
	requestInfo   = []byte("dynamis-seal/1 request")
	responseLabel = []byte("dynamis-seal/1 response")
)

func cat(parts ...[]byte) []byte { return bytes.Join(parts, nil) }

func hkdfExtract(salt, ikm []byte) []byte {
	if len(salt) == 0 {
		salt = make([]byte, sha256.Size)
	}
	m := hmac.New(sha256.New, salt)
	m.Write(ikm)
	return m.Sum(nil)
}

func hkdfExpand(prk, info []byte, n int) []byte {
	var out, block []byte
	for i := byte(1); len(out) < n; i++ {
		m := hmac.New(sha256.New, prk)
		m.Write(block)
		m.Write(info)
		m.Write([]byte{i})
		block = m.Sum(nil)
		out = append(out, block...)
	}
	return out[:n]
}

func labeledExtract(suite, salt []byte, label string, ikm []byte) []byte {
	return hkdfExtract(salt, cat([]byte("HPKE-v1"), suite, []byte(label), ikm))
}

func labeledExpand(suite, prk []byte, label string, info []byte, n int) []byte {
	return hkdfExpand(prk, cat([]byte{byte(n >> 8), byte(n)}, []byte("HPKE-v1"), suite, []byte(label), info), n)
}

type hpkeContext struct {
	aead     cipher.AEAD
	base     []byte
	exporter []byte
	suite    []byte
	seq      uint64
}

func keySchedule(shared, info []byte, aeadID uint16) (*hpkeContext, error) {
	suite := []byte{'H', 'P', 'K', 'E', 0, kemX25519, 0, kdfHKDFSHA256, byte(aeadID >> 8), byte(aeadID)}
	nk := map[uint16]int{aeadAES128GCM: 16, aeadAES256GCM: 32}[aeadID]
	if nk == 0 {
		return nil, errors.New("unsupported AEAD")
	}
	ctx := cat([]byte{0}, labeledExtract(suite, nil, "psk_id_hash", nil), labeledExtract(suite, nil, "info_hash", info))
	secret := labeledExtract(suite, shared, "secret", nil)
	block, err := aes.NewCipher(labeledExpand(suite, secret, "key", ctx, nk))
	if err != nil {
		return nil, err
	}
	aead, err := cipher.NewGCM(block)
	if err != nil {
		return nil, err
	}
	return &hpkeContext{aead: aead, base: labeledExpand(suite, secret, "base_nonce", ctx, 12),
		exporter: labeledExpand(suite, secret, "exp", ctx, 32), suite: suite}, nil
}

func kemShared(dh, enc, pkR []byte) []byte {
	suite := []byte{'K', 'E', 'M', 0, kemX25519}
	return labeledExpand(suite, labeledExtract(suite, nil, "eae_prk", dh), "shared_secret", cat(enc, pkR), 32)
}

func setupSender(pkR, info []byte, aeadID uint16, skE *ecdh.PrivateKey) ([]byte, *hpkeContext, error) {
	var err error
	if skE == nil {
		if skE, err = ecdh.X25519().GenerateKey(rand.Reader); err != nil {
			return nil, nil, err
		}
	}
	pub, err := ecdh.X25519().NewPublicKey(pkR)
	if err != nil {
		return nil, nil, err
	}
	dh, err := skE.ECDH(pub)
	if err != nil {
		return nil, nil, err
	}
	enc := skE.PublicKey().Bytes()
	ctx, err := keySchedule(kemShared(dh, enc, pkR), info, aeadID)
	return enc, ctx, err
}

func setupReceiver(enc []byte, skR *ecdh.PrivateKey, info []byte, aeadID uint16) (*hpkeContext, error) {
	pub, err := ecdh.X25519().NewPublicKey(enc)
	if err != nil {
		return nil, err
	}
	dh, err := skR.ECDH(pub)
	if err != nil {
		return nil, err
	}
	return keySchedule(kemShared(dh, enc, skR.PublicKey().Bytes()), info, aeadID)
}

func (c *hpkeContext) nonce() []byte {
	n := append([]byte(nil), c.base...)
	var s [8]byte
	binary.BigEndian.PutUint64(s[:], c.seq)
	for i := 0; i < 8; i++ {
		n[4+i] ^= s[i]
	}
	c.seq++
	return n
}

func (c *hpkeContext) Seal(aad, pt []byte) []byte { return c.aead.Seal(nil, c.nonce(), pt, aad) }

func (c *hpkeContext) Open(aad, ct []byte) ([]byte, error) {
	return c.aead.Open(nil, c.nonce(), ct, aad)
}

func (c *hpkeContext) Export(context []byte, n int) []byte {
	return labeledExpand(c.suite, c.exporter, "sec", context, n)
}

// canonicalJSON matches seal.canonical in Python for the values DYNAMIS seals: sorted keys, no spaces, no HTML escaping.
func canonicalJSON(v any) ([]byte, error) {
	var buf bytes.Buffer
	enc := json.NewEncoder(&buf)
	enc.SetEscapeHTML(false)
	if err := enc.Encode(v); err != nil {
		return nil, err
	}
	return bytes.TrimSuffix(buf.Bytes(), []byte("\n")), nil
}

func decodeNumbers(raw []byte, v any) error {
	d := json.NewDecoder(bytes.NewReader(raw))
	d.UseNumber()
	return d.Decode(v)
}

func keyID(pub []byte) string {
	h := sha256.Sum256(pub)
	return hex.EncodeToString(h[:8])
}

// sealKeys holds this agent's X25519 key: on disk next to its tunnel key normally, in memory only in enclave mode.
type sealKeys struct {
	priv *ecdh.PrivateKey
	tier string
	mu   sync.Mutex
	seen map[string]time.Time // request ids already opened: a replayed envelope is refused
}

func loadSealKey(dir string, ephemeral bool) (*sealKeys, error) {
	k := &sealKeys{tier: tierVisible, seen: map[string]time.Time{}}
	if ephemeral {
		priv, err := ecdh.X25519().GenerateKey(rand.Reader)
		k.priv, k.tier = priv, tierConfidental
		return k, err
	}
	p := filepath.Join(dir, "seal-key")
	if b, err := os.ReadFile(p); err == nil {
		raw, err := base64.StdEncoding.DecodeString(strings.TrimSpace(string(b)))
		if err != nil {
			return nil, fmt.Errorf("%s is not a key this agent wrote", p)
		}
		k.priv, err = ecdh.X25519().NewPrivateKey(raw)
		return k, err
	}
	priv, err := ecdh.X25519().GenerateKey(rand.Reader)
	if err != nil {
		return nil, err
	}
	k.priv = priv
	return k, os.WriteFile(p, []byte(base64.StdEncoding.EncodeToString(priv.Bytes())), 0o600)
}

func (k *sealKeys) public() []byte { return k.priv.PublicKey().Bytes() }

// announce is the state field the relay checks against this provider's tunnel key.
func (k *sealKeys) announce(id string, tunnel ed25519.PrivateKey) map[string]any {
	pub := base64.StdEncoding.EncodeToString(k.public())
	kid := keyID(k.public())
	msg := fmt.Sprintf("dynamis-seal-key/1|%s|%s|%s|%s", id, kid, pub, k.tier)
	return map[string]any{"kid": kid, "publicKey": pub, "tier": k.tier,
		"proof": base64.StdEncoding.EncodeToString(ed25519.Sign(tunnel, []byte(msg)))}
}

type sealedEnvelope struct {
	V     string         `json:"v"`
	Suite string         `json:"suite"`
	Kid   string         `json:"kid"`
	Enc   string         `json:"enc"`
	AAD   map[string]any `json:"aad"`
	CT    string         `json:"ct"`
}

// open checks and decrypts one sealed request; it returns the routing facts, the body and the key for the answer.
func (k *sealKeys) open(raw []byte, provider string, now time.Time) (map[string]any, []byte, []byte, error) {
	var env sealedEnvelope
	if err := decodeNumbers(raw, &env); err != nil {
		return nil, nil, nil, errors.New("not a sealed request")
	}
	if env.V != sealVersion || env.Suite != sealSuite {
		return nil, nil, nil, errors.New("unsupported envelope")
	}
	if env.Kid != keyID(k.public()) {
		return nil, nil, nil, errors.New("sealed to another key")
	}
	if p, _ := env.AAD["provider"].(string); p != provider {
		return nil, nil, nil, errors.New("sealed for another provider")
	}
	tsNum, _ := env.AAD["ts"].(json.Number)
	ts, err := tsNum.Int64()
	if err != nil || now.Unix()-ts > sealMaxSkew || ts-now.Unix() > sealMaxSkew {
		return nil, nil, nil, errors.New("sealed request is stale")
	}
	rid, _ := env.AAD["rid"].(string)
	if rid == "" || len(rid) > 64 {
		return nil, nil, nil, errors.New("sealed request without an id")
	}
	enc, err1 := base64.StdEncoding.DecodeString(env.Enc)
	ct, err2 := base64.StdEncoding.DecodeString(env.CT)
	aad, err3 := canonicalJSON(env.AAD)
	if err1 != nil || err2 != nil || err3 != nil || len(enc) != 32 {
		return nil, nil, nil, errors.New("malformed envelope")
	}
	ctx, err := setupReceiver(enc, k.priv, requestInfo, aeadAES256GCM)
	if err != nil {
		return nil, nil, nil, err
	}
	body, err := ctx.Open(aad, ct)
	if err != nil {
		return nil, nil, nil, errors.New("the envelope does not open: wrong key or changed in transit")
	}
	var b struct {
		Model any `json:"model"`
	}
	if json.Unmarshal(body, &b) != nil || fmt.Sprint(b.Model) != fmt.Sprint(env.AAD["model"]) {
		return nil, nil, nil, errors.New("the model in clear does not match the sealed body")
	}
	k.mu.Lock()
	defer k.mu.Unlock()
	for id, at := range k.seen {
		if now.Sub(at) > 2*sealMaxSkew*time.Second {
			delete(k.seen, id)
		}
	}
	if _, dup := k.seen[rid]; dup {
		return nil, nil, nil, errors.New("this sealed request was already served")
	}
	k.seen[rid] = now
	return env.AAD, body, ctx.Export(responseLabel, 32), nil
}

func sealAnswer(key []byte, aad map[string]any, status int, body []byte) ([]byte, error) {
	withStatus := map[string]any{"status": status}
	for k, v := range aad {
		withStatus[k] = v
	}
	ad, err := canonicalJSON(withStatus)
	if err != nil {
		return nil, err
	}
	block, err := aes.NewCipher(key)
	if err != nil {
		return nil, err
	}
	gcm, err := cipher.NewGCM(block)
	if err != nil {
		return nil, err
	}
	nonce := make([]byte, 12)
	if _, err := rand.Read(nonce); err != nil {
		return nil, err
	}
	return json.Marshal(map[string]any{"v": sealVersion, "status": status, "nonce": base64.StdEncoding.EncodeToString(nonce),
		"ct": base64.StdEncoding.EncodeToString(gcm.Seal(nil, nonce, body, ad))})
}

// openFrom opens a one-shot HPKE message to this key (a model key the store released to this enclave).
func (k *sealKeys) openFrom(info []byte, encB64, ctB64 string) ([]byte, error) {
	enc, err1 := base64.StdEncoding.DecodeString(encB64)
	ct, err2 := base64.StdEncoding.DecodeString(ctB64)
	if err1 != nil || err2 != nil {
		return nil, errors.New("malformed sealed key")
	}
	ctx, err := setupReceiver(enc, k.priv, info, aeadAES256GCM)
	if err != nil {
		return nil, err
	}
	return ctx.Open(nil, ct)
}
