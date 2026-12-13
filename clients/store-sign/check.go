package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"path"
	"regexp"
	"strings"
)

// hfBase is a variable only so that tests can point it at a local stand-in for Hugging Face.
var hfBase = "https://huggingface.co"

var (
	repoRe   = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9._-]{0,95}/[A-Za-z0-9][A-Za-z0-9._-]{0,95}$`)
	commitRe = regexp.MustCompile(`^[0-9a-f]{40}$`)
	shaRe    = regexp.MustCompile(`^[0-9a-f]{64}$`)
	modelRe  = regexp.MustCompile(`^[a-z0-9][a-z0-9._-]{0,63}$`)
)

const maxSmallFile = 32 << 20 // files Hugging Face keeps in git (no LFS hash) are downloaded and hashed here

type mfile struct {
	Path      string         `json:"path"`
	Size      int64          `json:"size"`
	SHA256    string         `json:"sha256"`
	Checked   string         `json:"checked"`
	Structure map[string]any `json:"structure"`
}

type manifest struct {
	Schema        string            `json:"schema"`
	ID            string            `json:"id"`
	Kind          string            `json:"kind"`
	Format        string            `json:"format"`
	Size          int64             `json:"size"`
	ContentDigest string            `json:"contentDigest"`
	ChatTemplate  string            `json:"chatTemplate"`
	Encrypted     any               `json:"encrypted"`
	Source        map[string]string `json:"source"`
	License       map[string]any    `json:"license"`
	Approval      map[string]any    `json:"approval"`
	Files         []mfile           `json:"files"`
}

type fileResult struct {
	file mfile
	how  string // how it was matched against Hugging Face, or why not
	ok   bool
}

type report struct {
	signed    []byte
	manifest  manifest
	hfLicence string
	files     []fileResult
}

func canonical(v any) []byte {
	var buf bytes.Buffer
	enc := json.NewEncoder(&buf)
	enc.SetEscapeHTML(false)
	_ = enc.Encode(v)
	return bytes.TrimRight(buf.Bytes(), "\n")
}

func get(u string) (*http.Response, error) {
	req, err := http.NewRequest("GET", u, nil)
	if err != nil {
		return nil, err
	}
	req.Header.Set("User-Agent", "dynamis-store/"+version)
	if tok := strings.TrimSpace(getenv("HF_TOKEN")); tok != "" {
		req.Header.Set("Authorization", "Bearer "+tok)
	}
	return client.Do(req)
}

// check re-derives everything from the document's signed bytes (never from its "manifest" copy or from what the relay
// says) and checks every file against Hugging Face at the manifest's commit.
func check(doc map[string]any) (*report, error) {
	signedB64, _ := doc["signed"].(string)
	signed, err := base64.StdEncoding.DecodeString(signedB64)
	if err != nil || len(signed) == 0 {
		return nil, errors.New("the document has no signed manifest")
	}
	r := &report{signed: signed}
	dec := json.NewDecoder(bytes.NewReader(signed))
	if err := dec.Decode(&r.manifest); err != nil {
		return nil, fmt.Errorf("the signed manifest does not parse: %v", err)
	}
	m := &r.manifest
	if m.Schema != "dynamis-model/1" || !modelRe.MatchString(m.ID) || len(m.Files) == 0 || len(m.Files) > 64 {
		return r, errors.New("not a valid DYNAMIS model manifest")
	}
	content := []map[string]any{}
	var total int64
	for _, f := range m.Files {
		if !shaRe.MatchString(f.SHA256) || f.Size < 0 || path.Clean(f.Path) != f.Path || strings.HasPrefix(f.Path, "../") ||
			path.IsAbs(f.Path) || strings.Contains(f.Path, "\\") {
			return r, fmt.Errorf("invalid file entry %q", f.Path)
		}
		total += f.Size
		content = append(content, map[string]any{"path": f.Path, "sha256": f.SHA256, "size": f.Size})
	}
	sum := sha256.Sum256(canonical(map[string]any{"files": content}))
	if m.ContentDigest != "sha256:"+hex.EncodeToString(sum[:]) {
		return r, errors.New("the content digest does not match the files")
	}
	if m.Size != total {
		return r, errors.New("the file sizes do not add up to the model's size")
	}
	switch {
	case m.Kind == "embed" && m.ChatTemplate != "":
		return r, errors.New("an embedding model's manifest names a chat template")
	case m.Kind == "embed":
		// An embedding model never chats: no template to replace (agent 0.2.9 and later place it).
	case m.Kind != "chat" && m.Kind != "":
		return r, fmt.Errorf("unknown model kind %q", m.Kind)
	case m.Format == "gguf" && m.ChatTemplate == "":
		return r, errors.New("the manifest names no vetted chat template family: pull it again through the store")
	}
	for _, f := range m.Files {
		if strings.HasSuffix(strings.ToLower(f.Path), ".gguf") && f.Structure == nil {
			return r, fmt.Errorf("%s has no store structure check: pull it again through the store", f.Path)
		}
	}
	repo, commit := m.Source["repo"], m.Source["commit"]
	if m.Source["type"] != "huggingface" || !repoRe.MatchString(repo) || !commitRe.MatchString(commit) {
		return r, errors.New("the manifest does not name a Hugging Face repository and a full commit")
	}
	resp, err := get(hfBase + "/api/models/" + repo + "/revision/" + commit + "?blobs=true")
	if err != nil {
		return r, fmt.Errorf("Hugging Face is unreachable: %v", err)
	}
	var info struct {
		SHA      string         `json:"sha"`
		CardData map[string]any `json:"cardData"`
		Tags     []string       `json:"tags"`
		Siblings []struct {
			Name string `json:"rfilename"`
			Size int64  `json:"size"`
			LFS  *struct {
				SHA256 string `json:"sha256"`
				Size   int64  `json:"size"`
			} `json:"lfs"`
		} `json:"siblings"`
	}
	data, _ := io.ReadAll(io.LimitReader(resp.Body, 16<<20))
	resp.Body.Close()
	if resp.StatusCode != 200 || json.Unmarshal(data, &info) != nil {
		return r, fmt.Errorf("Hugging Face answered %d for %s at %s", resp.StatusCode, repo, commit[:12])
	}
	if info.SHA != commit {
		return r, fmt.Errorf("Hugging Face names commit %q, the manifest %s", info.SHA, commit)
	}
	r.hfLicence = licenceOf(info.CardData, info.Tags)
	if id, _ := m.License["id"].(string); id != r.hfLicence {
		return r, fmt.Errorf("the model card's licence is %q, the manifest says %q", r.hfLicence, id)
	}
	failed := 0
	for _, f := range m.Files {
		res := fileResult{file: f}
		found := false
		for _, s := range info.Siblings {
			if s.Name != f.Path {
				continue
			}
			found = true
			switch {
			case s.LFS != nil && s.LFS.SHA256 != "":
				res.ok = s.LFS.SHA256 == f.SHA256 && s.LFS.Size == f.Size
				res.how = "Hugging Face LFS SHA-256 " + map[bool]string{true: "matches", false: "DIFFERS: " + s.LFS.SHA256}[res.ok]
			default:
				res.ok, res.how = smallFile(repo, commit, f)
			}
		}
		if !found {
			res.how = "MISSING on Hugging Face at this commit"
		}
		if !res.ok {
			failed++
		}
		r.files = append(r.files, res)
	}
	if failed > 0 {
		return r, fmt.Errorf("%d of %d files do not match Hugging Face", failed, len(m.Files))
	}
	return r, nil
}

func smallFile(repo, commit string, f mfile) (bool, string) {
	if f.Size > maxSmallFile {
		return false, "no LFS hash on Hugging Face and too large to fetch here"
	}
	segs := strings.Split(f.Path, "/")
	for i, s := range segs {
		segs[i] = url.PathEscape(s)
	}
	resp, err := get(hfBase + "/" + repo + "/resolve/" + commit + "/" + strings.Join(segs, "/"))
	if err != nil {
		return false, "download failed: " + err.Error()
	}
	defer resp.Body.Close()
	if resp.StatusCode != 200 {
		return false, fmt.Sprintf("Hugging Face answered %d", resp.StatusCode)
	}
	h := sha256.New()
	n, _ := io.Copy(h, io.LimitReader(resp.Body, maxSmallFile+1))
	got := hex.EncodeToString(h.Sum(nil))
	if n != f.Size || got != f.SHA256 {
		return false, fmt.Sprintf("downloaded here: %d bytes, SHA-256 %s: DIFFERS", n, got)
	}
	return true, "downloaded from Hugging Face here, SHA-256 matches"
}

// licenceOf: the same reading as the store's (store.py licence_of): the card's licence, else the license: tag.
func licenceOf(card map[string]any, tags []string) string {
	switch v := card["license"].(type) {
	case string:
		if v != "" {
			return v
		}
	case []any:
		if len(v) > 0 {
			if s, ok := v[0].(string); ok {
				return s
			}
		}
	}
	for _, t := range tags {
		if strings.HasPrefix(t, "license:") {
			return strings.TrimPrefix(t, "license:")
		}
	}
	return "unknown"
}

func (r *report) print(policy map[string]any) {
	m := r.manifest
	fmt.Printf("Model      %s (%s, %.2f GB)\n", m.ID, m.Format, float64(m.Size)/1e9)
	fmt.Printf("Source     https://huggingface.co/%s  revision %s  commit %s\n", m.Source["repo"], m.Source["revision"], m.Source["commit"])
	fmt.Printf("Licence    %v (model card on Hugging Face now: %s)\n", m.License["id"], orDash(r.hfLicence))
	if m.Approval != nil {
		fmt.Printf("Approved   by %v at %v\n", m.Approval["approvedBy"], m.Approval["approvedAt"])
	}
	if m.Kind == "embed" {
		fmt.Printf("Kind       embedding model (no chat template; placed by agent 0.2.9 and later)\n")
	} else {
		fmt.Printf("Template   %s (the agent uses its own vetted template of this family)\n", orDash(m.ChatTemplate))
	}
	fmt.Printf("Encrypted  %v\n", m.Encrypted != nil)
	for _, f := range r.files {
		mark := "✔"
		if !f.ok {
			mark = "✖"
		}
		fmt.Printf("  %s %s  %d bytes\n      sha256 %s\n      %s\n", mark, f.file.Path, f.file.Size, f.file.SHA256, f.how)
		if f.file.Structure != nil {
			fmt.Printf("      store's structure check: %s\n", strings.TrimSpace(string(canonical(f.file.Structure))))
		}
	}
	if policy != nil {
		fmt.Printf("Relay says (not verified here): decision %v, licence verdict %v (%v)\n",
			policy["decision"], policy["verdict"], policy["verdictSource"])
	}
}

func orDash(s string) string {
	if s == "" {
		return "-"
	}
	return s
}
