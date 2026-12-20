// SPDX-License-Identifier: MIT
import assert from "node:assert/strict";
import test from "node:test";
import { loadGecko, preferences } from "./gecko.mjs";

async function fixture({ status = 0, headersThrow = false, stalled = false } = {}) {
  const failure = 0x80040111;
  let responseReads = 0;
  let cancellations = 0;
  let suspended = false;
  let listener;
  class HttpChannel {
    status = status;
    contentType = "application/octet-stream";
    contentLength = 0;
    requestMethod = "GET";
    get responseStatus() { responseReads++; if (status || headersThrow) throw Object.assign(new Error("No response"), { result: failure }); return 200; }
    getResponseHeader() { return ""; }
    setRequestHeader() {}
    asyncOpen(value) {
      listener = value;
      queueMicrotask(() => {
        listener.onStartRequest(this);
        if (!stalled) listener.onStopRequest(this, status);
      });
    }
    suspend() { suspended = true; }
    resume() { suspended = false; }
    cancel(reason) { cancellations++; queueMicrotask(() => listener.onStopRequest(this, reason)); }
  }
  const channel = new HttpChannel();
  const Cr = { NS_ERROR_FAILURE: 0x80004005, NS_ERROR_NET_RESET: 0x804b0014,
    NS_ERROR_NET_TIMEOUT: 0x804b000e, NS_BINDING_ABORTED: 0x804b0002 };
  const { NullfoxSaver } = await loadGecko("NullfoxDownloads.sys.mjs", {
    Services: { prefs: preferences() },
    ChromeUtils: { generateQI: () => function () { return this; } },
    Components: { isSuccessCode: code => code === 0,
      Exception: (message, result) => Object.assign(new Error(message), { result }) },
    Ci: { nsIHttpChannel: HttpChannel, nsIContentPolicy: { TYPE_SAVEAS_DOWNLOAD: 1 },
      nsIPrivateBrowsingChannel: class {}, nsIHttpChannelInternal: class {} }, Cr,
  }, {
    "resource://gre/modules/Subprocess.sys.mjs": { Subprocess: {} },
    "resource://gre/modules/NetUtil.sys.mjs": { NetUtil: { newChannel: () => channel } },
    "resource://gre/modules/Timer.sys.mjs": { setTimeout, clearTimeout },
    "resource:///modules/NullfoxService.sys.mjs": { helperPath: () => "/unused-helper" },
    "resource:///modules/NullfoxPolicy.sys.mjs": { backoff: () => 0, validRange: () => false, selectedHashes: () => [] },
  });
  const saver = new NullfoxSaver();
  saver.download = { source: { url: "https://fixture.invalid/" } };
  saver.count = 0;
  saver.progress = () => {};
  saver.properties = () => {};
  return { saver, Cr, responseReads: () => responseReads,
    cancellations: () => cancellations, suspended: () => suspended };
}

test("failed HTTP requests reject without reading unavailable response metadata", { timeout: 1000 }, async () => {
  const { saver, responseReads } = await fixture({ status: 0x804b001e });
  await assert.rejects(saver.transfer(100), /Download transfer failed/);
  assert.equal(responseReads(), 0);
});

test("unexpected response metadata errors cancel and settle the transfer", { timeout: 1000 }, async () => {
  const { saver } = await fixture({ headersThrow: true });
  await assert.rejects(saver.transfer(100), /Download transfer failed/);
});

test("an empty successful response completes normally", { timeout: 1000 }, async () => {
  const { saver } = await fixture();
  await saver.transfer(100);
});

test("a stalled response terminates with the configured network timeout", { timeout: 1000 }, async () => {
  const { saver, Cr } = await fixture({ stalled: true });
  await assert.rejects(saver.transfer(30), error => error.result === Cr.NS_ERROR_NET_TIMEOUT);
});

test("a failed hash worker restart cancels and releases an ignored-Range response", { timeout: 1000 }, async () => {
  const { saver, cancellations, suspended } = await fixture();
  saver.count = 5; saver.resume = true; saver.worker = { abort() {} };
  await assert.rejects(saver.transfer(100));
  assert.ok(cancellations() >= 1);
  assert.equal(suspended(), false);
});
