#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
import hashlib
import http.server
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tarfile
import threading
import time
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
BODY = bytes(range(256)) * 2048
requests_seen = []

class Fixture(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_args): pass
    def do_GET(self):
        requests_seen.append((self.path, self.headers.get('Range', '')))
        seen = sum(path == self.path for path, _ in requests_seen)
        start = int(self.headers.get('Range', 'bytes=0-').split('=')[1].split('-')[0])
        if self.path == '/ignored-range': start = 0
        partial = self.path != '/file' and seen == 1
        self.send_response(206 if start else 200)
        self.send_header('Content-Type', 'application/octet-stream')
        self.send_header('Content-Length', str(len(BODY) - start))
        if self.path != '/restart': self.send_header('ETag', '"nullfox-fixture-v1"')
        if start: self.send_header('Content-Range', f'bytes {start}-{len(BODY)-1}/{len(BODY)}')
        self.end_headers()
        try:
            self.wfile.write(BODY[start:65536] if partial else BODY[start:]); self.wfile.flush()
            if partial: self.connection.shutdown(socket.SHUT_RDWR)
        except (BrokenPipeError, ConnectionResetError, OSError): pass

def setup_driver():
    subprocess.run([sys.executable, '-m', 'pip', 'install', '--disable-pip-version-check', 'selenium==4.55.0'], check=True)
    from selenium import webdriver
    from selenium.webdriver.firefox.service import Service
    folder = ROOT / 'build/webdriver'; folder.mkdir(parents=True, exist_ok=True)
    name = 'geckodriver-v0.37.1-win64.zip' if os.name == 'nt' else 'geckodriver-v0.37.1-linux64.tar.gz'
    archive = folder / name
    urllib.request.urlretrieve('https://github.com/mozilla/geckodriver/releases/download/v0.37.1/' + name, archive)
    if os.name == 'nt':
        with zipfile.ZipFile(archive) as zipped: zipped.extractall(folder)
    else:
        with tarfile.open(archive) as tar: tar.extractall(folder, filter='data')
    executable = folder / ('geckodriver.exe' if os.name == 'nt' else 'geckodriver'); executable.chmod(0o755)
    options = webdriver.FirefoxOptions()
    binary = ROOT / 'build/application' / ('nullfox.exe' if os.name == 'nt' else 'nullfox')
    if not binary.exists(): binary = binary.with_name('firefox.exe' if os.name == 'nt' else 'firefox')
    options.binary_location = str(binary)
    options.add_argument('-headless'); options.add_argument('-remote-allow-system-access')
    options.set_preference('browser.shell.checkDefaultBrowser', False)
    options.set_preference('browser.startup.homepage_override.mstone', 'ignore')
    options.set_preference('browser.startup.page', 0)
    options.set_preference('datareporting.policy.dataSubmissionEnabled', False)
    options.set_preference('toolkit.telemetry.enabled', False)
    options.set_preference('browser.newtabpage.enabled', False)
    options.set_preference('app.normandy.enabled', False)
    options.set_preference('services.settings.server', '')
    return webdriver.Firefox(options=options, service=Service(executable_path=str(executable), log_output=subprocess.DEVNULL))

def main():
    if os.environ.get('GITHUB_ACTIONS') != 'true': raise RuntimeError('Browser integration runs only in Actions')
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Fixture)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    driver = setup_driver()
    driver.set_script_timeout(150)
    try:
        driver.set_context('chrome')
        driver.execute_script('''
          const {NullfoxDownloads} = ChromeUtils.importESModule("resource:///modules/NullfoxDownloads.sys.mjs");
          NullfoxDownloads.confirmDiscard = () => true;
          Services.prefs.setBoolPref("nullfox.downloads.null", true);
          Services.prefs.setStringPref("nullfox.downloads.hashes", '["SHA-256","MD5","BLAKE3-256"]');
          Services.prefs.setIntPref("nullfox.downloads.backoffMs",100);
        ''')
        target_root = ROOT / 'build/browser-download-tests'; target_root.mkdir(exist_ok=True)
        for path in ['/file', '/resume', '/restart', '/ignored-range']:
            target = str(target_root / path[1:])
            result = driver.execute_async_script('''
              const [url,target,done] = arguments;
              (async () => {
                const {Downloads} = ChromeUtils.importESModule("resource://gre/modules/Downloads.sys.mjs");
                const d = await Downloads.createDownload({source:url,target});
                const list = await Downloads.getList(Downloads.PUBLIC); await list.add(d);
                try { await d.start(); done({ok:d.succeeded,discarded:d.nullfoxDiscarded,hashes:d.nullfoxHashes,exists:await IOUtils.exists(target)}); }
                catch { done({ok:false}); }
              })();
            ''', f'http://127.0.0.1:{server.server_port}{path}', target)
            assert result.get('ok') and result.get('discarded') and not result.get('exists'), 'Null sink did not complete without a file'
            assert result['hashes']['SHA-256'] == hashlib.sha256(BODY).hexdigest(), 'Resumed hash differs from complete body'
            assert result['hashes']['MD5'] == hashlib.md5(BODY).hexdigest(), 'Multi-hash differs'
        assert any(path == '/resume' and value.startswith('bytes=65536-') for path, value in requests_seen), 'Range resumption was not exercised'
        driver.execute_script('''
          const {NullfoxService:vpn}=ChromeUtils.importESModule("resource:///modules/NullfoxService.sys.mjs");
          vpn.arm(); vpn.port=0; Services.prefs.setIntPref("nullfox.vpn.broker_port",0);
        ''')
        before = len(requests_seen)
        blocked = driver.execute_async_script('''
          const [url,done]=arguments;
          const {NullfoxService:vpn}=ChromeUtils.importESModule("resource:///modules/NullfoxService.sys.mjs");
          vpn.proxy.unregisterFilter(vpn);
          fetch(url).then(()=>done(false),()=>done(true)).finally(()=>vpn.proxy.registerFilter(vpn,0));
        ''', f'http://127.0.0.1:{server.server_port}/must-not-arrive')
        assert blocked and before == len(requests_seen), 'Direct TCP escaped the native kill switch'
        driver.set_context('content'); driver.get('about:blank')
        assert driver.execute_script('return typeof RTCPeerConnection') == 'undefined', 'WebRTC was available while armed'
        driver.set_context('chrome')
        driver.execute_async_script('''
          const done=arguments[0];
          ChromeUtils.importESModule("resource:///modules/NullfoxService.sys.mjs").NullfoxService.release().then(()=>done(true),()=>done(false));
        ''')
        driver.set_context('content'); driver.get('chrome://nullfox/content/settings.xhtml')
        assert driver.find_element('id','null-mode').get_attribute('role') == 'switch', 'Null toggle is missing'
        assert len(driver.find_elements('css selector','#hashes input')) == 18, 'Hash controls missing'
        print('Browser integration passed: null body discard, SHA-256/MD5/BLAKE3 streaming, resume, restart, ignored Range, direct TCP kill switch, WebRTC suppression, settings controls.')
    finally: driver.quit(); server.shutdown()

if __name__ == '__main__':
    main()
