// SPDX-License-Identifier: MIT
import assert from "node:assert/strict";
import test from "node:test";
import { loadGecko, preferences } from "./gecko.mjs";

async function fixture() {
  const prefs = preferences();
  const original = "Mozilla/5.0 test-default";
  const { NullfoxUserAgent: ua, validateUserAgent, firefoxUserAgent } = await loadGecko("NullfoxUserAgent.sys.mjs", {
    Services: { prefs, appinfo: { OS: "WINNT", platformVersion: "162.0.1" } },
    Ci: { nsIHttpProtocolHandler: {} },
    Cc: { "@mozilla.org/network/protocol;1?name=http": { getService: () => ({
      get userAgent() { return prefs.getStringPref("general.useragent.override", original); },
    }) } },
  });
  return { ua, prefs, validateUserAgent, firefoxUserAgent, original };
}

test("custom User-Agent survives preset changes and resetting clears the HTTP override", async () => {
  const { ua, prefs, original } = await fixture();
  ua.apply("custom", " Nullfox-Test/1.0 ");
  assert.equal(ua.current, "Nullfox-Test/1.0");
  ua.apply("firefox");
  assert.match(ua.current, /Firefox\/162\.0$/);
  assert.equal(ua.settings().custom, "Nullfox-Test/1.0");
  ua.apply("default");
  assert.equal(prefs.prefHasUserValue("general.useragent.override"), false);
  assert.equal(ua.current, original);
});

test("invalid User-Agent input cannot change the existing HTTP preference", async () => {
  const { ua } = await fixture();
  ua.apply("custom", "Safe-Agent/1");
  for (const input of ["", "   ", "Injected\r\nX-Header: yes", "Agent\0", "a".repeat(513), "日本語", null]) {
    assert.throws(() => ua.apply("custom", input));
    assert.equal(ua.current, "Safe-Agent/1");
  }
  assert.throws(() => ua.apply("unknown", "Other/1"));
});

test("Firefox compatibility presets match Windows and Linux and use the build major version", async () => {
  const { firefoxUserAgent } = await fixture();
  assert.match(firefoxUserAgent("WINNT", "162.0.1"), /Windows NT 10\.0; Win64; x64; rv:162\.0/);
  assert.match(firefoxUserAgent("Linux", "163.0a1"), /X11; Linux x86_64; rv:163\.0.*Firefox\/163\.0$/);
});
