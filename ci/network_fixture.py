# SPDX-License-Identifier: MIT
"""Loopback-only SOCKS and TLS/WebSocket fixtures; no live VPN endpoints."""
import base64
import hashlib
import http.server
from pathlib import Path
import secrets
import select
import shutil
import socket
import socketserver
import ssl
import struct
import subprocess
import threading


def openssl_path():
    executable = shutil.which('openssl')
    fallback = Path(r'C:\Program Files\Git\usr\bin\openssl.exe')
    if not executable and fallback.is_file():
        executable = str(fallback)
    if not executable:
        raise RuntimeError('OpenSSL is required for the isolated TLS fixture')
    return executable


def check_tools():
    subprocess.run([openssl_path(), 'version'], check=True, timeout=15)


def read_exact(connection, size):
    value = bytearray()
    while len(value) < size:
        chunk = connection.recv(size - len(value))
        if not chunk:
            raise EOFError('Closed SOCKS connection')
        value.extend(chunk)
    return bytes(value)


class ThreadedTCPServer(socketserver.ThreadingTCPServer):
    daemon_threads = True


class NetworkFixture:
    host = 'nullfox-fixture.invalid'

    def __init__(self, folder, http_port):
        self.folder = Path(folder)
        self.http_port = http_port
        self.token = secrets.token_hex(32)
        self.destinations = []
        self.websocket_requests = []
        self.servers = []

    def __enter__(self):
        self.folder.mkdir(parents=True, exist_ok=True)
        config = self.folder / 'openssl.cnf'
        config.write_text('[req]\nprompt=no\ndistinguished_name=dn\nx509_extensions=v3\n'
                          '[dn]\nCN=Nullfox CI fixture CA\n[v3]\nbasicConstraints=critical,CA:TRUE,pathlen:0\n'
                          'keyUsage=critical,keyCertSign,cRLSign\n', encoding='ascii')
        cert = self.folder / 'ca.pem'
        key = self.folder / 'ca-key.pem'
        subprocess.run([openssl_path(), 'req', '-x509', '-newkey', 'rsa:2048', '-sha256', '-days', '2',
                        '-nodes', '-config', str(config), '-keyout', str(key), '-out', str(cert)],
                       check=True, capture_output=True, timeout=30)
        self.certificate = ''.join(line for line in cert.read_text().splitlines() if not line.startswith('---'))
        leaf_config = self.folder / 'server.cnf'
        leaf_config.write_text('[req]\nprompt=no\ndistinguished_name=dn\n'
                               f'[dn]\nCN={self.host}\n[v3]\nbasicConstraints=critical,CA:FALSE\n'
                               'keyUsage=critical,digitalSignature,keyEncipherment\n'
                               'extendedKeyUsage=serverAuth\n'
                               f'subjectAltName=DNS:{self.host},DNS:localhost,IP:127.0.0.1\n', encoding='ascii')
        leaf_key = self.folder / 'server-key.pem'
        leaf_cert = self.folder / 'server.pem'
        request = self.folder / 'server.csr'
        subprocess.run([openssl_path(), 'req', '-new', '-newkey', 'rsa:2048', '-nodes', '-config', str(leaf_config),
                        '-keyout', str(leaf_key), '-out', str(request)], check=True, capture_output=True, timeout=30)
        subprocess.run([openssl_path(), 'x509', '-req', '-in', str(request), '-CA', str(cert), '-CAkey', str(key),
                        '-CAcreateserial', '-days', '2', '-sha256', '-extfile', str(leaf_config), '-extensions', 'v3',
                        '-out', str(leaf_cert)], check=True, capture_output=True, timeout=30)
        fixture = self

        class WebSocket(http.server.BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'
            def log_message(self, *_args): pass

            def do_GET(self):
                if self.path == '/probe':
                    body = b'tls-probe-ok'
                    self.send_response(200)
                    self.send_header('Content-Length', str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                fixture.websocket_requests.append(self.path)
                client_key = self.headers.get('Sec-WebSocket-Key', '')
                if self.headers.get('Upgrade', '').lower() != 'websocket' or not client_key:
                    self.send_error(400); return
                accept = base64.b64encode(hashlib.sha1((client_key + '258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
                self.send_response(101)
                self.send_header('Upgrade', 'websocket')
                self.send_header('Connection', 'Upgrade')
                self.send_header('Sec-WebSocket-Accept', accept)
                self.end_headers()
                self.wfile.write(b'\x81\x0bnullfox-wss'); self.wfile.flush()
                self.connection.settimeout(5)
                try:
                    self.connection.recv(1024)
                    self.connection.sendall(b'\x88\x00')
                except OSError:
                    pass
                self.close_connection = True

        tls = http.server.ThreadingHTTPServer(('127.0.0.1', 0), WebSocket)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(leaf_cert, leaf_key)
        tls.socket = context.wrap_socket(tls.socket, server_side=True)
        self.tls_port = tls.server_port
        self.servers.append(tls)

        class Socks(socketserver.BaseRequestHandler):
            def handle(self):
                client = self.request
                client.settimeout(15)
                try:
                    version, count = read_exact(client, 2)
                    methods = read_exact(client, count)
                    if version != 5 or 2 not in methods:
                        client.sendall(b'\x05\xff'); return
                    client.sendall(b'\x05\x02')
                    auth_version, length = read_exact(client, 2)
                    user = read_exact(client, length)
                    password = read_exact(client, read_exact(client, 1)[0])
                    if auth_version != 1 or user != b'nullfox' or password != fixture.token.encode():
                        client.sendall(b'\x01\x01'); return
                    client.sendall(b'\x01\x00')
                    version, command, _reserved, kind = read_exact(client, 4)
                    if kind == 3:
                        host = read_exact(client, read_exact(client, 1)[0]).decode('ascii')
                    elif kind == 1:
                        host = socket.inet_ntop(socket.AF_INET, read_exact(client, 4))
                    elif kind == 4:
                        host = socket.inet_ntop(socket.AF_INET6, read_exact(client, 16))
                    else:
                        return
                    port = struct.unpack('!H', read_exact(client, 2))[0]
                    fixture.destinations.append((host, port, kind))
                    if version != 5 or command != 1 or host != fixture.host or port not in {fixture.http_port, fixture.tls_port}:
                        client.sendall(b'\x05\x02\x00\x01' + b'\x00' * 6); return
                    with socket.create_connection(('127.0.0.1', port), timeout=5) as remote:
                        client.sendall(b'\x05\x00\x00\x01' + b'\x00' * 6)
                        while True:
                            ready, _, _ = select.select([client, remote], [], [], 10)
                            if not ready:
                                return
                            for source in ready:
                                data = source.recv(65536)
                                if not data:
                                    return
                                (remote if source is client else client).sendall(data)
                except (OSError, EOFError, ValueError):
                    return

        socks = ThreadedTCPServer(('127.0.0.1', 0), Socks)
        self.socks_port = socks.server_address[1]
        self.servers.append(socks)
        for server in self.servers:
            threading.Thread(target=server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *_args):
        for server in reversed(self.servers):
            server.shutdown()
            server.server_close()
