// SPDX-License-Identifier: MIT
import test from "node:test";
import assert from "node:assert/strict";
import { backoff, validRange, selectedHashes, HASHES } from "../firefox/NullfoxPolicy.sys.mjs";
test("resuming requires an exact and bounded Content-Range", () => {
  assert.equal(validRange("bytes 123-999/1000", 123), true);
  for (const value of ["bytes 0-999/1000", "bytes 123-1000/1000", "bytes 123-100/1000", "bytes 123-999/*", "bytes 9007199254740992-9999999999999999/99999999999999999"]) assert.equal(validRange(value, 123), false);
});
test("retry backoff is bounded and jittered", () => {
  assert.equal(backoff(0, 1000, 60000, 0), 750);
  assert.equal(backoff(0, 1000, 60000, 1), 1000);
  assert.equal(backoff(50, 1000, 60000, 1), 60000);
});
test("multi-hash selection is explicit and deduplicated", () => {
  assert.deepEqual(selectedHashes('["SHA-256","BLAKE3-256","SHA-256"]'), ["SHA-256", "BLAKE3-256"]);
  assert.deepEqual(selectedHashes(JSON.stringify(HASHES)), HASHES);
  assert.throws(() => selectedHashes('["unknown"]'));
  assert.throws(() => selectedHashes('{}'));
});
