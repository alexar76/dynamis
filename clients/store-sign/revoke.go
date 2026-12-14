package main

// dynamis-store revoke: take back an owner signature (2026-12-14). It signs, with the same offline key, a revocation
// list that names one model build (its contentDigest) or a whole owner key, and hands it to the relay. The relay
// refuses placements it covers and takes down those already made; agents from 0.2.12 check the list themselves and
// keep every entry they have seen. The list only grows: each new list repeats every earlier entry under a higher
// serial, so neither the relay nor anyone else can quietly drop one.

import (
	"crypto/ed25519"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"regexp"
	"time"
)

const ownerRevocationPrefix = "dynamis-owner-revocation/1\n" // the same in the agent and the relay

var (
	digestRe = regexp.MustCompile(`^sha256:[0-9a-f]{64}$`)
	keyIDRe  = regexp.MustCompile(`^owner-[0-9a-f]{16}$`)
)

type revocationList struct {
	Schema   string           `json:"schema"`
	Serial   int64            `json:"serial"`
	IssuedAt int64            `json:"issuedAt"`
	Entries  []map[string]any `json:"entries"`
}

type pinnedKey struct {
	KeyID     string `json:"keyId"`
	PublicKey string `json:"publicKey"`
}

// currentRevocations reads the relay's list and checks it against the keys the relay pins (any pinned key may sign).
func currentRevocations(server string) (revocationList, []pinnedKey, error) {
	var out struct {
		Document  map[string]string `json:"document"`
		OwnerKeys []pinnedKey       `json:"ownerKeys"`
	}
	if err := relay(http.MethodGet, server, "/v1/owner/revocations", "", nil, &out); err != nil {
		return revocationList{}, nil, err
	}
	list := revocationList{Schema: "dynamis-owner-revocations/1"}
	if out.Document == nil {
		return list, out.OwnerKeys, nil
	}
	signed, err1 := base64.StdEncoding.DecodeString(out.Document["signed"])
	sig, err2 := base64.StdEncoding.DecodeString(out.Document["signature"])
	if err1 != nil || err2 != nil {
		return list, nil, errors.New("the relay's revocation list is not base64")
	}
	ok := false
	for _, k := range out.OwnerKeys {
		pub, err := base64.StdEncoding.DecodeString(k.PublicKey)
		if err == nil && len(pub) == ed25519.PublicKeySize && keyID(pub) == out.Document["keyId"] &&
			ed25519.Verify(pub, append([]byte(ownerRevocationPrefix), signed...), sig) {
			ok = true
		}
	}
	if !ok {
		return list, nil, errors.New("the relay's current revocation list does not verify against its pinned owner keys; " +
			"not building on it")
	}
	if err := json.Unmarshal(signed, &list); err != nil {
		return list, nil, err
	}
	return list, out.OwnerKeys, nil
}

func revoke(dir, server, model, digest, key, reason string) error {
	if (model != "") == (key != "") || (digest != "" && model == "") {
		return errors.New("name one model (-model ID, optionally -digest to pick a build) or one key (-key owner-…)")
	}
	if len(reason) > 300 {
		return errors.New("the reason is longer than 300 characters")
	}
	if key != "" && !keyIDRe.MatchString(key) {
		return errors.New("-key must look like owner-<16 hex>")
	}
	priv, err := loadKey(dir)
	if err != nil {
		return err
	}
	kid := keyID(priv.Public().(ed25519.PublicKey))
	list, pinned, err := currentRevocations(server)
	if err != nil {
		return err
	}
	if !func() bool {
		for _, k := range pinned {
			if k.KeyID == kid {
				return true
			}
		}
		return false
	}() {
		return fmt.Errorf("the relay does not pin this key (%s): it would refuse the list", kid)
	}
	token, err := credential()
	if err != nil {
		return err
	}
	entry := map[string]any{"reason": reason, "at": time.Now().Unix()}
	if key != "" {
		entry["keyId"] = key
	} else {
		if digest == "" {
			var l listing
			if err := relay(http.MethodGet, server, "/v1/operator/store/signatures?all=true", token, nil, &l); err != nil {
				return err
			}
			for _, m := range l.Models {
				if m.ID != model {
					continue
				}
				signed, err := base64.StdEncoding.DecodeString(fmt.Sprint(m.Document["signed"]))
				var man struct {
					ContentDigest string `json:"contentDigest"`
				}
				if err != nil || json.Unmarshal(signed, &man) != nil {
					return fmt.Errorf("the store document of %s cannot be read", model)
				}
				digest = man.ContentDigest
			}
			if digest == "" {
				return fmt.Errorf("the store has no model %q; give its build with -digest sha256:…", model)
			}
		}
		if !digestRe.MatchString(digest) {
			return errors.New("-digest must look like sha256:<64 hex>")
		}
		entry["contentDigest"], entry["model"] = digest, model
	}
	id := fmt.Sprint(entry["contentDigest"])
	if key != "" {
		id = key
	}
	for _, e := range list.Entries {
		if e["contentDigest"] == id || e["keyId"] == id {
			fmt.Printf("%s is already revoked.\n", id)
			return nil
		}
	}
	what := fmt.Sprintf("the build %s of %s", entry["contentDigest"], model)
	if key != "" {
		what = "every model signed with the owner key " + key
		if key == kid {
			what += " (this computer's key: after this, new placements need a new key pinned in the relay and agents)"
		}
	}
	if !ask(fmt.Sprintf("Revoke %s? Providers remove it and refuse it from now on; this cannot be undone.", what)) {
		fmt.Println("Nothing revoked.")
		return nil
	}
	list.Schema, list.Serial, list.IssuedAt = "dynamis-owner-revocations/1", list.Serial+1, time.Now().Unix()
	list.Entries = append(list.Entries, entry)
	signed, _ := json.Marshal(list)
	sig := ed25519.Sign(priv, append([]byte(ownerRevocationPrefix), signed...))
	var out struct {
		Serial  int64    `json:"serial"`
		Removed []string `json:"removedPlacements"`
		Sent    int      `json:"sentToProviders"`
	}
	err = relay(http.MethodPost, server, "/v1/operator/revocations", token, map[string]string{
		"signed": base64.StdEncoding.EncodeToString(signed), "keyId": kid,
		"signature": base64.StdEncoding.EncodeToString(sig)}, &out)
	if err != nil {
		return err
	}
	fmt.Printf("Revoked (list %d): %d placement(s) taken down, sent to %d connected provider(s).\n", out.Serial,
		len(out.Removed), out.Sent)
	return nil
}
