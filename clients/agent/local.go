package main

// The agent's local API for the provider app: 127.0.0.1 only, with a token the agent writes to ~/.dynamis/app-token
// (readable by this user only). The app reads one snapshot every 2 s and changes status, prices and hours.

import (
	"bufio"
	"crypto/rand"
	"crypto/subtle"
	"encoding/hex"
	"encoding/json"
	"log"
	"net"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"runtime"
	"strconv"
	"strings"
	"time"
)

// localAddr is the panel's loopback address: 127.0.0.1:7841, or DYNAMIS_PANEL_ADDR (loopback only) so that a second
// agent on the same computer, such as the macOS isolated install, keeps its own panel.
var localAddr = panelAddr()

func panelAddr() string {
	if v := os.Getenv("DYNAMIS_PANEL_ADDR"); v != "" {
		host, port, err := net.SplitHostPort(v)
		if n, perr := strconv.Atoi(port); err == nil && perr == nil && host == "127.0.0.1" && n > 1024 && n < 65536 {
			return v
		}
		log.Printf("DYNAMIS_PANEL_ADDR %q ignored: it must be 127.0.0.1:<port above 1024>", v)
	}
	return "127.0.0.1:7841"
}

type Job struct {
	At      time.Time `json:"at"`
	Model   string    `json:"model"`
	Path    string    `json:"path"`
	Tokens  int       `json:"tokens"`
	Seconds float64   `json:"seconds"`
	USD     float64   `json:"usd"`
	Status  int       `json:"status"`
}

type Schedule struct {
	AlwaysOn        bool    `json:"alwaysOn"`
	StartHour       int     `json:"startHour"`
	EndHour         int     `json:"endHour"`
	Days            []int   `json:"days"`
	PauseWhenGaming bool    `json:"pauseWhenGaming"`
	MaxTempC        float64 `json:"maxTempC"`
	MaxPowerPercent float64 `json:"maxPowerPercent"`
	VramShare       float64 `json:"vramShare"`
	DiskGb          float64 `json:"diskGb"`
	StartWithSystem bool    `json:"startWithSystem"`
}

func defaultSchedule() Schedule {
	return Schedule{AlwaysOn: true, StartHour: 9, EndHour: 23, Days: []int{1, 2, 3, 4, 5, 6, 7}, MaxTempC: 83, MaxPowerPercent: 0.8, VramShare: 0.9, DiskGb: 40}
}

// open says whether the schedule lets buyers in right now (local time of this computer).
func (s Schedule) open(now time.Time) bool {
	if s.AlwaysOn {
		return true
	}
	wd := int(now.Weekday())
	if wd == 0 {
		wd = 7
	}
	day := false
	for _, d := range s.Days {
		if d == wd {
			day = true
		}
	}
	h := now.Hour()
	return day && h >= s.StartHour && h < s.EndHour
}

// ── live GPU numbers ───────────────────────────────────────────────────────

type liveGpu struct {
	Name         string  `json:"name"`
	VramTotalGb  float64 `json:"vramTotalGb"`
	VramUsedGb   float64 `json:"vramUsedGb"`
	Utilization  float64 `json:"utilization"`  // 0..1
	TemperatureC float64 `json:"temperatureC"` // 0 when the system does not tell
	PowerW       float64 `json:"powerW"`
	PowerLimitW  float64 `json:"powerLimitW"`
	BandwidthGbs float64 `json:"bandwidthGbs"`
}

var ioregNum = regexp.MustCompile(`"([^"]+)"=(\d+)`)

