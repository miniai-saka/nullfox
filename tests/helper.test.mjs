// SPDX-License-Identifier: MIT
import assert from "node:assert/strict";
import test from "node:test";
import { loadGecko } from "./gecko.mjs";

test("helper startup owns and drains stderr without relying on a GUI parent handle", async () => {
  const calls = [];
  let reads = 0;
  const process = { stderr: { async read() { return new ArrayBuffer(++reads === 1 ? 16 : 0); } } };
  const { startHelper } = await loadGecko("NullfoxService.sys.mjs", {
    Services: { dirsvc: { get: () => ({ path: "/application" }) }, appinfo: { OS: "WINNT" } },
    PathUtils: { join: (...parts) => parts.join("/") },
    ChromeUtils: { generateQI: () => function () {} }, Ci: { nsIFile: {} },
  }, {
    "resource://gre/modules/Subprocess.sys.mjs": { Subprocess: { async call(options) {
      if (options.stderr !== "pipe") throw new Error("Detached GUI stderr cannot be inherited");
      calls.push(options); return process;
    } } },
    "resource://gre/modules/Timer.sys.mjs": { setTimeout, clearTimeout },
  });
  assert.equal(await startHelper(["hash", "SHA-256"]), process);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(calls[0].command, "/application/nullfox-helper.exe");
  assert.deepEqual([...calls[0].arguments], ["hash", "SHA-256"]);
  assert.equal(reads, 2, "stderr must be consumed through EOF");
});
