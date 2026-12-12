package main

// A small RFC 6455 WebSocket client (text frames, ping/pong, close, fragmented reads), standard library only,
// so the agent ships as one file with no dependencies.

import (
	"bufio"
	"crypto/rand"
	"crypto/sha1"
	"crypto/tls"
	"encoding/base64"
	"encoding/binary"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"sync"
	"time"
)

type wsConn struct {
	conn net.Conn
	r    *bufio.Reader
	wmu  sync.Mutex
}

const wsGUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
const maxWSMessage = 2 << 20
const maxWSHandshake = 64 << 10

func wsDial(raw string) (*wsConn, error) {
	u, err := url.Parse(raw)
	if err != nil {
		return nil, err
	}
	host := u.Host
	var conn net.Conn
	d := &net.Dialer{Timeout: 15 * time.Second, KeepAlive: 30 * time.Second}
	switch u.Scheme {
	case "wss":
		if u.Port() == "" {
			host = net.JoinHostPort(u.Hostname(), "443")
		}
		conn, err = tls.DialWithDialer(d, "tcp", host, &tls.Config{ServerName: u.Hostname(), MinVersion: tls.VersionTLS12})
	case "ws":
		ip := net.ParseIP(u.Hostname())
		if u.Hostname() != "localhost" && (ip == nil || !ip.IsLoopback()) {
			return nil, errors.New("plain WebSocket is only accepted on loopback")
		}
		if u.Port() == "" {
			host = net.JoinHostPort(u.Hostname(), "80")
		}
		conn, err = d.Dial("tcp", host)
	default:
		return nil, fmt.Errorf("unsupported scheme %q", u.Scheme)
	}
	if err != nil {
		return nil, err
	}
	keyBytes := make([]byte, 16)
	_, _ = rand.Read(keyBytes)
	key := base64.StdEncoding.EncodeToString(keyBytes)
	path := u.RequestURI()
	req := "GET " + path + " HTTP/1.1\r\nHost: " + u.Host + "\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n" +
		"Sec-WebSocket-Key: " + key + "\r\nSec-WebSocket-Version: 13\r\nUser-Agent: dynamis-agent/" + version + "\r\n\r\n"
	_ = conn.SetDeadline(time.Now().Add(20 * time.Second))
	if _, err := conn.Write([]byte(req)); err != nil {
		conn.Close()
		return nil, err
	}
	handshake := &io.LimitedReader{R: conn, N: maxWSHandshake}
	r := bufio.NewReader(handshake)
	resp, err := http.ReadResponse(r, nil)
	if err != nil {
		conn.Close()
		return nil, err
	}
	if resp.StatusCode != http.StatusSwitchingProtocols {
		conn.Close()
		return nil, fmt.Errorf("server answered %s", resp.Status)
	}
	h := sha1.Sum([]byte(key + wsGUID))
	if resp.Header.Get("Sec-WebSocket-Accept") != base64.StdEncoding.EncodeToString(h[:]) {
		conn.Close()
		return nil, errors.New("bad Sec-WebSocket-Accept")
	}
	// Keep any frames buffered with the response, but remove the handshake limit.
	handshake.N = 1<<63 - 1
	_ = conn.SetDeadline(time.Time{})
	return &wsConn{conn: conn, r: r}, nil
}

func (c *wsConn) writeFrame(op byte, payload []byte) error {
	c.wmu.Lock()
	defer c.wmu.Unlock()
	hdr := []byte{0x80 | op}
	n := len(payload)
	switch {
	case n < 126:
		hdr = append(hdr, 0x80|byte(n))
	case n < 65536:
		hdr = append(hdr, 0x80|126, byte(n>>8), byte(n))
	default:
		b := make([]byte, 8)
		binary.BigEndian.PutUint64(b, uint64(n))
		hdr = append(append(hdr, 0x80|127), b...)
	}
	mask := make([]byte, 4)
	_, _ = rand.Read(mask)
	hdr = append(hdr, mask...)
	out := make([]byte, n)
	for i := range payload {
		out[i] = payload[i] ^ mask[i%4]
	}
	_ = c.conn.SetWriteDeadline(time.Now().Add(30 * time.Second))
	if _, err := c.conn.Write(append(hdr, out...)); err != nil {
		return err
	}
	return nil
}

func (c *wsConn) WriteText(b []byte) error { return c.writeFrame(0x1, b) }

// ReadMessage returns the next text or binary message, answering pings on the way.
func (c *wsConn) ReadMessage() ([]byte, error) {
	var msg []byte
	fragment := false
	for {
		_ = c.conn.SetReadDeadline(time.Now().Add(60 * time.Second))
		h := make([]byte, 2)
		if _, err := io.ReadFull(c.r, h); err != nil {
			return nil, err
		}
		fin, op := h[0]&0x80 != 0, h[0]&0x0f
		n := int64(h[1] & 0x7f)
		switch n {
		case 126:
			b := make([]byte, 2)
			if _, err := io.ReadFull(c.r, b); err != nil {
				return nil, err
			}
			n = int64(binary.BigEndian.Uint16(b))
		case 127:
			b := make([]byte, 8)
			if _, err := io.ReadFull(c.r, b); err != nil {
				return nil, err
			}
			n = int64(binary.BigEndian.Uint64(b))
		}
		if n < 0 || n > int64(maxWSMessage-len(msg)) || h[1]&0x80 != 0 || h[0]&0x70 != 0 {
			return nil, errors.New("invalid or oversized server frame")
		}
		if op >= 8 && (!fin || n > 125) {
			return nil, errors.New("invalid control frame")
		}
		p := make([]byte, n)
		if _, err := io.ReadFull(c.r, p); err != nil {
			return nil, err
		}
		switch op {
		case 0x8:
			if len(p) >= 2 {
				return nil, fmt.Errorf("server closed the tunnel (%d): %s", binary.BigEndian.Uint16(p), p[2:])
			}
			return nil, io.EOF
		case 0x9:
			_ = c.writeFrame(0xA, p)
			continue
		case 0xA:
			continue
		case 0:
			if !fragment {
				return nil, errors.New("unexpected continuation")
			}
		case 1, 2:
			if fragment {
				return nil, errors.New("unfinished message")
			}
		default:
			return nil, errors.New("unknown frame opcode")
		}
		fragment = !fin
		msg = append(msg, p...)
		if fin {
			return msg, nil
		}
	}
}

func (c *wsConn) Close() error {
	_ = c.writeFrame(0x8, []byte{0x03, 0xe8})
	return c.conn.Close()
}