func readLiveGpu() liveGpu {
	g := detectGpu()
	l := liveGpu{Name: g.Name, VramTotalGb: g.VramTotalGb, BandwidthGbs: g.BandwidthGbs}
	if out, err := nvidiaCommand("--query-gpu=utilization.gpu,memory.used,memory.total,temperature.gpu,power.draw,power.limit", "--format=csv,noheader,nounits").Output(); err == nil {
		f := strings.Split(strings.Split(strings.TrimSpace(string(out)), "\n")[0], ",")
		num := func(i int) float64 {
			if i >= len(f) {
				return 0
			}
			v, _ := strconv.ParseFloat(strings.TrimSpace(f[i]), 64)
			return v
		}
		l.Utilization, l.VramUsedGb, l.VramTotalGb = num(0)/100, num(1)/1024, num(2)/1024
		l.TemperatureC, l.PowerW, l.PowerLimitW = num(3), num(4), num(5)
		return l
	}
	if runtime.GOOS == "darwin" {
		if out, err := exec.Command("ioreg", "-r", "-d", "1", "-c", "IOAccelerator").Output(); err == nil {
			for _, m := range ioregNum.FindAllStringSubmatch(string(out), -1) {
				v, _ := strconv.ParseFloat(m[2], 64)
				switch m[1] {
				case "Device Utilization %":
					l.Utilization = v / 100
				case "In use system memory":
					l.VramUsedGb = v / (1 << 30)
				}
			}
		}
	}
	return l
}

// ── job log ────────────────────────────────────────────────────────────────

func (a *agent) jobsPath() string { return filepath.Join(homeDir(), "jobs.jsonl") }

func (a *agent) loadJobs() {
	cutoff := time.Now().AddDate(0, 0, -31)
	for _, path := range []string{a.jobsPath() + ".1", a.jobsPath()} {
		f, err := os.Open(path)
		if err != nil {
			continue
		}
		scan := bufio.NewScanner(f)
		scan.Buffer(make([]byte, 64*1024), 1<<20)
		for scan.Scan() {
			var j Job
			if json.Unmarshal(scan.Bytes(), &j) == nil && j.At.After(cutoff) {
				a.jobs = append(a.jobs, j)
				if len(a.jobs) > 20000 {
					a.jobs = a.jobs[len(a.jobs)-20000:]
				}
			}
		}
		_ = f.Close()
	}
}

func (a *agent) record(j Job) {
	a.mu.Lock()
	a.jobs = append(a.jobs, j)
	if len(a.jobs) > 20000 {
		a.jobs = a.jobs[len(a.jobs)-20000:]
	}
	defer a.mu.Unlock()
	path := a.jobsPath()
	if st, err := os.Stat(path); err == nil && st.Size() >= 5<<20 {
		if err := os.Rename(path, path+".1"); err != nil {
			return
		}
	}
	b, _ := json.Marshal(j)
	if f, err := os.OpenFile(path, os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o600); err == nil {
		_, _ = f.Write(append(b, '\n'))
		_ = f.Close()
	}
}

// ── snapshot ───────────────────────────────────────────────────────────────

