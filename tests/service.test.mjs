// SPDX-License-Identifier: MIT
import assert from "node:assert/strict";
import test from "node:test";
import { loadGecko, preferences } from "./gecko.mjs";

async function fixture(initial = {}) {
  const prefs = preferences(initial);
  const filters = new Set();
  const factoryCalls = [];
  const proxy = {
    registerFilter(value) { filters.add(value); },
    unregisterFilter(value) { filters.delete(value); },
    newProxyInfoWithAuth(...args) {
      factoryCalls.push(args);
      return { type: args[0], host: args[1], port: args[2], username: args[3],
        password: args[4], flags: args[7], failoverProxy: args[9] };
    },
  };
  const { NullfoxService: service, connectionRequest } = await loadGecko("NullfoxService.sys.mjs", {
    Services: { prefs, obs: { addObserver() {}, notifyObservers() {} }, dns: { clearCache() {} } },
    ChromeUtils: { generateQI: () => function () { return this; } },
    Ci: { nsIProxyInfo: { TRANSPARENT_PROXY_RESOLVES_HOST: 1 } },
    Cc: { "@mozilla.org/network/protocol-proxy-service;1": { getService: () => proxy } },
  }, {
    "resource://gre/modules/Subprocess.sys.mjs": { Subprocess: { call() { throw new Error("No VPN connections in unit tests"); } } },
    "resource://gre/modules/Timer.sys.mjs": { setTimeout, clearTimeout },
  });
  service.init();
  return { service, prefs, proxy, filters, factoryCalls, connectionRequest };
}

function resolve(service, original) {
  const results = [];
  const returned = service.applyFilter({ spec: "https://example.invalid/" }, original,
    { onProxyFilterResult: value => results.push(value) });
  assert.equal(returned, undefined);
  assert.equal(results.length, 1, "The current XPCOM callback must be called exactly once");
  return results[0];
}

test("unarmed startup completes proxy resolution and preserves direct and existing proxy results", async () => {
  const { service, prefs, filters, factoryCalls } = await fixture();
  assert.equal(service.armed, false);
  assert.equal(filters.has(service), true);
  assert.equal(resolve(service, null), null);
  const existing = { type: "http", host: "proxy.invalid", port: 8080 };
  assert.equal(resolve(service, existing), existing);
  assert.equal(factoryCalls.length, 0);
  assert.equal(prefs.prefHasUserValue("nullfox.vpn.savedGuards"), false);
});

test("armed without a broker fails closed with SOCKS remote DNS and no direct fallback", async () => {
  const { service } = await fixture();
  service.arm();
  const result = resolve(service, { type: "direct" });
  assert.equal(result.type, "socks");
  assert.equal(result.host, "127.0.0.1");
  assert.equal(result.port, 9);
  assert.equal(result.flags & 1, 1);
  assert.equal(result.failoverProxy, null);
});

test("armed with a broker uses its authenticated loopback endpoint", async () => {
  const { service, factoryCalls } = await fixture();
  service.arm(); service.port = 45123; service.token = "0".repeat(64);
  const result = resolve(service, null);
  assert.equal(result.port, 45123);
  assert.equal(result.username, "nullfox");
  assert.equal(result.password, service.token);
  assert.equal(factoryCalls[0].length, 10);
});

test("repeated arming and release restore original DNS, RTC, and proxy preferences", async () => {
  const { service, prefs } = await fixture({ "network.trr.mode": 2,
    "network.proxy.failover_direct": true, "media.peerconnection.enabled": true });
  service.arm(); service.arm();
  assert.equal(prefs.getIntPref("network.trr.mode"), 5);
  assert.equal(prefs.getBoolPref("network.proxy.failover_direct"), false);
  assert.equal(prefs.getBoolPref("media.peerconnection.enabled"), false);
  await service.release();
  assert.equal(service.armed, false);
  assert.equal(prefs.getIntPref("network.trr.mode"), 2);
  assert.equal(prefs.getBoolPref("network.proxy.failover_direct"), true);
  assert.equal(prefs.getBoolPref("media.peerconnection.enabled"), true);
  assert.equal(prefs.prefHasUserValue("network.dns.disablePrefetch"), false);
  assert.equal(resolve(service, null), null);
});

test("persisted protection remains armed on startup without making a VPN connection", async () => {
  const { service } = await fixture({ "nullfox.vpn.armed": true });
  assert.equal(service.armed, true);
  assert.equal(resolve(service, null).port, 9);
});

test("editing or removing the active profile is rejected before touching credentials", async () => {
  const { service } = await fixture();
  service.activeId = "active-test-profile";
  await assert.rejects(service.save({ id: service.activeId }, {}), /接続中/);
  await assert.rejects(service.remove(service.activeId), /接続中/);
});

test("IKE PSK requests include a responder identity and preserve an explicit identity and ID type", async () => {
  const { connectionRequest } = await fixture();
  const profile = { protocol: "ikev2", server: "vpn.invalid", localIdentity: "client.invalid" };
  const request = connectionRequest(profile, { psk: "fixture-key" });
  assert.equal(request.serverIdentity, profile.server);
  assert.equal(request.localIdentityKind, "Fqdn");
  assert.equal(request.mtu, 1360);
  const explicit = connectionRequest({ ...profile, serverIdentity: "peer.invalid", localIdentityKind: "KeyId" }, {});
  assert.equal(explicit.serverIdentity, "peer.invalid");
  assert.equal(explicit.localIdentityKind, "KeyId");
  assert.equal(profile.serverIdentity, undefined);
});
