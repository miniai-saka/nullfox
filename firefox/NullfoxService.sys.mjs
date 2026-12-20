// SPDX-License-Identifier: MIT
import { Subprocess } from "resource://gre/modules/Subprocess.sys.mjs";
import { setTimeout, clearTimeout } from "resource://gre/modules/Timer.sys.mjs";

const ORIGIN = "chrome://nullfox";
const GUARDS = {
  "media.peerconnection.enabled": false,
  "network.http.http3.enable": false,
  "network.webtransport.enabled": false,
  "network.dns.disablePrefetch": true,
  "network.dns.disablePrefetchFromHTTPS": true,
  "network.prefetch-next": false,
  "network.predictor.enabled": false,
  "network.http.speculative-parallel-limit": 0,
  "network.trr.mode": 5,
  "network.proxy.socks_remote_dns": true,
  "network.proxy.failover_direct": false,
  "network.captive-portal-service.enabled": false,
  "network.connectivity-service.enabled": false,
};
const defaults = Object.freeze({
  protocol: "ikev2", name: "", server: "", endpointAddress: "", userName: "",
  localIdentity: "", localIdentityKind: "Fqdn", serverIdentity: "", dns: "", mtu: 1360, dpdSeconds: 30,
  childRekeySeconds: 3300, ikeRekeySeconds: 25200, dhGroup: 14,
  ikeCipher: "Aes128", ikeIntegrity: "Sha1", autoReconnect: true,
  startup: false, killSwitch: true, defaultRoute: true, includedNetworks: "",
});

function putPref(name, value) {
  if (typeof value === "boolean") Services.prefs.setBoolPref(name, value);
  else if (typeof value === "number") Services.prefs.setIntPref(name, value);
  else Services.prefs.setStringPref(name, value);
}

export function connectionRequest(profile, secrets) {
  const request = { ...defaults, ...profile, ...secrets };
  // Send the expected responder identity for PSK profile selection and verify it
  // during authentication. An explicit identity overrides the endpoint name.
  if (request.protocol === "ikev2" && !request.serverIdentity) request.serverIdentity = request.server;
  return request;
}

export function helperPath() {
  return PathUtils.join(Services.dirsvc.get("GreBinD", Ci.nsIFile).path,
    Services.appinfo.OS === "WINNT" ? "nullfox-helper.exe" : "nullfox-helper");
}

export async function startHelper(args = []) {
  // On Windows, "ignore" inherits stderr and can fail with detached GUI
  // handles. Use an owned pipe and discard bytes without decoding or logging.
  const process = await Subprocess.call({ command: helperPath(), arguments: args, stderr: "pipe" });
  (async () => { while ((await process.stderr.read()).byteLength) {} })().catch(() => {});
  return process;
}

