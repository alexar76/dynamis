package main

// The owner's revocations (from 0.2.12): a list signed with the owner's offline model key that takes owner signatures
// back, one model build (its contentDigest) or a whole owner key (its keyId) at a time. The relay sends it when the
// agent connects and whenever the owner hands in a new one. The agent checks the signature against the pinned owner
// keys itself, keeps every entry it has ever seen in revocations.json (the relay cannot take one back, and a relay that
// stops sending the list does not undo it), refuses placements the list covers, and drops placed models it covers.

import (
	"crypto/ed25519"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"log"
	"os"
	"path/filepath"
	"regexp"
	"strings"
)

const ownerRevocationPrefix = "dynamis-owner-revocation/1\n" // the same in the relay (revocation.py) and dynamis-store

var (
	revokedDigest = regexp.MustCompile(`^sha256:[0-9a-f]{64}$`)
	ownerKeyIDRe  = regexp.MustCompile(`^owner-[0-9a-f]{16}$`)
)

type revocationEntry struct {
	ContentDigest string `json:"contentDigest,omitempty"`
	KeyID         string `json:"keyId,omitempty"`
	Model         string `json:"model,omitempty"`
	Reason        string `json:"reason,omitempty"`
}

// revocations is what this agent keeps: entry id (contentDigest or keyId) -> reason.
type revocations struct {
	Serial  int64             `json:"serial"`
	Revoked map[string]string `json:"revoked"`
}

func ownerKeyID(pub []byte) string {
	sum := sha256.Sum256(pub)
	return "owner-" + hex.EncodeToString(sum[:])[:16]
}

// verifyRevocations checks a signed list against the pinned owner keys and returns its serial and entries.
func verifyRevocations(doc map[string]any, keys []string) (int64, []revocationEntry, error) {
	signedB64, _ := doc["signed"].(string)
	sigB64, _ := doc["signature"].(string)
	kid, _ := doc["keyId"].(string)
	signed, err1 := base64.StdEncoding.DecodeString(signedB64)
	sig, err2 := base64.StdEncoding.DecodeString(sigB64)
	if err1 != nil || err2 != nil || len(sig) != ed25519.SignatureSize || len(signed) > 4<<20 {
		return 0, nil, errors.New("not a signed revocation list")
	}
	verified := false
	for _, k := range keys {
		pub, err := base64.StdEncoding.DecodeString(k)
		if err == nil && len(pub) == ed25519.PublicKeySize && ownerKeyID(pub) == kid &&
			ed25519.Verify(pub, append([]byte(ownerRevocationPrefix), signed...), sig) {
			verified = true
		}
	}
	if !verified {
		return 0, nil, errors.New("the revocation list is not signed by an owner key pinned in this agent")
	}
	var payload struct {
		Schema  string            `json:"schema"`
		Serial  int64             `json:"serial"`
		Entries []revocationEntry `json:"entries"`
	}
	if json.Unmarshal(signed, &payload) != nil || payload.Schema != "dynamis-owner-revocations/1" || payload.Serial < 1 {
		return 0, nil, errors.New("the revocation list has another schema")
	}
	for _, e := range payload.Entries {
		if (e.ContentDigest == "") == (e.KeyID == "") ||
			(e.ContentDigest != "" && !revokedDigest.MatchString(e.ContentDigest)) ||
			(e.KeyID != "" && !ownerKeyIDRe.MatchString(e.KeyID)) {
			return 0, nil, errors.New("the revocation list has a malformed entry")
		}
	}
	return payload.Serial, payload.Entries, nil
}

func revocationsPath() string { return filepath.Join(homeDir(), "revocations.json") }

func loadRevocations() revocations {
	r := revocations{Revoked: map[string]string{}}
	if raw, err := os.ReadFile(revocationsPath()); err == nil {
		_ = json.Unmarshal(raw, &r)
		if r.Revoked == nil {
			r.Revoked = map[string]string{}
		}
	}
	return r
}

func (r revocations) save() error {
	raw, _ := json.MarshalIndent(r, "", " ")
	tmp := revocationsPath() + ".tmp"
	if err := os.WriteFile(tmp, raw, 0o600); err != nil {
		return err
	}
	return os.Rename(tmp, revocationsPath())
}

// revokedReason: why a model build, or the owner key that signed it, is revoked; "" if it is not.
func revokedReason(contentDigest, keyID string) string {
	r := loadRevocations()
	for _, id := range []string{contentDigest, keyID} {
		if id == "" {
			continue
		}
		if reason, ok := r.Revoked[id]; ok {
			if reason == "" {
				reason = "revoked by the owner"
			}
			return reason
		}
	}
	return ""
}

// onRevocations takes a list from the relay: checks it, adds its entries to the kept ones, drops what it covers.
func (a *agent) onRevocations(raw []byte) {
	var f struct {
		Document map[string]any `json:"document"`
	}
	if json.Unmarshal(raw, &f) != nil || f.Document == nil {
		return
	}
	serial, entries, err := verifyRevocations(f.Document, builtinOwnerModelKeys)
	if err != nil {
		log.Printf("revocation list refused: %v", err)
		return
	}
	a.revocationsMu.Lock()
	kept := loadRevocations()
	added := 0
	for _, e := range entries {
		id := e.ContentDigest + e.KeyID
		if _, ok := kept.Revoked[id]; !ok {
			kept.Revoked[id] = e.Reason
			added++
		}
	}
	kept.Serial = max(kept.Serial, serial)
	if added > 0 {
		if err := kept.save(); err != nil {
			log.Printf("revocation list not saved: %v", err)
		}
	}
	a.revocationsMu.Unlock()
	a.dropRevoked()
}

// dropRevoked removes every placed model whose build or owner key is revoked. A model placed before 0.2.12 has no
// recorded owner key: it was signed by one of the pinned keys, so a revoked key takes it too.
func (a *agent) dropRevoked() {
	kept := loadRevocations()
	keyRevoked := false
	for id := range kept.Revoked {
		keyRevoked = keyRevoked || strings.HasPrefix(id, "owner-")
	}
	a.mu.Lock()
	var gone []placed
	for id, p := range a.placed {
		_, digest := kept.Revoked[p.ContentDigest]
		_, key := kept.Revoked[p.OwnerKeyID]
		if digest || key || (p.OwnerKeyID == "" && keyRevoked) {
			gone = append(gone, p)
			delete(a.placed, id)
		}
	}
	a.mu.Unlock()
	if len(gone) == 0 {
		return
	}
	for _, p := range gone {
		a.dropFromEngine(p.EngineModel, p.Engine, p.Instance)
		if strings.HasPrefix(p.Dir, homeDir()) || strings.HasPrefix(p.Dir, filepath.Join(a.lmstudioDir(), "dynamis")) {
			_ = os.RemoveAll(p.Dir)
		}
		log.Printf("removed %s (%s): the owner revoked its signature", p.Model, p.ContentDigest)
		a.report(p.Placement, "removed", map[string]any{"error": "the owner revoked its signature"})
	}
	a.mu.Lock()
	a.showCache = nil
	a.mu.Unlock()
	a.savePlacements()
	a.stateNow()
	a.reattest()
}
