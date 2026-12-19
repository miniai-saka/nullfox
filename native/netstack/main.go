// SPDX-License-Identifier: MIT
package main

import (
	"context"
	"crypto/subtle"
	"encoding/binary"
	"encoding/json"
	"errors"
	"golang.org/x/net/icmp"
	"golang.org/x/net/ipv4"
	"io"
	"net"
	"net/netip"
	"os"
	"strconv"
	"sync"
	"time"

	"golang.zx2c4.com/wireguard/tun/netstack"
)

type configuration struct {
	Address     string   `json:"address"`
	DNS         []string `json:"dns"`
	MTU         int      `json:"mtu"`
	Token       string   `json:"token"`
	Routes      []string `json:"routes"`
	Diagnostics bool     `json:"diagnostics"`
}

type dialer interface {
	LookupContextHost(context.Context, string) ([]string, error)
	DialContext(context.Context, string, string) (net.Conn, error)
}

var copyPool = sync.Pool{New: func() any { b := make([]byte, 128*1024); return &b }}

func run() error {
	var config configuration
	if err := json.Unmarshal([]byte(os.Getenv("NULLFOX_NET_CONFIG")), &config); err != nil {
		return err
	}
	_ = os.Unsetenv("NULLFOX_NET_CONFIG")
	address, err := netip.ParseAddr(config.Address)
	if err != nil || !address.Is4() || config.MTU < 576 || config.MTU > 1400 || len(config.Token) != 64 {
		return errors.New("invalid configuration")
	}
	var dns []netip.Addr
	for _, value := range config.DNS {
		ip, err := netip.ParseAddr(value)
		if err != nil || !ip.Is4() {
			return errors.New("invalid DNS")
		}
		dns = append(dns, ip)
	}
	if len(dns) == 0 {
		return errors.New("no tunnel DNS")
	}
	var routes []netip.Prefix
	for _, value := range config.Routes {
		prefix, err := netip.ParsePrefix(value)
		if err != nil || !prefix.Addr().Is4() {
			return errors.New("invalid route")
		}
		routes = append(routes, prefix)
	}
	tun, stack, err := netstack.CreateNetTUN([]netip.Addr{address}, dns, config.MTU)
	if err != nil {
		return err
	}
	defer tun.Close()
	listener, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		return err
	}
	defer listener.Close()
	errorsOut := make(chan error, 3)
	go func() {
		var frame [4]byte
		packet := make([]byte, 65536)
		for {
			if _, err := io.ReadFull(os.Stdin, frame[:]); err != nil {
				errorsOut <- err
				return
			}
			length := int(binary.BigEndian.Uint32(frame[:]))
			if length < 20 || length > 65535 {
				errorsOut <- errors.New("invalid frame")
				return
			}
			if _, err := io.ReadFull(os.Stdin, packet[:length]); err != nil {
				errorsOut <- err
				return
			}
			if _, err := tun.Write([][]byte{packet[:length]}, 0); err != nil {
				errorsOut <- err
				return
			}
		}
	}()
	go func() {
		packet := make([]byte, 65536)
		var frame [4]byte
		var sizes [1]int
		for {
			if _, err := tun.Read([][]byte{packet}, sizes[:], 0); err != nil {
				errorsOut <- err
				return
			}
			binary.BigEndian.PutUint32(frame[:], uint32(sizes[0]))
			if err := writeAll(os.Stdout, frame[:]); err != nil {
				errorsOut <- err
				return
			}
			if err := writeAll(os.Stdout, packet[:sizes[0]]); err != nil {
				errorsOut <- err
				return
			}
		}
	}()
	// Only this listener uses the host network; destination and DNS sockets live in gVisor.
	go func() {
		limit := make(chan struct{}, 512)
		for {
			client, err := listener.Accept()
			if err != nil {
				errorsOut <- err
				return
			}
			select {
			case limit <- struct{}{}:
				go func() { defer func() { <-limit }(); serve(client, stack, config.Token, routes) }()
			default:
				client.Close()
			}
		}
	}()
	if err := json.NewEncoder(os.Stderr).Encode(map[string]any{"state": "connected", "port": listener.Addr().(*net.TCPAddr).Port, "token": config.Token}); err != nil {
		return err
	}
	if config.Diagnostics {
		go probeICMP(stack)
	}
	return <-errorsOut
}

func probeICMP(stack dialer) {
	passed := false
	defer func() {
		state := "icmp-fail"
		if passed {
			state = "icmp-pass"
		}
		_ = json.NewEncoder(os.Stderr).Encode(map[string]string{"state": state})
	}()
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	conn, err := stack.DialContext(ctx, "ping4", "1.1.1.1")
	if err != nil {
		return
	}
	defer conn.Close()
	_ = conn.SetReadDeadline(time.Now().Add(10 * time.Second))
	packet, err := (&icmp.Message{Type: ipv4.ICMPTypeEcho, Code: 0, Body: &icmp.Echo{ID: 1, Seq: 1, Data: []byte("nullfox-icmp")}}).Marshal(nil)
	if err != nil {
		return
	}
	if _, err = conn.Write(packet); err != nil {
		return
	}
	buffer := make([]byte, 2048)
	count, err := conn.Read(buffer)
	if err != nil {
		return
	}
	message, err := icmp.ParseMessage(1, buffer[:count])
	if err != nil || message.Type != ipv4.ICMPTypeEchoReply {
		return
	}
	echo, ok := message.Body.(*icmp.Echo)
	passed = ok && string(echo.Data) == "nullfox-icmp"
}

