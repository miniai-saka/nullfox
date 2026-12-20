// SPDX-License-Identifier: MIT
import assert from "node:assert/strict";
import test from "node:test";
import { loadGecko } from "./gecko.mjs";

async function fixture({ channelPrivate, attributePrivate = false, supportsInterface = true } = {}) {
  const sources = [], lists = [], errors = [];
  const downloads = {
    PUBLIC: 1, PRIVATE: 2,
    async createDownload(options) {
      sources.push(options);
      return { saver: {}, source: options.source, async start() {} };
    },
    async getList(kind) { lists.push(kind); return { async add() {} }; },
  };
  class PrivateChannel {}
  const request = Object.assign(supportsInterface ? new PrivateChannel() : {}, {
    isChannelPrivate: channelPrivate,
    contentDispositionFilename: "fixture.bin",
    URI: { spec: "https://fixture.invalid/file" },
    loadInfo: { originAttributes: { privateBrowsingId: attributePrivate ? 1 : 0, userContextId: 2 }, loadingPrincipal: {}, cookieJarSettings: {} },
    QueryInterface() { return this; },
  });
  const { NullfoxExternalSink } = await loadGecko("NullfoxExternalSink.sys.mjs", {
    ChromeUtils: { generateQI: () => function () { return this; } },
    Ci: { nsIPrivateBrowsingChannel: PrivateChannel, nsIChannel: {} },
    PathUtils: { tempDir: "/temporary", join: (...args) => args.join("/") },
    Cr: { NS_BINDING_ABORTED: 0x804b0002 },
    console: { error: (...args) => errors.push(args) },
  }, { "resource://gre/modules/Downloads.sys.mjs": { Downloads: downloads } });
  return { sink: new NullfoxExternalSink(), request, sources, lists, errors };
}

test("attachment downloads use the supported channel privacy getter", async () => {
  for (const isPrivate of [false, true]) {
    const { sink, request, sources, lists } = await fixture({ channelPrivate: isPrivate });
    await sink.start(request);
    assert.equal(sources[0].source.isPrivate, isPrivate);
    assert.equal(sources[0].source.userContextId, 2);
    assert.equal(lists[0], isPrivate ? 2 : 1);
  }
});

test("the channel privacy override takes precedence over origin attributes", async () => {
  const { sink, request, sources } = await fixture({ channelPrivate: false, attributePrivate: true });
  await sink.start(request);
  assert.equal(sources[0].source.isPrivate, false);
});

test("channels without the override interface use origin-attribute privacy", async () => {
  const { sink, request, sources, lists } = await fixture({ supportsInterface: false, attributePrivate: true });
  await sink.start(request);
  assert.equal(sources[0].source.isPrivate, true);
  assert.equal(lists[0], 2);
});

test("failed attachment setup reports the error and releases the suspended request", async () => {
  const { sink, request, errors } = await fixture();
  const events = [];
  Object.assign(request, { suspend: () => events.push("suspend"), cancel: () => events.push("cancel"), resume: () => events.push("resume") });
  sink.start = async () => { throw new Error("Fixture setup failure"); };
  sink.onStartRequest(request);
  await new Promise(setImmediate);
  assert.deepEqual(events, ["suspend", "cancel", "resume"]);
  assert.equal(errors.length, 1);
});
