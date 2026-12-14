package main

// Model files from the store. A large file comes over several HTTP/1.1 connections at once, each fetching its own byte
// range into its place in one .part file; a JSON file next to it records how far each range got, so an interrupted
// download resumes where every range stopped. One TCP stream to a home connection often runs far below what the line
// can take (Qwen3.5-9B: 0.81 MB/s to the owner's Mac and 0.45 MB/s to the Windows laptop, one stream each; from two
// servers one stream gave 14-28 MB/s and four gave 26-46 MB/s, 2026-12-14). HTTP/2 would carry all ranges in one TCP
// connection, so these connections are HTTP/1.1. The whole file is hashed at the end against the signed manifest.

import (
	"context"
	"crypto/sha256"
	"crypto/tls"
	"crypto/x509"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

// segmentedMin: smaller files come in one stream (a variable for tests).
var segmentedMin int64 = 64 << 20

const (
	segmentConns  = 4 // within the relay's per-address connection limit (8) next to the agent's own traffic
	downloadTries = 6 // attempts per range (or per file in one stream) without progress before giving up
)

// storeFiles: HTTP/1.1 only, so parallel ranges are parallel TCP connections; redirects are not followed.
var storeFiles = newStoreFiles(nil)

// newStoreFiles offers only http/1.1 in TLS. Turning HTTP/2 off on the transport is not enough: a clone of Go's default
// transport already offers h2 in its TLS config (Go 1.27), nginx takes it, and the HTTP/1 reader then fails on the
// HTTP/2 SETTINGS frame ("malformed HTTP response \x00\x00\x18\x04"; 0.2.12 failed every placement this way on the
// owner's Mac, 2026-12-14 11:03Z). roots is for tests.
func newStoreFiles(roots *x509.CertPool) *http.Client {
	t := http.DefaultTransport.(*http.Transport).Clone()
	t.ForceAttemptHTTP2 = false
	t.TLSNextProto = map[string]func(string, *tls.Conn) http.RoundTripper{}
	if t.TLSClientConfig != nil {
		t.TLSClientConfig = t.TLSClientConfig.Clone()
	} else {
		t.TLSClientConfig = &tls.Config{}
	}
	t.TLSClientConfig.NextProtos = []string{"http/1.1"}
	t.TLSClientConfig.RootCAs = roots
	t.MaxConnsPerHost = segmentConns + 2
	t.MaxIdleConnsPerHost = segmentConns
	return &http.Client{Transport: t, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
}

var retryPause = func(attempt int) time.Duration { return time.Duration(1<<min(attempt, 5)) * time.Second }

func storeFileURL(f placeFrame, model, file string) string {
	return strings.TrimRight(f.StoreBase, "/") + "/v1/models/" + model + "/files/" + (&url.URL{Path: file}).EscapedPath()
}

// download fetches one file and checks its size and SHA-256; a file already in place with the right hash is kept.
func (a *agent) download(ctx context.Context, f placeFrame, model, file, dst, want string, size int64, done *int64) error {
	if got, err := fileSHA256(dst); err == nil && got == want {
		atomic.AddInt64(done, size)
		return nil
	}
	base := atomic.LoadInt64(done)
	if size >= segmentedMin {
		err := a.downloadRanges(ctx, f, model, file, dst, want, size, done)
		if !errors.Is(err, errNoRanges) {
			return err
		}
		// A store that ignores Range: one stream from the start.
		_ = os.Remove(dst + ".part")
		_ = os.Remove(dst + ".part.json")
	}
	var err error
	for attempt := 0; attempt < downloadTries; attempt++ {
		if attempt > 0 {
			select {
			case <-ctx.Done():
				return ctx.Err()
			case <-time.After(retryPause(attempt)):
			}
		}
		atomic.StoreInt64(done, base)
		if err = a.downloadStream(ctx, f, model, file, dst, want, size, done); err == nil || !retryable(err) {
			return err
		}
	}
	return err
}

var errNoRanges = errors.New("the store does not serve byte ranges")

// finalError: trying again cannot help (wrong bytes, a refused token, a missing file).
type finalError struct{ error }

func (e finalError) Unwrap() error { return e.error }

func retryable(err error) bool {
	var fe finalError
	return !errors.As(err, &fe) && !errors.Is(err, context.Canceled)
}

type rangePart struct {
	Start int64 `json:"start"`
	End   int64 `json:"end"` // exclusive
	Done  int64 `json:"done"`
}

type partState struct {
	Size   int64       `json:"size"`
	SHA256 string      `json:"sha256"`
	Ranges []rangePart `json:"ranges"`
}

func (s *partState) valid(size int64, want string) bool {
	if s.Size != size || s.SHA256 != want || len(s.Ranges) == 0 || len(s.Ranges) > 64 {
		return false
	}
	var at int64
	for _, r := range s.Ranges {
		if r.Start != at || r.End <= r.Start || r.Done < 0 || r.Done > r.End-r.Start {
			return false
		}
		at = r.End
	}
	return at == size
}

// newPartState splits [from, size) into segmentConns ranges; [0, from) is already there (a .part file written by an
// agent before 0.2.12, one stream from the start).
func newPartState(size, from int64, want string) partState {
	s := partState{Size: size, SHA256: want}
	if from > 0 {
		s.Ranges = append(s.Ranges, rangePart{0, from, from})
	}
	step := (size - from + segmentConns - 1) / segmentConns
	for at := from; at < size; at += step {
		s.Ranges = append(s.Ranges, rangePart{at, min(at+step, size), 0})
	}
	return s
}

func (a *agent) downloadRanges(ctx context.Context, f placeFrame, model, file, dst, want string, size int64, done *int64) error {
	part, statePath := dst+".part", dst+".part.json"
	var st partState
	raw, readErr := os.ReadFile(statePath)
	if readErr != nil || json.Unmarshal(raw, &st) != nil || !st.valid(size, want) {
		// No usable record. A .part file with no record at all came from one stream (an agent before 0.2.12, or a
		// store without ranges): its bytes are in order from the start. With an unreadable record, start over.
		var from int64
		if fi, err := os.Stat(part); err == nil && errors.Is(readErr, os.ErrNotExist) && fi.Size() <= size {
			from = fi.Size()
		}
		st = newPartState(size, from, want)
	}
	out, err := os.OpenFile(part, os.O_CREATE|os.O_RDWR, 0o600)
	if err != nil {
		return err
	}
	defer out.Close()
	if err := out.Truncate(size); err != nil {
		return err
	}
	var mu sync.Mutex
	save := func() {
		mu.Lock()
		raw, _ := json.Marshal(st)
		mu.Unlock()
		if out.Sync() == nil { // the state never claims bytes that are not on disk
			_ = os.WriteFile(statePath+".tmp", raw, 0o600)
			_ = os.Rename(statePath+".tmp", statePath)
		}
	}
	for _, r := range st.Ranges {
		atomic.AddInt64(done, r.Done)
	}
	ctx, cancel := context.WithCancel(ctx)
	defer cancel()
	errs := make(chan error, len(st.Ranges))
	var wg sync.WaitGroup
	for i := range st.Ranges {
		if st.Ranges[i].Done == st.Ranges[i].End-st.Ranges[i].Start {
			continue
		}
		wg.Add(1)
		go func(i int) {
			defer wg.Done()
			if err := a.fetchRange(ctx, f, model, file, out, &st.Ranges[i], &mu, size, done); err != nil {
				errs <- err
				cancel()
			}
		}(i)
	}
	finished := make(chan struct{})
	go func() { wg.Wait(); close(finished) }()
	tick := time.NewTicker(2 * time.Second)
	defer tick.Stop()
wait:
	for {
		select {
		case <-finished:
			break wait
		case <-tick.C:
			save()
			a.report(f.Placement, "downloading", map[string]any{"progress": atomic.LoadInt64(done)})
		}
	}
	save()
	close(errs)
	if err := <-errs; err != nil {
		if errors.Is(err, errNoRanges) {
			return err
		}
		return fmt.Errorf("%s: download interrupted (it resumes on the next placement): %w", file, err)
	}
	if err := out.Close(); err != nil {
		return err
	}
	got, err := fileSHA256(part)
	if err != nil {
		return err
	}
	_ = os.Remove(statePath)
	if got != want {
		_ = os.Remove(part)
		return finalError{fmt.Errorf("%s: SHA-256 does not match the signed manifest; the file was discarded", file)}
	}
	return os.Rename(part, dst)
}

// fetchRange fills one range, asking again from where it stopped after a broken connection. It gives up after
// downloadTries attempts in a row that brought no bytes.
func (a *agent) fetchRange(ctx context.Context, f placeFrame, model, file string, out *os.File, r *rangePart, mu *sync.Mutex,
	size int64, done *int64) error {
	buf := make([]byte, 256<<10)
	var last error
	for idle := 0; idle < downloadTries; idle++ {
		if idle > 0 {
			select {
			case <-ctx.Done():
				return ctx.Err()
			case <-time.After(retryPause(idle)):
			}
		}
		mu.Lock()
		from := r.Start + r.Done
		mu.Unlock()
		if from >= r.End {
			return nil
		}
		req, err := http.NewRequestWithContext(ctx, http.MethodGet, storeFileURL(f, model, file), nil)
		if err != nil {
			return err
		}
		req.Header.Set("Authorization", "Bearer "+f.Token)
		req.Header.Set("Range", fmt.Sprintf("bytes=%d-%d", from, r.End-1))
		resp, err := storeFiles.Do(req)
		if err != nil {
			if ctx.Err() != nil {
				return ctx.Err()
			}
			last = err
			continue
		}
		if resp.StatusCode == http.StatusOK {
			resp.Body.Close()
			return errNoRanges
		}
		if resp.StatusCode != http.StatusPartialContent {
			resp.Body.Close()
			if resp.StatusCode >= 500 || resp.StatusCode == http.StatusTooManyRequests || resp.StatusCode == http.StatusServiceUnavailable {
				last = fmt.Errorf("the store answered %d", resp.StatusCode)
				continue
			}
			return fmt.Errorf("the store answered %d", resp.StatusCode)
		}
		if start, total, ok := contentRange(resp.Header.Get("Content-Range")); !ok || start != from || total != size {
			resp.Body.Close()
			return fmt.Errorf("the store sent another range than asked (%q)", resp.Header.Get("Content-Range"))
		}
		progressed := false
		for {
			n, rerr := resp.Body.Read(buf)
			if n > 0 {
				mu.Lock()
				at, room := r.Start+r.Done, r.End-(r.Start+r.Done)
				mu.Unlock()
				if int64(n) > room {
					resp.Body.Close()
					return errors.New("the store sent more bytes than the range holds")
				}
				if _, err := out.WriteAt(buf[:n], at); err != nil {
					resp.Body.Close()
					return err
				}
				mu.Lock()
				r.Done += int64(n)
				mu.Unlock()
				atomic.AddInt64(done, int64(n))
				progressed = true
			}
			if rerr != nil {
				if rerr != io.EOF {
					last = rerr
				}
				break
			}
		}
		resp.Body.Close()
		if progressed {
			idle = -1 // bytes arrived: the count of fruitless attempts starts over (the loop adds one)
		}
		mu.Lock()
		complete := r.Done == r.End-r.Start
		mu.Unlock()
		if complete {
			return nil
		}
		if ctx.Err() != nil {
			return ctx.Err()
		}
	}
	if last == nil {
		last = errors.New("the range did not complete")
	}
	return last
}

// contentRange parses "bytes START-END/TOTAL".
func contentRange(v string) (start, total int64, ok bool) {
	rest, found := strings.CutPrefix(v, "bytes ")
	if !found {
		return 0, 0, false
	}
	span, totalS, found := strings.Cut(rest, "/")
	if !found {
		return 0, 0, false
	}
	startS, _, found := strings.Cut(span, "-")
	if !found {
		return 0, 0, false
	}
	start, err1 := strconv.ParseInt(startS, 10, 64)
	total, err2 := strconv.ParseInt(totalS, 10, 64)
	return start, total, err1 == nil && err2 == nil
}

// downloadStream fetches one file in one stream, appending to its .part file (so it resumes), and checks its hash.
func (a *agent) downloadStream(ctx context.Context, f placeFrame, model, file, dst, want string, size int64, done *int64) error {
	part := dst + ".part"
	h := sha256.New()
	var have int64
	if pf, err := os.Open(part); err == nil {
		have, _ = io.Copy(h, pf)
		pf.Close()
	}
	if have > size {
		_ = os.Remove(part)
		h.Reset()
		have = 0
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, strings.TrimRight(f.StoreBase, "/")+"/v1/models/"+model+"/files/"+(&url.URL{Path: file}).EscapedPath(), nil)
	if err != nil {
		return err
	}
	req.Header.Set("Authorization", "Bearer "+f.Token)
	if have > 0 {
		req.Header.Set("Range", fmt.Sprintf("bytes=%d-", have))
	}
	resp, err := storeFiles.Do(req)
	if err != nil {
		return fmt.Errorf("%s: %w", file, err)
	}
	defer resp.Body.Close()
	if resp.StatusCode == http.StatusOK && have > 0 {
		h.Reset() // the store sent the whole file
		have = 0
		_ = os.Remove(part)
	} else if resp.StatusCode != http.StatusOK && resp.StatusCode != http.StatusPartialContent {
		err := fmt.Errorf("%s: the store answered %d", file, resp.StatusCode)
		if resp.StatusCode < 500 && resp.StatusCode != http.StatusTooManyRequests {
			return finalError{err}
		}
		return err
	}
	atomic.AddInt64(done, have) // bytes kept from an earlier attempt count as done
	out, err := os.OpenFile(part, os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0o600)
	if err != nil {
		return err
	}
	last := time.Now()
	buf := make([]byte, 1<<20)
	for {
		n, rerr := resp.Body.Read(buf)
		if n > 0 {
			if have += int64(n); have > size {
				out.Close()
				return finalError{fmt.Errorf("%s: more bytes than the manifest lists", file)}
			}
			h.Write(buf[:n])
			if _, err := out.Write(buf[:n]); err != nil {
				out.Close()
				return err
			}
			atomic.AddInt64(done, int64(n))
			if time.Since(last) > 2*time.Second {
				a.report(f.Placement, "downloading", map[string]any{"progress": atomic.LoadInt64(done)})
				last = time.Now()
			}
		}
		if rerr == io.EOF {
			break
		}
		if rerr != nil {
			out.Close()
			return fmt.Errorf("%s: download interrupted (it resumes on the next placement): %w", file, rerr)
		}
	}
	if err := out.Close(); err != nil {
		return err
	}
	if have != size || hex.EncodeToString(h.Sum(nil)) != want {
		_ = os.Remove(part)
		return finalError{fmt.Errorf("%s: SHA-256 does not match the signed manifest; the file was discarded", file)}
	}
	return os.Rename(part, dst)
}
