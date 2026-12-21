package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"crypto/x509"
	"encoding/hex"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

// rangeStore serves one file with http.ServeContent (byte ranges as nginx passes them). cutAfter > 0 breaks each
// response after that many bytes, the way a home connection drops; noRanges answers every request with the whole file.
type rangeStore struct {
	mu       sync.Mutex
	inflight sync.WaitGroup
	data     []byte
	cutAfter int
	noRanges bool
	ranges   []string
	served   int64
}

func (s *rangeStore) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	s.inflight.Add(1)
	defer s.inflight.Done()
	if r.URL.Path != "/store/v1/models/m/files/w.gguf" || r.Header.Get("Authorization") != "Bearer tok" {
		w.WriteHeader(404)
		return
	}
	s.mu.Lock()
	s.ranges = append(s.ranges, r.Header.Get("Range"))
	data, cut, noRanges := s.data, s.cutAfter, s.noRanges
	s.mu.Unlock()
	if noRanges {
		r.Header.Del("Range")
	}
	cw := &countingWriter{ResponseWriter: w, store: s, limit: cut}
	http.ServeContent(cw, r, "w.gguf", time.Time{}, bytes.NewReader(data))
}

func (s *rangeStore) bytesServed() int64 {
	return atomic.LoadInt64(&s.served)
}

func (s *rangeStore) askedRanges() []string {
	s.mu.Lock()
	defer s.mu.Unlock()
	out := make([]string, len(s.ranges))
	copy(out, s.ranges)
	return out
}

func (s *rangeStore) fileBytes() []byte {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.data
}

func (s *rangeStore) waitIdle() {
	s.inflight.Wait()
}

func (s *rangeStore) resetCounters() {
	s.waitIdle()
	s.mu.Lock()
	s.cutAfter, s.ranges = 0, nil
	s.mu.Unlock()
	atomic.StoreInt64(&s.served, 0)
}

type countingWriter struct {
	http.ResponseWriter
	store *rangeStore
	limit int
	n     int
}

func (c *countingWriter) Write(b []byte) (int, error) {
	if c.limit > 0 && c.n+len(b) > c.limit {
		b = b[:c.limit-c.n]
		c.write(b)
		panic(http.ErrAbortHandler) // drop the connection mid-body
	}
	return c.write(b)
}

func (c *countingWriter) write(b []byte) (int, error) {
	n, err := c.ResponseWriter.Write(b)
	c.n += n
	atomic.AddInt64(&c.store.served, int64(n))
	return n, err
}

func rangeTestSetup(t *testing.T, size int) (*agent, *rangeStore, placeFrame, string, string) {
	t.Helper()
	t.Setenv("DYNAMIS_HOME", t.TempDir())
	oldMin, oldPause := segmentedMin, retryPause
	segmentedMin, retryPause = 1<<16, func(int) time.Duration { return time.Millisecond }
	t.Cleanup(func() { segmentedMin, retryPause = oldMin, oldPause })
	data := make([]byte, size)
	for i := range data {
		data[i] = byte(i*7 + i/251)
	}
	st := &rangeStore{data: data}
	srv := httptest.NewServer(st)
	t.Cleanup(srv.Close)
	sum := sha256.Sum256(data)
	dst := filepath.Join(t.TempDir(), "w.gguf")
	return &agent{}, st, placeFrame{Placement: "pl-r", Token: "tok", StoreBase: srv.URL + "/store"}, dst, hex.EncodeToString(sum[:])
}

func TestALargeFileComesOverFourConnectionsAndSurvivesDroppedOnes(t *testing.T) {
	a, st, f, dst, want := rangeTestSetup(t, 1<<20)
	st.mu.Lock()
	st.cutAfter = 100_000 // every response breaks after ~100 KB
	st.mu.Unlock()
	var done int64
	if err := a.download(context.Background(), f, "m", "w.gguf", dst, want, int64(len(st.data)), &done); err != nil {
		t.Fatal(err)
	}
	got, _ := os.ReadFile(dst)
	wantBytes := st.fileBytes()
	if !bytes.Equal(got, wantBytes) || done != int64(len(wantBytes)) {
		t.Fatalf("file or progress wrong: %d bytes, progress %d", len(got), done)
	}
	firsts := map[string]bool{}
	ranges := st.askedRanges()
	for _, r := range ranges {
		if strings.HasSuffix(r, "-262143") || strings.HasSuffix(r, "-524287") || strings.HasSuffix(r, "-786431") || strings.HasSuffix(r, "-1048575") {
			firsts[r[:strings.Index(r, "-")]] = true
		}
	}
	if len(ranges) < 8 || !firsts["bytes=0"] || !firsts["bytes=262144"] || !firsts["bytes=524288"] || !firsts["bytes=786432"] {
		t.Fatalf("expected four ranges asked again after each drop: %v", ranges)
	}
	if served := st.bytesServed(); served > int64(len(wantBytes))+4*100_000 {
		t.Fatalf("resumed ranges fetched bytes again: %d served for %d", served, len(wantBytes))
	}
	if _, err := os.Stat(dst + ".part.json"); err == nil {
		t.Fatal("the range record outlived the finished file")
	}
}

