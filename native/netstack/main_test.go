// SPDX-License-Identifier: MIT
package main

import (
	"io"
	"net"
	"net/netip"
	"testing"
)

func TestRoutesNeverAllowLoopbackOrIPv6(t *testing.T) {
	routes := []netip.Prefix{netip.MustParsePrefix("0.0.0.0/0")}
	for _, ip := range []string{"127.0.0.1", "::1", "2001:db8::1", "224.0.0.1", "0.0.0.0", "255.255.255.255"} {
		if allowed(netip.MustParseAddr(ip), routes) {
			t.Fatalf("forbidden address allowed: %s", ip)
		}
	}
	if !allowed(netip.MustParseAddr("192.0.2.1"), routes) {
		t.Fatal("IPv4 default route rejected")
	}
	split := []netip.Prefix{netip.MustParsePrefix("192.0.2.0/24")}
	if allowed(netip.MustParseAddr("198.51.100.1"), split) {
		t.Fatal("split route escaped")
	}
}

func TestSOCKSRejectsUnauthenticatedClients(t *testing.T) {
	server, client := net.Pipe()
	defer client.Close()
	done := make(chan error, 1)
	go func() { defer server.Close(); _, _, err := handshake(server, "secret"); done <- err }()
	_, _ = client.Write([]byte{5, 1, 0})
	var response [2]byte
	_, _ = io.ReadFull(client, response[:])
	if response != [2]byte{5, 255} || <-done == nil {
		t.Fatal("no-auth client accepted")
	}
}

func TestSOCKSRemoteDNSNameIsPreserved(t *testing.T) {
	server, client := net.Pipe()
	defer client.Close()
	done := make(chan struct{})
	go func() {
		defer server.Close()
		host, port, err := handshake(server, "token")
		if err != nil || host != "example.com" || port != 443 {
			t.Errorf("unexpected CONNECT result")
		}
		close(done)
	}()
	_, _ = client.Write([]byte{5, 1, 2})
	var response [2]byte
	_, _ = io.ReadFull(client, response[:])
	credentials := append([]byte{1, 7}, []byte("nullfox")...)
	credentials = append(credentials, 5)
	credentials = append(credentials, []byte("token")...)
	_, _ = client.Write(credentials)
	_, _ = io.ReadFull(client, response[:])
	request := append([]byte{5, 1, 0, 3, 11}, []byte("example.com")...)
	request = append(request, 1, 187)
	_, _ = client.Write(request)
	<-done
}
