package main

import (
	"bytes"
	"crypto/aes"
	"crypto/cipher"
	"crypto/ecdh"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"os"
	"testing"
	"time"
)

func unhex(s string) []byte {
	b, err := hex.DecodeString(s)
	if err != nil {
		panic(err)
	}
	return b
}

// RFC 9180 A.1.1: DHKEM(X25519, HKDF-SHA256), HKDF-SHA256, AES-128-GCM, base mode.
func TestHPKEMatchesRFC9180(t *testing.T) {
	skE, _ := ecdh.X25519().NewPrivateKey(unhex("52c4a758a802cd8b936eceea314432798d5baf2d7e9235dc084ab1b9cfa2f736"))
	info := unhex("4f6465206f6e2061204772656369616e2055726e")
	pt := unhex("4265617574792069732074727574682c20747275746820626561757479")
	enc, ctx, err := setupSender(unhex("3948cfe0ad1ddb695d780e59077195da6c56506b027329794ab02bca80815c4d"), info, aeadAES128GCM, skE)
	if err != nil {
		t.Fatal(err)
	}
	if hex.EncodeToString(enc) != "37fda3567bdbd628e88668c3c8d7e97d1d1253b6d4ea6d44c150f741f1bf4431" {
		t.Fatal("enc differs from the RFC")
	}
	ct0 := ctx.Seal(unhex("436f756e742d30"), pt)
	if hex.EncodeToString(ct0) != "f938558b5d72f1a23810b4be2ab4f84331acc02fc97babc53a52ae8218a355a96d8770ac83d07bea87e13c512a" {
		t.Fatal("seq 0 ciphertext differs from the RFC")
	}
	if hex.EncodeToString(ctx.Seal(unhex("436f756e742d31"), pt)) != "af2d7e9ac9ae7e270f46ba1f975be53c09f8d875bdc8535458c2494e8a6eab251c03d0c22a56b8ca42c2063b84" {
		t.Fatal("seq 1 ciphertext differs from the RFC")
	}
	if hex.EncodeToString(ctx.Export(unhex("54657374436f6e74657874"), 32)) != "e9e43065102c3836401bed8c3c3c75ae46be1639869391d62c61f1ec7af54931" {
		t.Fatal("exported value differs from the RFC")
	}
	skR, _ := ecdh.X25519().NewPrivateKey(unhex("4612c550263fc8ad58375df3f557aac531d26850903e55a9f23f21d8534e8ac8"))
	rx, _ := setupReceiver(enc, skR, info, aeadAES128GCM)
	if got, err := rx.Open(unhex("436f756e742d30"), ct0); err != nil || !bytes.Equal(got, pt) {
		t.Fatal("receiver did not open the RFC ciphertext")
	}
}

// The relay's Python seals, this agent opens: testdata/sealed-vector.json was written by seal.py.
func TestOpensWhatPythonSealedAndAnswersSoPythonCanRead(t *testing.T) {
	raw, err := os.ReadFile("testdata/sealed-vector.json")
	if err != nil {
		t.Fatal(err)
	}
	var v struct {
		PrivateKey, Provider, ResponseKey string
		Now                               int64
		Envelope                          json.RawMessage
		Body                              map[string]any
	}
	if err := json.Unmarshal(raw, &v); err != nil {
		t.Fatal(err)
	}
	priv, _ := base64.StdEncoding.DecodeString(v.PrivateKey)
	sk, _ := ecdh.X25519().NewPrivateKey(priv)
	k := &sealKeys{priv: sk, tier: tierVisible, seen: map[string]time.Time{}}
	now := time.Unix(v.Now, 0)
	aad, body, rkey, err := k.open(v.Envelope, v.Provider, now)
	if err != nil {
		t.Fatal(err)
	}
	var got map[string]any
	_ = json.Unmarshal(body, &got)
	if got["messages"].([]any)[0].(map[string]any)["content"] != "привет <b>&</b>" {
		t.Fatalf("body %v", got)
	}
	if base64.StdEncoding.EncodeToString(rkey) != v.ResponseKey {
		t.Fatal("response key differs from the sender's")
	}
	if _, _, _, err := k.open(v.Envelope, v.Provider, now); err == nil {
		t.Fatal("a replayed envelope was opened twice")
	}
	if _, _, _, err := (&sealKeys{priv: sk, seen: map[string]time.Time{}}).open(v.Envelope, "p"+"cd0000000000000000ab", now); err == nil {
		t.Fatal("opened an envelope sealed for another provider")
	}
	if _, _, _, err := (&sealKeys{priv: sk, seen: map[string]time.Time{}}).open(v.Envelope, v.Provider, now.Add(time.Hour)); err == nil {
		t.Fatal("opened a stale envelope")
	}
	tampered := bytes.Replace(v.Envelope, []byte(`"model": "tiny-q4"`), []byte(`"model": "tiny-q5"`), 1)
	if bytes.Equal(tampered, v.Envelope) {
		t.Fatal("test vector layout changed")
	}
	if _, _, _, err := (&sealKeys{priv: sk, seen: map[string]time.Time{}}).open(tampered, v.Provider, now); err == nil {
		t.Fatal("opened an envelope whose routing facts were changed")
	}
	// The answer: AES-256-GCM under the exported key, AAD = canonical {status, ...aad}, as seal.open_response reads it.
	out, err := sealAnswer(rkey, aad, 200, []byte(`{"ok":true}`))
	if err != nil {
		t.Fatal(err)
	}
	var ans struct {
		Status    int
		Nonce, CT string
	}
	_ = json.Unmarshal(out, &ans)
	withStatus := map[string]any{"status": 200}
	for k, v := range aad {
		withStatus[k] = v
	}
	ad, _ := canonicalJSON(withStatus)
	nonce, _ := base64.StdEncoding.DecodeString(ans.Nonce)
	ct, _ := base64.StdEncoding.DecodeString(ans.CT)
	block, _ := aes.NewCipher(rkey)
	gcm, _ := cipher.NewGCM(block)
	if pt, err := gcm.Open(nil, nonce, ct, ad); err != nil || string(pt) != `{"ok":true}` {
		t.Fatal("answer does not open")
	}
}