func (a *agent) snapshot() map[string]any {
	a.mu.Lock()
	jobs := append([]Job(nil), a.jobs...)
	now := time.Now()
	load := a.loadLocked(now)
	status := "serving"
	if a.paused {
		status = "paused"
	} else if a.ws == nil {
		status = "offline"
	} else if !a.cfg.Schedule.open(now) {
		status = "paused"
	} else if load.Running == 0 {
		status = "idle"
	}
	pid, tokSec, cfg, pilot := a.providerID, a.tokSec, a.cfg, !a.pilotOff
	a.mu.Unlock()

	day := func(t time.Time) string { return t.Format("2006-01-02") }
	type agg struct {
		usd, tokens float64
		jobs        int
	}
	byDay := map[string]*agg{}
	for _, j := range jobs {
		k := day(j.At)
		if byDay[k] == nil {
			byDay[k] = &agg{}
		}
		byDay[k].usd += j.USD
		byDay[k].tokens += float64(j.Tokens)
		byDay[k].jobs++
	}
	history := []map[string]any{}
	for i := 29; i >= 0; i-- {
		d := now.AddDate(0, 0, -i)
		g := byDay[day(d)]
		if g == nil {
			g = &agg{}
		}
		history = append(history, map[string]any{"day": day(d), "usd": g.usd, "tokensM": g.tokens / 1e6, "jobs": g.jobs})
	}
	recent := []map[string]any{}
	for i := len(jobs) - 1; i >= 0 && len(recent) < 100; i-- {
		j := jobs[i]
		cap := "chat"
		if strings.Contains(j.Path, "embeddings") {
			cap = "embed"
		}
		recent = append(recent, map[string]any{"at": j.At, "capability": cap, "model": j.Model, "buyer": "via dynamis", "tokens": j.Tokens, "seconds": j.Seconds, "usd": j.USD, "receiptOk": false})
	}
	models := []map[string]any{}
	// Engine fields are published once, before the first tunnel is opened.
	a.mu.Lock()
	engineTag := a.engineTag
	startedEngine := a.engine != ""
	a.mu.Unlock()
	if startedEngine {
		models = append(models, a.engineModels()...)
	}
	base := strings.Replace(strings.Replace(strings.TrimSuffix(cfg.Server, "/v1/tunnel"), "wss://", "https://", 1), "ws://", "http://", 1)
	snap := map[string]any{
		"demo": false, "pilot": pilot, "status": status, "gpu": readLiveGpu(), "history": history, "jobs": recent, "payouts": []any{},
		"models": models, "schedule": cfg.Schedule, "reputation": map[string]any{"checksPassed": 0, "checksTotal": 0, "uptime30d": 0, "deliveries30d": len(jobs)},
		"wallet": cfg.Wallet, "hub": base, "publicUrl": "", "measuredTokPerSec": nil, "electricityPerKwh": cfg.ElectricityPerKwh,
		"tariffs": []map[string]any{{"capability": "chat", "unitKey": "unit.per_m_out", "price": cfg.PricePerMOut, "recommendedLow": 0.05, "recommendedHigh": 0.15, "marketReference": 0.04, "enabled": true}},
		"agent":   version, "engine": engineTag, "provider": pid, "providerName": publicName(pid), "load": load,
	}
	if pid != "" {
		snap["publicUrl"] = base + "/p/" + pid + "/"
	}
	if tokSec > 0 {
		snap["measuredTokPerSec"] = tokSec
	}
	return snap
}

// ── server ─────────────────────────────────────────────────────────────────

func appToken(dir string) string {
	p := filepath.Join(dir, "app-token")
	if b, err := os.ReadFile(p); err == nil && len(strings.TrimSpace(string(b))) >= 32 {
		return strings.TrimSpace(string(b))
	}
	b := make([]byte, 24)
	_, _ = rand.Read(b)
	t := hex.EncodeToString(b)
	_ = os.WriteFile(p, []byte(t), 0o600)
	return t
}

