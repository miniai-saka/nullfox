#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
import argparse
from datetime import datetime, timezone
import hashlib
import http.server
import json
import os
from pathlib import Path
import socket
import sys
import threading

ROOT = Path(__file__).resolve().parents[1]
BODY = bytes(range(256)) * 2048
requests_seen = []


def phase(message):
    print(f'{datetime.now(timezone.utc).isoformat(timespec="seconds")} {message}', flush=True)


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

def driver_configuration(application):
    from selenium import webdriver
    from selenium.webdriver.firefox.service import Service
    folder = ROOT / 'build/webdriver'
    executable = folder / ('geckodriver.exe' if os.name == 'nt' else 'geckodriver')
    options = webdriver.FirefoxOptions()
    binary = application / ('nullfox.exe' if os.name == 'nt' else 'nullfox')
    if not binary.exists(): binary = binary.with_name('firefox.exe' if os.name == 'nt' else 'firefox')
    options.binary_location = str(binary)
    options.add_argument('-headless')
    options.set_preference('browser.shell.checkDefaultBrowser', False)
    options.set_preference('browser.startup.homepage_override.mstone', 'ignore')
    options.set_preference('browser.startup.page', 0)
    options.set_preference('datareporting.policy.dataSubmissionEnabled', False)
    options.set_preference('toolkit.telemetry.enabled', False)
    options.set_preference('browser.newtabpage.enabled', False)
    options.set_preference('app.normandy.enabled', False)
    options.set_preference('services.settings.server', '')
    logs = ROOT / 'build/ci-logs'; logs.mkdir(parents=True, exist_ok=True)
    service = Service(executable_path=str(executable),
                      service_args=['--allow-system-access', '--log', 'trace'],
                      log_output=str(logs / 'geckodriver.log'))
    return options, service


def chrome_async(driver, script, *args):
    response = driver.execute_async_script('''
      const done = arguments[arguments.length - 1];
      const args = Array.from(arguments).slice(0, -1);
      Promise.resolve().then(async () => {
    ''' + script + '''
      }).then(value => done({ok:true,value}), error => done({ok:false,error:{
        name:String(error.name || "Error"), message:String(error.message || error),
        result:error.result || 0, stack:String(error.stack || "")
      }}));
    ''', *args)
    if not response or not response.get('ok'):
        raise RuntimeError('Browser script failed: ' + json.dumps(response, ensure_ascii=False))
    return response.get('value')

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--application', type=Path, default=ROOT / 'build/application')
    parser.add_argument('--check-tools', action='store_true')
    parser.add_argument('--skip-locale-check', action='store_true')
    args = parser.parse_args()
    if os.environ.get('GITHUB_ACTIONS') != 'true': raise RuntimeError('Browser integration runs only in Actions')
    import selenium
    from selenium import webdriver
    from selenium.webdriver.support.ui import WebDriverWait
    phase(f'Python: {sys.executable}; Selenium: {selenium.__version__} from {selenium.__file__}')
    options, service = driver_configuration(args.application)
    if args.check_tools:
        browser_args = options.to_capabilities()['moz:firefoxOptions']['args']
        if any('system-access' in argument for argument in browser_args):
            raise RuntimeError('System access must be granted through geckodriver, not Firefox capabilities')
        if '--allow-system-access' not in service.command_line_args():
            raise RuntimeError('Missing geckodriver UI testing flag')
        try:
            service.start()
            phase('Selenium import, geckodriver service arguments, and WebDriver readiness verified')
        finally:
            if getattr(service, 'process', None) is not None:
                service.stop()
        return
    if not Path(options.binary_location).is_file():
        raise RuntimeError(f'The packaged browser binary is missing: {options.binary_location}')
    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Fixture)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    driver = None
    try:
        phase(f'Starting packaged browser: {options.binary_location}')
        driver = webdriver.Firefox(options=options, service=service)
        driver.set_script_timeout(60)
        driver.set_page_load_timeout(45)
        phase('WebDriver session created; importing Nullfox modules')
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
            phase(f'Testing null download: {path}')
            target = str(target_root / path[1:])
            result = chrome_async(driver, '''
                const [url,target] = args;
                const {Downloads} = ChromeUtils.importESModule("resource://gre/modules/Downloads.sys.mjs");
                const d = await Downloads.createDownload({source:url,target});
                const list = await Downloads.getList(Downloads.PUBLIC); await list.add(d);
                await d.start();
                return {ok:d.succeeded,discarded:d.nullfoxDiscarded,hashes:d.nullfoxHashes,exists:await IOUtils.exists(target)};
            ''', f'http://127.0.0.1:{server.server_port}{path}', target)
            assert result.get('ok') and result.get('discarded') and not result.get('exists'), f'Null sink did not complete without a file: {result}'
            assert result['hashes']['SHA-256'] == hashlib.sha256(BODY).hexdigest(), 'Resumed hash differs from complete body'
            assert result['hashes']['MD5'] == hashlib.md5(BODY).hexdigest(), 'Multi-hash differs'
        assert any(path == '/resume' and value.startswith('bytes=65536-') for path, value in requests_seen), 'Range resumption was not exercised'
        phase('Testing native direct-TCP kill switch without a VPN connection')
        driver.execute_script('''
          const {NullfoxService:vpn}=ChromeUtils.importESModule("resource:///modules/NullfoxService.sys.mjs");
          vpn.init(); vpn.arm(); vpn.port=0; Services.prefs.setIntPref("nullfox.vpn.broker_port",0);
        ''')
        before = len(requests_seen)
        blocked = chrome_async(driver, '''
          const [url]=args;
          const {NullfoxService:vpn}=ChromeUtils.importESModule("resource:///modules/NullfoxService.sys.mjs");
          vpn.proxy.unregisterFilter(vpn);
          try { await fetch(url); return false; }
          catch { return true; }
          finally { vpn.proxy.registerFilter(vpn,0); }
        ''', f'http://127.0.0.1:{server.server_port}/must-not-arrive')
        assert blocked and before == len(requests_seen), 'Direct TCP escaped the native kill switch'
        phase('Testing WebRTC suppression')
        driver.set_context('content'); driver.get('about:blank')
        assert driver.execute_script('return typeof RTCPeerConnection') == 'undefined', 'WebRTC was available while armed'
        driver.set_context('chrome')
        chrome_async(driver, '''
          await ChromeUtils.importESModule("resource:///modules/NullfoxService.sys.mjs").NullfoxService.release();
          return true;
        ''')
        phase('Testing packaged settings resources and hash controls')
        driver.set_context('content'); driver.get('chrome://nullfox/content/settings.xhtml')
        WebDriverWait(driver, 15).until(lambda page: len(page.find_elements('css selector', '#hashes input')) == 18)
        assert driver.find_element('id','null-mode').get_attribute('role') == 'switch', 'Null toggle is missing'
        assert len(driver.find_elements('css selector','#hashes input')) == 18, 'Hash controls missing'
        phase('Browser integration passed: null body discard, multi-hash streaming, resume, restart, ignored Range, direct TCP kill switch, WebRTC suppression, settings controls.')
    finally:
        test_failed = sys.exc_info()[0] is not None
        try:
            if driver is not None:
                driver.quit()
            elif getattr(service, 'process', None) is not None:
                service.stop()
        except Exception as error:
            phase(f'WebDriver cleanup failed: {error}')
            if not test_failed:
                raise
        finally:
            server.shutdown()
            server.server_close()

if __name__ == '__main__':
    main()