export const NullfoxService = {
  defaults, activeId: null, state: "disconnected", port: 0, token: "", message: "",
  process: null, generation: 0, retryTimer: null, failures: 0,

  get profiles() {
    try { const value = JSON.parse(Services.prefs.getStringPref("nullfox.vpn.profiles", "[]")); return Array.isArray(value) ? value : []; }
    catch { return []; }
  },
  get armed() { return Services.prefs.getBoolPref("nullfox.vpn.armed", false); },
  notify() { Services.obs.notifyObservers(null, "nullfox-status"); },
  init() {
    if (this.initialized) return;
    this.initialized = true;
    this.proxy = Cc["@mozilla.org/network/protocol-proxy-service;1"].getService(Ci.nsIProtocolProxyService);
    this.proxy.registerFilter(this, 0);
    Services.obs.addObserver(this, "quit-application-granted");
    const startup = this.profiles.find(p => p.startup);
    if (this.armed || startup) this.arm();
    if (startup) this.connect(startup.id).catch(() => { this.state = "error"; this.message = "VPNに接続できませんでした。"; this.notify(); });
  },
  QueryInterface: ChromeUtils.generateQI(["nsIProtocolProxyFilter", "nsIObserver"]),
  observe(_subject, topic) {
    if (topic === "quit-application-granted") {
      ++this.generation; clearTimeout(this.retryTimer);
      this.process?.stdin.close().catch(() => {});
      this.process?.kill();
    }
  },
  applyFilter(_uri, original, callback) {
    if (!this.armed) { callback.onProxyFilterResult(original); return; }
    const proxy = this.proxy.newProxyInfoWithAuth("socks", "127.0.0.1", this.port || 9,
      "nullfox", this.token || "blocked", "", "nullfox-vpn",
      Ci.nsIProxyInfo.TRANSPARENT_PROXY_RESOLVES_HOST, 0, null);
    callback.onProxyFilterResult(proxy);
  },
  resetNetwork() {
    Services.obs.notifyObservers(null, "net:cancel-all-connections");
    Services.obs.notifyObservers(null, "net:prune-all-connections");
    Services.dns.clearCache(true);
  },
  arm() {
    if (!Services.prefs.prefHasUserValue("nullfox.vpn.savedGuards")) {
      const saved = {};
      for (const [key, fallback] of Object.entries(GUARDS)) {
        saved[key] = { hasUser: Services.prefs.prefHasUserValue(key),
          value: typeof fallback === "boolean" ? Services.prefs.getBoolPref(key, fallback) : Services.prefs.getIntPref(key, fallback) };
      }
      Services.prefs.setStringPref("nullfox.vpn.savedGuards", JSON.stringify(saved));
    }
    Services.prefs.setBoolPref("nullfox.vpn.armed", true);
    for (const [key, value] of Object.entries(GUARDS)) putPref(key, value);
    this.resetNetwork();
    Services.prefs.savePrefFile(null);
  },
  disarm() {
    const saved = JSON.parse(Services.prefs.getStringPref("nullfox.vpn.savedGuards", "{}"));
    for (const [key, item] of Object.entries(saved)) {
      if (item.hasUser) putPref(key, item.value); else Services.prefs.clearUserPref(key);
    }
    Services.prefs.clearUserPref("nullfox.vpn.savedGuards");
    Services.prefs.setBoolPref("nullfox.vpn.armed", false);
    Services.prefs.setIntPref("nullfox.vpn.broker_port", 0);
    this.resetNetwork(); Services.prefs.savePrefFile(null); this.notify();
  },
  async release() { await this.disconnect(true); this.disarm(); },
  async secret(id) {
    const found = await Services.logins.searchLoginsAsync({ origin: ORIGIN, httpRealm: id });
    return found.length ? JSON.parse(found[0].password) : { psk: "", password: "" };
  },
  async save(profile, secrets) {
    if (profile.id && profile.id === this.activeId) throw new Error("接続中のプロファイルは編集できません。");
    const clean = { ...defaults };
    for (const key of Object.keys(defaults)) if (key in profile) clean[key] = profile[key];
    clean.id = profile.id || Services.uuid.generateUUID().toString().slice(1, -1);
    if (!clean.name.trim() || !clean.server.trim()) throw new Error("名前とVPNサーバーを入力してください。");
    if (!["ikev2", "l2tp"].includes(clean.protocol)) throw new Error("VPN方式を確認してください。");
    if (!["Fqdn", "KeyId", "Email", "IPv4"].includes(clean.localIdentityKind)) throw new Error("IPsec IDの種類を確認してください。");
    for (const [key, min, max] of [["mtu",576,1400],["dpdSeconds",5,600],["childRekeySeconds",60,86400],["ikeRekeySeconds",300,604800]]) {
      if (!Number.isInteger(clean[key]) || clean[key] < min || clean[key] > max) throw new Error(`${key}: ${min}〜${max}の整数を入力してください。`);
    }
    const existing = await Services.logins.searchLoginsAsync({ origin: ORIGIN, httpRealm: clean.id });
    if (secrets.psk || secrets.password || !existing.length) {
      const oldSecrets = existing.length ? JSON.parse(existing[0].password) : {};
      const value = { psk: secrets.psk || oldSecrets.psk || "", password: secrets.password || oldSecrets.password || "" };
      const login = Cc["@mozilla.org/login-manager/loginInfo;1"].createInstance(Ci.nsILoginInfo);
      login.init(ORIGIN, null, clean.id, "vpn", JSON.stringify(value), "", "");
      if (existing.length) Services.logins.modifyLogin(existing[0], login); else await Services.logins.addLoginAsync(login);
    }
    let profiles = this.profiles.filter(p => p.id !== clean.id);
    if (clean.startup) profiles = profiles.map(p => ({ ...p, startup: false }));
    profiles.push(clean);
    Services.prefs.setStringPref("nullfox.vpn.profiles", JSON.stringify(profiles));
    Services.prefs.savePrefFile(null); this.notify(); return clean.id;
  },
  async remove(id) {
    if (id === this.activeId) throw new Error("接続中のプロファイルは削除できません。");
    const logins = await Services.logins.searchLoginsAsync({ origin: ORIGIN, httpRealm: id });
    for (const login of logins) Services.logins.removeLogin(login);
    Services.prefs.setStringPref("nullfox.vpn.profiles", JSON.stringify(this.profiles.filter(p => p.id !== id)));
    Services.prefs.savePrefFile(null); this.notify();
  },
  async disconnect(keepProtection = false) {
    const previous = this.profiles.find(p => p.id === this.activeId);
    ++this.generation; clearTimeout(this.retryTimer); this.retryTimer = null;
    this.port = 0; this.token = "";
    Services.prefs.setIntPref("nullfox.vpn.broker_port", 0);
    const process = this.process; this.process = null;
    if (process) { await process.stdin.write("stop\n").catch(() => {}); await process.stdin.close().catch(() => {}); process.kill(); }
    this.activeId = null; this.state = "disconnected"; this.message = ""; this.resetNetwork();
    if (!keepProtection && previous && !previous.killSwitch) this.disarm();
    this.notify();
  },
  async connect(id) {
    await this.disconnect(true);
    const profile = this.profiles.find(p => p.id === id);
    if (!profile) throw new Error("プロファイルが見つかりません。");
    this.activeId = id; this.arm(); this.failures = 0;
    const generation = this.generation;
    await this.attempt(profile, generation);
  },
  async attempt(profile, generation) {
    if (generation !== this.generation) return;
    this.state = "connecting"; this.message = "接続しています…"; this.notify();
    try {
      const secrets = await this.secret(profile.id);
      if (generation !== this.generation) return;
      const process = await startHelper();
      if (generation !== this.generation) { process.kill(); return; }
      this.process = process;
      await process.stdin.write(JSON.stringify(connectionRequest(profile, secrets)) + "\n");
      let buffer = "";
      while (true) {
        const chunk = await process.stdout.readString();
        if (!chunk) break;
        buffer += chunk;
        if (buffer.length > 65536) throw new Error("Invalid helper response");
        let index;
        while ((index = buffer.indexOf("\n")) >= 0) {
          const event = JSON.parse(buffer.slice(0, index)); buffer = buffer.slice(index + 1);
          if (generation !== this.generation) return;
          if (event.state === "connected" && Number.isInteger(event.port) && event.port >= 1024 && event.port <= 65535 && /^[0-9a-f]{64}$/.test(event.token)) {
            this.port = event.port; this.token = event.token;
            Services.prefs.setIntPref("nullfox.vpn.broker_port", event.port);
            this.state = "connected"; this.message = `接続済み · ${event.address}`; this.failures = 0; this.resetNetwork(); this.notify();
          } else if (event.state === "error") throw new Error("VPNに接続できませんでした。");
        }
      }
      throw new Error("VPN接続が切断されました。");
    } catch (error) {
      if (Services.prefs.getBoolPref("nullfox.vpn.diagnostics", false)) {
        this.diagnosticError = `${error.name}: ${error.message}`;
        console.error("Nullfox VPN connection failed", error);
      }
      if (generation !== this.generation) return;
      this.process?.kill(); this.process = null;
      this.port = 0; this.token = ""; Services.prefs.setIntPref("nullfox.vpn.broker_port", 0); this.resetNetwork();
      this.state = "error"; this.message = "VPNが利用できません。通信を遮断しています。";
      if (profile.autoReconnect) {
        const seconds = Math.min(60, 2 ** Math.min(++this.failures, 6));
        this.state = "retry"; this.message = `${seconds}秒後に再接続します。通信は遮断中です。`;
        this.retryTimer = setTimeout(() => this.attempt(profile, generation), seconds * 1000);
      }
      this.notify();
    }
  },
};