func (a *agent) serveLocal() {
	token := appToken(homeDir())
	mux := http.NewServeMux()
	auth := func(h http.HandlerFunc) http.HandlerFunc {
		return func(w http.ResponseWriter, r *http.Request) {
			got := strings.TrimPrefix(r.Header.Get("Authorization"), "Bearer ")
			if subtle.ConstantTimeCompare([]byte(got), []byte(token)) != 1 {
				http.Error(w, `{"error":"token"}`, http.StatusUnauthorized)
				return
			}
			w.Header().Set("Content-Type", "application/json")
			h(w, r)
		}
	}
	mux.HandleFunc("GET /v1/snapshot", auth(func(w http.ResponseWriter, r *http.Request) {
		_ = json.NewEncoder(w).Encode(a.snapshot())
	}))
	mux.HandleFunc("POST /v1/status", auth(func(w http.ResponseWriter, r *http.Request) {
		var b struct{ Status string }
		if json.NewDecoder(http.MaxBytesReader(w, r.Body, 4096)).Decode(&b) != nil ||
			(b.Status != "serving" && b.Status != "paused" && b.Status != "offline") {
			http.Error(w, `{"error":"bad status"}`, http.StatusBadRequest)
			return
		}
		a.mu.Lock()
		a.paused = b.Status == "paused" || b.Status == "offline"
		a.cfg.Paused = a.paused
		err := saveConfig(homeDir(), a.cfg)
		a.mu.Unlock()
		if err != nil {
			http.Error(w, `{"error":"could not save settings"}`, http.StatusInternalServerError)
			return
		}
		go func() { _ = a.send(a.state()) }() // the market learns at once, not at the next 30-second state
		_, _ = w.Write([]byte(`{"ok":true}`))
	}))
	mux.HandleFunc("POST /v1/wallet", auth(func(w http.ResponseWriter, r *http.Request) {
		var b struct{ Wallet string }
		if json.NewDecoder(http.MaxBytesReader(w, r.Body, 4096)).Decode(&b) != nil || (b.Wallet != "" && !walletRe.MatchString(b.Wallet)) {
			http.Error(w, `{"error":"not an address on Base"}`, http.StatusBadRequest)
			return
		}
		a.mu.Lock()
		a.cfg.Wallet = b.Wallet
		err := saveConfig(homeDir(), a.cfg)
		a.mu.Unlock()
		if err != nil {
			http.Error(w, `{"error":"could not save settings"}`, http.StatusInternalServerError)
			return
		}
		go func() { _ = a.send(a.state()) }()
		_, _ = w.Write([]byte(`{"ok":true}`))
	}))
	mux.HandleFunc("GET /{$}", func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		w.Header().Set("Content-Security-Policy", "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'")
		w.Header().Set("X-Frame-Options", "DENY")
		w.Header().Set("Cache-Control", "no-store")
		_, _ = w.Write(panelHTML)
	})
	mux.HandleFunc("POST /v1/tariffs", auth(func(w http.ResponseWriter, r *http.Request) {
		var b struct {
			Capability string
			Price      float64
		}
		if json.NewDecoder(http.MaxBytesReader(w, r.Body, 4096)).Decode(&b) != nil || b.Price < 0 || b.Price > 100 {
			http.Error(w, `{"error":"bad tariff"}`, http.StatusBadRequest)
			return
		}
		a.mu.Lock()
		if strings.HasPrefix(b.Capability, "gpu.chat") || b.Capability == "chat" {
			a.cfg.PricePerMOut = b.Price
		}
		err := saveConfig(homeDir(), a.cfg)
		a.mu.Unlock()
		if err != nil {
			http.Error(w, `{"error":"could not save settings"}`, http.StatusInternalServerError)
			return
		}
		_, _ = w.Write([]byte(`{"ok":true}`))
	}))
	mux.HandleFunc("POST /v1/schedule", auth(func(w http.ResponseWriter, r *http.Request) {
		var s Schedule
		if json.NewDecoder(http.MaxBytesReader(w, r.Body, 8192)).Decode(&s) != nil || s.StartHour < 0 || s.StartHour > 23 || s.EndHour < 1 || s.EndHour > 24 || (!s.AlwaysOn && s.StartHour >= s.EndHour) {
			http.Error(w, `{"error":"bad schedule"}`, http.StatusBadRequest)
			return
		}
		a.mu.Lock()
		a.cfg.Schedule = s
		err := saveConfig(homeDir(), a.cfg)
		a.mu.Unlock()
		if err != nil {
			http.Error(w, `{"error":"could not save settings"}`, http.StatusInternalServerError)
			return
		}
		_, _ = w.Write([]byte(`{"ok":true}`))
	}))
	ln, err := net.Listen("tcp", localAddr)
	if err != nil {
		return // another agent already runs here; the tunnel still works
	}
	// Only requests addressed to this computer by name: a page on another site cannot rebind a name to 127.0.0.1.
	guard := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if !localHostOK(r) {
			http.Error(w, "forbidden", http.StatusForbidden)
			return
		}
		mux.ServeHTTP(w, r)
	})
	srv := &http.Server{Handler: guard, ReadHeaderTimeout: 5 * time.Second, ReadTimeout: 10 * time.Second, WriteTimeout: 25 * time.Second, IdleTimeout: 30 * time.Second}
	_ = srv.Serve(ln)
}
