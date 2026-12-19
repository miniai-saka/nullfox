#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Optional local interoperability checks. Refuses to run in GitHub Actions."""
import argparse
import base64
import hashlib
import http.client
import json
import os
from pathlib import Path
import queue
import socket
import ssl
import struct
import subprocess
import sys
import threading
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
HELPER = None

def exact(stream, count):
    data = b''
    while len(data) < count:
        chunk = stream.recv(count - len(data))
        if not chunk: raise OSError('Unexpected EOF')
        data += chunk
    return data

def socks(ready, host, port):
    stream = socket.create_connection(('127.0.0.1', ready['port']), timeout=40)
    stream.sendall(bytes([5, 1, 2]))
    if exact(stream, 2) != bytes([5, 2]): raise OSError('SOCKS method failed')
    user, token = b'nullfox', ready['token'].encode()
    stream.sendall(bytes([1, len(user)]) + user + bytes([len(token)]) + token)
    if exact(stream, 2) != bytes([1, 0]): raise OSError('SOCKS authentication failed')
    name = host.encode('idna')
    stream.sendall(bytes([5, 1, 0, 3, len(name)]) + name + struct.pack('>H', port))
    reply = exact(stream, 4)
    if reply[1] != 0: stream.close(); raise OSError('Tunnel CONNECT failed')
    length = {1: 4, 4: 16}.get(reply[3])
    if length is None: length = exact(stream, 1)[0]
    exact(stream, length + 2)
    return stream

def https(ready, host, path):
    stream = ssl.create_default_context().wrap_socket(socks(ready, host, 443), server_hostname=host)
    with stream:
        stream.sendall(f'GET {path} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\nAccept-Encoding: identity\r\n\r\n'.encode())
        response = http.client.HTTPResponse(stream); response.begin()
        if response.status != 200: raise OSError('Unexpected HTTP status')
        return response.read()

def websocket(ready):
    host = 'ws.postman-echo.com'
    with ssl.create_default_context().wrap_socket(socks(ready, host, 443), server_hostname=host) as stream:
        key = base64.b64encode(os.urandom(16)).decode()
        stream.sendall(f'GET /raw HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n'.encode())
        headers = b''
        while not headers.endswith(b'\r\n\r\n'):
            headers += exact(stream, 1)
            if len(headers) > 16384: raise OSError('Invalid WebSocket headers')
        expected = base64.b64encode(hashlib.sha1((key + '258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest())
        if b' 101 ' not in headers.split(b'\r\n')[0] or expected.lower() not in headers.lower(): raise OSError('WebSocket upgrade failed')
        body, mask = b'nullfox-tunnel-echo', os.urandom(4)
        stream.sendall(bytes([0x81, 0x80 | len(body)]) + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(body)))
        frame = exact(stream, 2)
        length = frame[1] & 127
        if frame[0] & 15 != 1 or length != len(body): raise OSError('Invalid echo frame')
        if exact(stream, length) != body: raise OSError('WSS payload mismatch')

def route_snapshot():
    if os.name == 'nt':
        command = ['powershell', '-NoProfile', '-Command', 'Get-NetRoute | Where-Object { $_.DestinationPrefix -in @("0.0.0.0/0","::/0") } | Sort-Object InterfaceIndex,DestinationPrefix,NextHop | Select-Object InterfaceIndex,DestinationPrefix,NextHop,RouteMetric | ConvertTo-Json -Compress']
    else: command = ['ip', '-j', 'route', 'show', 'table', 'all']
    return subprocess.check_output(command, stderr=subprocess.DEVNULL)

def start(profile):
    executable = HELPER
    for path in executable.parent.glob('nullfox-*'): path.chmod(0o755)
    process = subprocess.Popen([str(executable)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    events = queue.Queue()
    def read():
        for line in process.stdout:
            try: events.put(json.loads(line))
            except ValueError: events.put({'state':'error'})
        events.put({'state':'error'})
    threading.Thread(target=read, daemon=True).start()
    process.stdin.write(json.dumps(profile) + '\n'); process.stdin.flush()
    event = events.get(timeout=180)
    if event.get('state') != 'connected': process.kill(); raise OSError('VPN handshake failed')
    return process, event, events

def main():
    global HELPER
    if os.environ.get('GITHUB_ACTIONS') == 'true':
        print('Live VPN testing is restricted to the local environment.'); return 1
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profiles', type=Path, required=True, help='Local JSON profile file; never uploaded')
    parser.add_argument('--helper', type=Path, required=True, help='Path to nullfox-helper executable')
    args = parser.parse_args()
    HELPER = args.helper.resolve()
    profiles = json.loads(args.profiles.read_text(encoding='utf-8-sig'))
    baseline = urllib.request.urlopen('https://api.ipify.org?format=json', timeout=30).read()
    before = route_snapshot()
    failed = False
    for index, profile in enumerate(profiles):
        label = 'IKEv2' if profile.get('protocol') == 'ikev2' else 'L2TP'
        stage = 'handshake'
        process = None
        try:
            # Resolve the endpoint before leak checks, so bootstrap DNS is explicit.
            profile['endpointAddress'] = socket.getaddrinfo(profile['server'], 500, socket.AF_INET, socket.SOCK_DGRAM)[0][4][0]
            profile.update(childRekeySeconds=60, ikeRekeySeconds=300, diagnostics=True)
            process, ready, events = start(profile)
            stage = 'public IP and tunneled DNS'
            value = https(ready, 'api.ipify.org', '/?format=json')
            if json.loads(value)['ip'] == json.loads(baseline)['ip']: raise OSError('Unchanged egress')
            stage = 'WSS echo'; websocket(ready)
            stage = 'ICMP forwarding'
            diagnostic = events.get(timeout=15)
            if diagnostic.get('state') != 'icmp-pass': raise OSError('ICMP echo did not complete')
            stage = 'sustained transfer'
            started = time.monotonic()
            body = https(ready, 'speed.cloudflare.com', '/__down?bytes=1048576')
            if len(body) != 1048576: raise OSError('Transfer size mismatch')
            rate = round(len(body) * 8 / max(time.monotonic() - started, .001) / 1_000_000, 2)
            stage = 'rekey continuity'; time.sleep(70)
            https(ready, 'api.ipify.org', '/?format=json')
            stage = 'OS route preservation'
            if route_snapshot() != before: raise OSError('OS routes changed')
            print(f'{label}: handshake, changed public IP, tunneled hostname resolution, WSS echo, ICMP, rekey continuity, unchanged OS routes passed; transfer {rate} Mbps.')
        except Exception:
            failed = True; print(f'{label}: FAILED at {stage}. Endpoint details suppressed.')
        finally:
            if process:
                try: process.stdin.write('stop\n'); process.stdin.flush(); process.stdin.close(); process.wait(timeout=10)
                except Exception: process.kill()
    print('Browser DNS/WebRTC leak checks run separately against the built browser. Packet-capture verification is a separate check.')
    return 1 if failed else 0

if __name__ == '__main__':
    try: sys.exit(main())
    except Exception: print('Private interoperability test could not run. Details suppressed.'); sys.exit(1)