func writeAll(writer io.Writer, data []byte) error {
	for len(data) > 0 {
		count, err := writer.Write(data)
		if err != nil {
			return err
		}
		if count == 0 {
			return io.ErrShortWrite
		}
		data = data[count:]
	}
	return nil
}

func allowed(ip netip.Addr, routes []netip.Prefix) bool {
	if !ip.Is4() || ip.IsLoopback() || ip.IsMulticast() || ip.IsUnspecified() || ip == netip.MustParseAddr("255.255.255.255") {
		return false
	}
	for _, route := range routes {
		if route.Contains(ip) {
			return true
		}
	}
	return false
}

func handshake(client net.Conn, token string) (string, uint16, error) {
	var header [4]byte
	if _, err := io.ReadFull(client, header[:2]); err != nil {
		return "", 0, err
	}
	if header[0] != 5 || header[1] == 0 {
		return "", 0, errors.New("invalid SOCKS version")
	}
	methods := make([]byte, int(header[1]))
	if _, err := io.ReadFull(client, methods); err != nil {
		return "", 0, err
	}
	auth := false
	for _, method := range methods {
		auth = auth || method == 2
	}
	if !auth {
		_ = writeAll(client, []byte{5, 255})
		return "", 0, errors.New("authentication required")
	}
	if err := writeAll(client, []byte{5, 2}); err != nil {
		return "", 0, err
	}
	if _, err := io.ReadFull(client, header[:2]); err != nil {
		return "", 0, err
	}
	if header[0] != 1 || header[1] == 0 {
		return "", 0, errors.New("invalid authentication")
	}
	user := make([]byte, int(header[1]))
	if _, err := io.ReadFull(client, user); err != nil {
		return "", 0, err
	}
	if _, err := io.ReadFull(client, header[:1]); err != nil {
		return "", 0, err
	}
	password := make([]byte, int(header[0]))
	if _, err := io.ReadFull(client, password); err != nil {
		return "", 0, err
	}
	if string(user) != "nullfox" || subtle.ConstantTimeCompare(password, []byte(token)) != 1 {
		_ = writeAll(client, []byte{1, 1})
		return "", 0, errors.New("invalid credentials")
	}
	if err := writeAll(client, []byte{1, 0}); err != nil {
		return "", 0, err
	}
	if _, err := io.ReadFull(client, header[:]); err != nil {
		return "", 0, err
	}
	if header[0] != 5 || header[1] != 1 || header[2] != 0 {
		return "", 0, errors.New("only CONNECT is supported")
	}
	var host string
	switch header[3] {
	case 1:
		var address [4]byte
		if _, err := io.ReadFull(client, address[:]); err != nil {
			return "", 0, err
		}
		host = netip.AddrFrom4(address).String()
	case 3:
		if _, err := io.ReadFull(client, header[:1]); err != nil {
			return "", 0, err
		}
		if header[0] == 0 {
			return "", 0, errors.New("empty host")
		}
		domain := make([]byte, int(header[0]))
		if _, err := io.ReadFull(client, domain); err != nil {
			return "", 0, err
		}
		host = string(domain)
	default:
		return "", 0, errors.New("IPv6 destinations are unavailable on this IPv4 tunnel")
	}
	if _, err := io.ReadFull(client, header[:2]); err != nil {
		return "", 0, err
	}
	port := binary.BigEndian.Uint16(header[:2])
	if port == 0 {
		return "", 0, errors.New("invalid port")
	}
	return host, port, nil
}

func serve(client net.Conn, stack dialer, token string, routes []netip.Prefix) {
	defer client.Close()
	_ = client.SetDeadline(time.Now().Add(30 * time.Second))
	host, port, err := handshake(client, token)
	if err != nil {
		return
	}
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()
	addresses, err := stack.LookupContextHost(ctx, host)
	if err != nil {
		_ = writeAll(client, []byte{5, 4, 0, 1, 0, 0, 0, 0, 0, 0})
		return
	}
	var remote net.Conn
	for _, text := range addresses {
		ip, err := netip.ParseAddr(text)
		if err != nil || !allowed(ip, routes) {
			continue
		}
		remote, err = stack.DialContext(ctx, "tcp4", net.JoinHostPort(ip.String(), strconv.Itoa(int(port))))
		if err == nil {
			break
		}
	}
	if remote == nil {
		_ = writeAll(client, []byte{5, 5, 0, 1, 0, 0, 0, 0, 0, 0})
		return
	}
	defer remote.Close()
	if err := writeAll(client, []byte{5, 0, 0, 1, 0, 0, 0, 0, 0, 0}); err != nil {
		return
	}
	_ = client.SetDeadline(time.Time{})
	done := make(chan struct{})
	copyTo := func(to, from net.Conn) {
		buf := copyPool.Get().(*[]byte)
		_, _ = io.CopyBuffer(to, from, *buf)
		copyPool.Put(buf)
		if half, ok := to.(interface{ CloseWrite() error }); ok {
			_ = half.CloseWrite()
		}
	}
	go func() { copyTo(remote, client); close(done) }()
	copyTo(client, remote)
	_ = client.SetDeadline(time.Now())
	_ = remote.SetDeadline(time.Now())
	<-done
}

func main() {
	if run() != nil {
		os.Exit(1)
	}
}
