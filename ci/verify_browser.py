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
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'ci'))
from network_fixture import NetworkFixture, check_tools
BODY = bytes(range(256)) * 2048
requests_seen = []


def phase(message):
    print(f'{datetime.now(timezone.utc).isoformat(timespec="seconds")} {message}', flush=True)


class Fixture(http.server.BaseHTTPRequestHandler):
    def log_message(self, *_args): pass
    def do_GET(self):
        requests_seen.append((self.path, self.headers.get('Range', '')))
        if self.path == '/page':
            body = b'<!doctype html><title>Nullfox network fixture</title><p>normal-network-ok</p><a id="external-download" href="/attachment">Download attachment</a>'
            self.send_response(200)
            self.send_header('Content-Type', 'text/html')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if self.path == '/headers':
            body = json.dumps({'user-agent': self.headers.get('User-Agent')}).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers(); self.wfile.write(body)
            return
        if self.path in {'/not-found', '/unavailable'}:
            self.send_error(404 if self.path == '/not-found' else 503)
            return
        seen = sum(path == self.path for path, _ in requests_seen)
        start = int(self.headers.get('Range', 'bytes=0-').split('=')[1].split('-')[0])
        if self.path == '/ignored-range': start = 0
        partial = self.path not in {'/file', '/attachment', '/saved-attachment', '/declined-attachment'} and seen == 1
        self.send_response(206 if start else 200)
        self.send_header('Content-Type', 'application/octet-stream')
        self.send_header('Content-Length', str(len(BODY) - start))
        if 'attachment' in self.path:
            self.send_header('Content-Disposition', f'attachment; filename="nullfox{self.path.replace("/", "-")}.bin"')
        if self.path != '/restart': self.send_header('ETag', '"nullfox-fixture-v1"')
        if start: self.send_header('Content-Range', f'bytes {start}-{len(BODY)-1}/{len(BODY)}')
        self.end_headers()
        try:
            if self.path == '/stalled':
                time.sleep(2)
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
    options.accept_insecure_certs = False
    options.add_argument('-headless')
    options.set_preference('browser.shell.checkDefaultBrowser', False)
    options.set_preference('browser.startup.homepage_override.mstone', 'ignore')
    options.set_preference('browser.startup.page', 0)
    options.set_preference('datareporting.policy.dataSubmissionEnabled', False)
    options.set_preference('toolkit.telemetry.enabled', False)
    options.set_preference('browser.newtabpage.enabled', False)
    options.set_preference('app.normandy.enabled', False)
    options.set_preference('services.settings.server', '')
    options.set_preference('browser.download.folderList', 2)
    options.set_preference('browser.download.dir', str(ROOT / 'build/browser-download-tests'))
    options.set_preference('browser.download.useDownloadDir', True)
    options.set_preference('browser.helperApps.neverAsk.saveToDisk', 'application/octet-stream')
    logs = ROOT / 'build/ci-logs'; logs.mkdir(parents=True, exist_ok=True)
    service = Service(executable_path=str(executable),
                      service_args=['--allow-system-access', '--log', 'trace'],
                      env={**os.environ, 'MOZ_LOG': 'nsWebSocket:4,pipnss:3'},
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


def dns_lookup(driver, host):
    return chrome_async(driver, '''
      const [host] = args;
      return await new Promise(resolve => {
        const listener = { QueryInterface: ChromeUtils.generateQI(["nsIDNSListener"]),
          onLookupComplete(_request, _record, status) { resolve({ok:Components.isSuccessCode(status),status}); }
        };
        try { Services.dns.asyncResolve(host, Ci.nsIDNSService.RESOLVE_TYPE_DEFAULT,
          Ci.nsIDNSService.RESOLVE_BYPASS_CACHE, null, listener, null, {}); }
        catch (error) { resolve({ok:false,status:error.result}); }
      });
    ''', host)


def fetch_text(driver, url):
    return chrome_async(driver, '''
      const response = await fetch(args[0], {credentials:"omit", signal:AbortSignal.timeout(30000)});
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      return await response.text();
    ''', url)


def websocket(driver, url, bypass_filter=False):
    return chrome_async(driver, '''
      const [url,bypass] = args;
      const {NullfoxService:vpn}=ChromeUtils.importESModule("resource:///modules/NullfoxService.sys.mjs");
      if (bypass) vpn.proxy.unregisterFilter(vpn);
      try {
        const message = await new Promise((resolve,reject) => {
          const ws = new WebSocket(url);
          const timer = setTimeout(() => { ws.close(); reject(new Error("WSS timeout")); },15000);
          ws.onmessage = event => { clearTimeout(timer); resolve(event.data); ws.close(); };
          ws.onerror = () => { clearTimeout(timer); reject(new Error("WSS connection rejected")); };
        });
        return {connected:true,message};
      } catch (error) { return {connected:false,error:String(error)}; }
      finally { if (bypass) vpn.proxy.registerFilter(vpn,0); }
    ''', url, bypass_filter)

def attachment_result(driver, suffix):
    return chrome_async(driver, '''
      const {Downloads}=ChromeUtils.importESModule("resource://gre/modules/Downloads.sys.mjs");
      const entries=await(await Downloads.getList(Downloads.ALL)).getAll();
      const d=entries.findLast(value=>value.source.url.endsWith(args[0]));
      if (!d || !d.stopped) return null;
      return {ok:d.succeeded,canceled:d.canceled,discarded:!!d.nullfoxDiscarded,hashes:d.nullfoxHashes,
        exists:await IOUtils.exists(d.target.path),bytes:d.currentBytes,error:d.error?.message};
    ''', suffix)


def click_attachment(driver, base, suffix):
    from selenium.webdriver.support.ui import WebDriverWait
    driver.set_context('content'); driver.get(base + '/page')
    driver.execute_script('document.getElementById("external-download").setAttribute("href",arguments[0]);', suffix)
    driver.find_element('id', 'external-download').click()
    driver.set_context('chrome')
    return WebDriverWait(driver, 20).until(lambda current: attachment_result(current, suffix))


def check_user_agent_ui(driver, base):
    from selenium.webdriver.support.ui import WebDriverWait
    driver.set_context('chrome')
    baseline = json.loads(fetch_text(driver, base + '/headers'))['user-agent']
    for mode in ('custom', 'firefox', 'default'):
        driver.set_context('content'); driver.get('chrome://nullfox/content/settings.xhtml')
        WebDriverWait(driver, 15).until(lambda current: current.find_element('id', 'ua-mode'))
        if mode == 'default':
            driver.find_element('id', 'ua-reset').click()
        else:
            driver.execute_script('''
              const mode=document.getElementById("ua-mode");mode.value=arguments[0];mode.dispatchEvent(new Event("change"));
              document.getElementById("ua-custom").value="Nullfox-CI/1.0";
              document.getElementById("user-agent-form").requestSubmit();
            ''', mode)
            assert driver.find_element('id', 'ua-custom').is_enabled() == (mode == 'custom')
        driver.set_context('chrome')
        actual = json.loads(fetch_text(driver, base + '/headers'))['user-agent']
        if mode == 'custom': assert actual == 'Nullfox-CI/1.0', 'Custom HTTP User-Agent was not applied'
        elif mode == 'firefox': assert actual.endswith('Firefox/' + driver.capabilities['browserVersion'].split('.')[0] + '.0'), 'Firefox compatibility User-Agent was not applied'
        else: assert actual == baseline, 'Default User-Agent was not restored'
        driver.set_context('content'); driver.get(base + '/page')
        assert driver.execute_script('return navigator.userAgent') == actual, 'HTTP and navigator User-Agent differ'
    driver.set_context('chrome')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--application', type=Path, default=ROOT / 'build/application')
    parser.add_argument('--check-tools', action='store_true')
    parser.add_argument('--skip-locale-check', action='store_true')
    parser.add_argument('--skip-native-routing', action='store_true')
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
            check_tools()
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
    network = None
    try:
        network = NetworkFixture(ROOT / 'build/network-fixtures', server.server_port).__enter__()
        phase(f'Starting packaged browser: {options.binary_location}')
        driver = webdriver.Firefox(options=options, service=service)
        driver.set_script_timeout(60)
        driver.set_page_load_timeout(45)
        phase('WebDriver session created; importing Nullfox modules')
        driver.set_context('chrome')
        phase('Testing normal DNS, hostname navigation, HTTPS, and TLS-validated WebSockets')
        assert dns_lookup(driver, 'localhost')['ok'], 'Normal localhost DNS failed'
        assert dns_lookup(driver, 'example.com')['ok'], 'Normal public DNS failed'
        assert 'Example Domain' in fetch_text(driver, 'https://example.com/'), 'Normal HTTPS failed'
        assert fetch_text(driver, 'https://www.mozilla.org/robots.txt'), 'Second HTTPS origin failed'
        driver.set_context('content'); driver.get(f'http://localhost:{server.server_port}/page')
        assert 'normal-network-ok' in driver.page_source, 'Hostname navigation failed'
        rtc_before = driver.execute_script('return typeof RTCPeerConnection')
        driver.set_context('chrome')
        driver.execute_script('''
          Cc["@mozilla.org/security/x509certdb;1"].getService(Ci.nsIX509CertDB).addCertFromBase64(arguments[0],"CT,,");
        ''', network.certificate)
        assert fetch_text(driver, f'https://localhost:{network.tls_port}/probe') == 'tls-probe-ok', 'Fixture TLS validation failed'
        wss = websocket(driver, f'wss://localhost:{network.tls_port}/ws')
        assert wss.get('message') == 'nullfox-wss', f'Normal WSS failed: {wss}'
        driver.execute_script('''
          const {NullfoxDownloads} = ChromeUtils.importESModule("resource:///modules/NullfoxDownloads.sys.mjs");
          NullfoxDownloads._ciConfirmations=0;
          NullfoxDownloads.confirmDiscard = () => {NullfoxDownloads._ciConfirmations++; return true;};
          Services.prefs.setBoolPref("nullfox.downloads.null", true);
          Services.prefs.setStringPref("nullfox.downloads.hashes", '["SHA-256","MD5","BLAKE3-256"]');
          Services.prefs.setIntPref("nullfox.downloads.backoffMs",100);
        ''')
        target_root = ROOT / 'build/browser-download-tests'; target_root.mkdir(exist_ok=True)
        phase('Testing browser attachments, warning acceptance, cancellation, and regular saving')
        base = f'http://127.0.0.1:{server.server_port}'
        attachment = click_attachment(driver, base, '/attachment')
        assert attachment['ok'] and attachment['discarded'] and not attachment['exists'], f'Attachment null sink failed: {attachment}'
        assert attachment['bytes'] == len(BODY), f'Final attachment byte count differs: {attachment}'
        assert attachment['hashes']['SHA-256'] == hashlib.sha256(BODY).hexdigest(), 'Attachment body hash differs'
        assert driver.execute_script('return ChromeUtils.importESModule("resource:///modules/NullfoxDownloads.sys.mjs").NullfoxDownloads._ciConfirmations') == 1, 'The attachment warning was not requested exactly once'
        driver.execute_script('''
          const {NullfoxDownloads:d}=ChromeUtils.importESModule("resource:///modules/NullfoxDownloads.sys.mjs");
          d.confirmDiscard=()=>false;
        ''')
        declined = click_attachment(driver, base, '/declined-attachment')
        assert declined['canceled'] and not declined['ok'] and not declined['exists'], f'Declined attachment was not canceled: {declined}'
        driver.execute_script('''
          const {NullfoxDownloads:d}=ChromeUtils.importESModule("resource:///modules/NullfoxDownloads.sys.mjs");
          d.confirmDiscard=()=>true; Services.prefs.setBoolPref("nullfox.downloads.null",false);
        ''')
        saved = click_attachment(driver, base, '/saved-attachment')
        assert saved['ok'] and saved['exists'] and not saved['discarded'], f'Regular attachment saving failed: {saved}'
        assert saved['hashes']['SHA-256'] == hashlib.sha256(BODY).hexdigest(), 'Saved attachment hash differs'
        driver.execute_script('Services.prefs.setBoolPref("nullfox.downloads.null",true);')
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
        phase('Testing HTTP failures, retry limits, timeouts, and absence of failed null files')
        driver.execute_script('''
          Services.prefs.setIntPref("nullfox.downloads.retries",2);
          Services.prefs.setIntPref("nullfox.downloads.timeoutMs",1000);
        ''')
        for path, expected_attempts in [('/not-found',1), ('/unavailable',3), ('/stalled',3)]:
            result = chrome_async(driver, '''
              const [url,target]=args;
              const {Downloads}=ChromeUtils.importESModule("resource://gre/modules/Downloads.sys.mjs");
              const d=await Downloads.createDownload({source:url,target});
              let failed=false; try { await d.start(); } catch { failed=true; }
              return {failed,exists:await IOUtils.exists(target)};
            ''', f'http://127.0.0.1:{server.server_port}{path}', str(target_root / path[1:]))
            assert result['failed'] and not result['exists'], f'Failed null download was not settled: {path}: {result}'
            attempts = sum(name == path for name, _ in requests_seen)
            assert attempts == expected_attempts, f'Unexpected retry count for {path}: {attempts}'
        phase('Testing authenticated SOCKS remote DNS and WSS routing')
        driver.execute_script('''
          const {NullfoxService:vpn}=ChromeUtils.importESModule("resource:///modules/NullfoxService.sys.mjs");
          vpn.init(); vpn.arm(); vpn.port=arguments[0]; vpn.token=arguments[1];
          Services.prefs.setIntPref("nullfox.vpn.broker_port",vpn.port); vpn.resetNetwork();
        ''', network.socks_port, network.token)
        if args.skip_native_routing:
            phase('Positive broker routing requires the rebuilt native guard; deferred for this retained-runtime test')
        else:
            assert 'normal-network-ok' in fetch_text(driver, f'http://{network.host}:{server.server_port}/page'), 'SOCKS HTTP failed'
            assert websocket(driver, f'wss://{network.host}:{network.tls_port}/ws').get('message') == 'nullfox-wss', 'SOCKS WSS failed'
            assert any(port == server.server_port and kind == 3 for host, port, kind in network.destinations if host == network.host), 'HTTP resolved its destination outside SOCKS'
            assert any(port == network.tls_port and kind == 3 for host, port, kind in network.destinations if host == network.host), 'WSS resolved its destination outside SOCKS'
        assert not dns_lookup(driver, 'example.com')['ok'], 'Direct DNS was available while armed'
        blocked_udp = driver.execute_script('''
          const socket=Cc["@mozilla.org/network/udp-socket;1"].createInstance(Ci.nsIUDPSocket);
          try { socket.init(-1,true,Services.scriptSecurityManager.getSystemPrincipal()); socket.close(); return false; }
          catch (error) { return error.result === Cr.NS_ERROR_CONNECTION_REFUSED; }
        ''')
        assert blocked_udp, 'Direct UDP was available while armed'
        phase('Testing settings against the shared active VPN service')
        driver.execute_script('''
          const {NullfoxService:s}=ChromeUtils.importESModule("resource:///modules/NullfoxService.sys.mjs");
          const profile={...s.defaults,id:"active-settings-fixture",name:"Active fixture",server:"vpn.invalid",killSwitch:true};
          Services.prefs.setStringPref("nullfox.vpn.profiles",JSON.stringify([
            {...profile,id:"inactive-settings-fixture",name:"Inactive fixture"},profile]));
          s.activeId=profile.id;s.state="connected";s.message="Connected fixture";
        ''')
        driver.set_context('content'); driver.get('chrome://nullfox/content/settings.xhtml')
        WebDriverWait(driver, 15).until(lambda page: page.find_element('id', 'profiles').get_attribute('value') == 'active-settings-fixture')
        assert driver.execute_script('''
          const fields=[...document.querySelectorAll("#profile-fields input,#profile-fields select,#profile-fields textarea,#profile-fields button")];
          return fields.length>20 && fields.every(field=>field.matches(":disabled")) && !document.getElementById("readonly").hidden;
        '''), 'Opening settings did not disable every active-profile input'
        assert driver.find_element('id','connect').get_attribute('disabled'), 'Connected settings offered a second connection'
        assert driver.find_element('id','disconnect').is_enabled(), 'Connected settings did not expose disconnect'
        driver.execute_script('const select=document.getElementById("profiles");select.value="inactive-settings-fixture";select.dispatchEvent(new Event("change"));')
        assert driver.find_element('id','name').is_enabled(), 'An inactive profile could not be edited'
        driver.execute_script('const select=document.getElementById("profiles");select.value="active-settings-fixture";select.dispatchEvent(new Event("change"));')
        assert not driver.find_element('id','name').is_enabled(), 'Selecting the active profile did not restore read-only mode'
        driver.set_context('chrome')
        if not args.skip_native_routing:
            assert 'normal-network-ok' in fetch_text(driver, f'http://{network.host}:{server.server_port}/page'), 'Opening settings replaced the active proxy with a blocked proxy'
        driver.set_context('content'); driver.find_element('id','disconnect').click()
        driver.set_context('chrome')
        WebDriverWait(driver, 15).until(lambda page: page.execute_script('''
          const {NullfoxService:s}=ChromeUtils.importESModule("resource:///modules/NullfoxService.sys.mjs");
          return s.activeId===null && s.port===0 && s.armed;
        '''))
        driver.execute_script('Services.prefs.setStringPref("nullfox.vpn.profiles","[]");')
        phase('Testing native direct-TCP kill switch without a VPN connection')
        driver.execute_script('''
          const {NullfoxService:vpn}=ChromeUtils.importESModule("resource:///modules/NullfoxService.sys.mjs");
          vpn.port=0; Services.prefs.setIntPref("nullfox.vpn.broker_port",0); vpn.resetNetwork();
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
        before_wss = len(network.websocket_requests)
        assert not websocket(driver, f'wss://localhost:{network.tls_port}/blocked', True)['connected'], 'Direct WSS escaped the native kill switch'
        assert before_wss == len(network.websocket_requests), 'A blocked WSS request reached the fixture'
        phase('Testing WebRTC suppression')
        driver.set_context('content'); driver.get('about:blank')
        assert driver.execute_script('return typeof RTCPeerConnection') == 'undefined', 'WebRTC was available while armed'
        driver.set_context('chrome')
        chrome_async(driver, '''
          await ChromeUtils.importESModule("resource:///modules/NullfoxService.sys.mjs").NullfoxService.release();
          return true;
        ''')
        phase('Testing normal networking after protection is released')
        assert dns_lookup(driver, 'example.com')['ok'], 'Public DNS was not restored'
        assert 'normal-network-ok' in fetch_text(driver, f'http://localhost:{server.server_port}/page'), 'Direct HTTP was not restored'
        assert websocket(driver, f'wss://localhost:{network.tls_port}/restored').get('message') == 'nullfox-wss', 'WSS was not restored'
        driver.set_context('content'); driver.get('about:blank')
        assert driver.execute_script('return typeof RTCPeerConnection') == rtc_before, 'WebRTC preference was not restored'
        driver.set_context('chrome')
        if not args.skip_locale_check:
            phase('Testing all bundled languages and Japanese Fluent resources')
            expected_locales = json.loads((ROOT / 'ci/locales.json').read_text())['locales']
            language = chrome_async(driver, '''
              const available=Services.locale.availableLocales;
              const previous=Services.locale.requestedLocales;
              Services.locale.requestedLocales=["ja"];
              try {
                const localization=new Localization(["browser/menubar.ftl"]);
                const [message]=await localization.formatMessages(["menu-file"]);
                const attributes=message.attributes;
                const label=Array.isArray(attributes) ? attributes.find(a=>a.name==="label")?.value : attributes.label;
                return {available,label,selected:Services.locale.appLocaleAsBCP47};
              } finally { Services.locale.requestedLocales=previous; }
            ''')
            assert set(expected_locales).issubset(language['available']), f'Missing UI locales: {set(expected_locales) - set(language["available"])}'
            assert language['selected'] == 'ja' and 'ファイル' in language['label'], f'Japanese UI resources did not load: {language}'
        phase('Testing packaged settings resources and hash controls')
        driver.set_context('content'); driver.get('chrome://nullfox/content/settings.xhtml')
        WebDriverWait(driver, 15).until(lambda page: len(page.find_elements('css selector', '#hashes input')) == 18)
        assert driver.find_element('id','null-mode').get_attribute('role') == 'switch', 'Null toggle is missing'
        assert len(driver.find_elements('css selector','#hashes input')) == 18, 'Hash controls missing'
        phase('Testing User-Agent settings against HTTP headers and navigator.userAgent')
        check_user_agent_ui(driver, base)
        phase('Browser integration passed: normal DNS/HTTPS/WSS, null downloads, multi-hash, retries/timeouts, direct DNS/UDP/TCP/WSS blocking, networking restoration, and settings.' +
              (' Positive broker routing deferred until the native guard is rebuilt.' if args.skip_native_routing else ' SOCKS remote DNS and WSS verified.') +
              (' Locale checks deferred until the multi-locale build.' if args.skip_locale_check else ' All bundled locales and Japanese UI resources verified.'))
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
            if network is not None:
                network.__exit__()
            server.shutdown()
            server.server_close()

if __name__ == '__main__':
    main()