func TestAnInterruptedRangeDownloadResumesWhereEachRangeStopped(t *testing.T) {
	a, st, f, dst, want := rangeTestSetup(t, 1<<20)
	ctx, cancel := context.WithCancel(context.Background())
	st.mu.Lock()
	st.cutAfter = 50_000
	st.mu.Unlock()
	go func() {
		for atomic.LoadInt64(&st.served) < 300_000 {
			time.Sleep(time.Millisecond)
		}
		cancel()
	}()
	var done int64
	if err := a.download(ctx, f, "m", "w.gguf", dst, want, int64(len(st.data)), &done); err == nil {
		t.Fatal("a cancelled download reported success")
	}
	raw, err := os.ReadFile(dst + ".part.json")
	if err != nil || !bytes.Contains(raw, []byte(`"done"`)) {
		t.Fatalf("no range record after the interruption: %v %s", err, raw)
	}
	st.resetCounters()
	done = 0
	if err := a.download(context.Background(), f, "m", "w.gguf", dst, want, int64(len(st.data)), &done); err != nil {
		t.Fatal(err)
	}
	got, _ := os.ReadFile(dst)
	wantBytes := st.fileBytes()
	if !bytes.Equal(got, wantBytes) || done != int64(len(wantBytes)) {
		t.Fatalf("resumed file or progress wrong: progress %d", done)
	}
	if served := st.bytesServed(); served >= int64(len(wantBytes)) {
		t.Fatalf("the second run fetched the whole file again (%d bytes): %v", served, st.askedRanges())
	}
}

func TestAPartFileOfAnOlderAgentIsKeptAndTheRestComesInRanges(t *testing.T) {
	a, st, f, dst, want := rangeTestSetup(t, 1<<20)
	wantBytes := st.fileBytes()
	if err := os.WriteFile(dst+".part", wantBytes[:400_000], 0o600); err != nil {
		t.Fatal(err)
	}
	var done int64
	if err := a.download(context.Background(), f, "m", "w.gguf", dst, want, int64(len(wantBytes)), &done); err != nil {
		t.Fatal(err)
	}
	got, _ := os.ReadFile(dst)
	if !bytes.Equal(got, wantBytes) || st.bytesServed() != int64(len(wantBytes))-400_000 {
		t.Fatalf("the older .part was not kept: served %d, ranges %v", st.bytesServed(), st.askedRanges())
	}
}

func TestAStoreWithoutRangesGetsOneStreamAndWrongBytesAreDiscarded(t *testing.T) {
	a, st, f, dst, want := rangeTestSetup(t, 1<<20)
	st.mu.Lock()
	st.noRanges = true
	st.mu.Unlock()
	var done int64
	if err := a.download(context.Background(), f, "m", "w.gguf", dst, want, int64(len(st.data)), &done); err != nil {
		t.Fatal(err)
	}
	if got, _ := os.ReadFile(dst); !bytes.Equal(got, st.fileBytes()) || done != int64(len(st.fileBytes())) {
		t.Fatalf("one-stream fallback failed: progress %d", done)
	}

	a, st, f, dst, _ = rangeTestSetup(t, 1<<20)
	wrong := sha256.Sum256([]byte("another file"))
	done = 0
	err := a.download(context.Background(), f, "m", "w.gguf", dst, hex.EncodeToString(wrong[:]), int64(len(st.data)), &done)
	if err == nil || !strings.Contains(err.Error(), "SHA-256") {
		t.Fatalf("wrong bytes accepted: %v", err)
	}
	for _, p := range []string{dst, dst + ".part", dst + ".part.json"} {
		if _, err := os.Stat(p); err == nil {
			t.Fatalf("%s kept after a failed hash", filepath.Base(p))
		}
	}
	if n := len(st.askedRanges()); n > 4 {
		t.Fatalf("a hash mismatch was retried: %d requests", n)
	}
}

func TestRangesStayOnHTTP1EvenWhereTheStoreOffersHTTP2(t *testing.T) {
	a, st, f, dst, want := rangeTestSetup(t, 1<<20)
	var protos sync.Map
	srv := httptest.NewUnstartedServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		protos.Store(r.Proto, true)
		st.ServeHTTP(w, r)
	}))
	srv.EnableHTTP2 = true // as nginx with http2 on
	srv.StartTLS()
	defer srv.Close()
	saved := storeFiles
	defer func() { storeFiles = saved }()
	pool := x509.NewCertPool()
	pool.AddCert(srv.Certificate())
	storeFiles = newStoreFiles(pool)
	f.StoreBase = srv.URL + "/store"
	var done int64
	if err := a.download(context.Background(), f, "m", "w.gguf", dst, want, int64(len(st.data)), &done); err != nil {
		t.Fatal(err)
	}
	if _, h2 := protos.Load("HTTP/2.0"); h2 {
		t.Fatal("a range went over HTTP/2: the ranges would share one TCP connection")
	}
	if _, h1 := protos.Load("HTTP/1.1"); !h1 {
		t.Fatal("no HTTP/1.1 request reached the store")
	}
}
