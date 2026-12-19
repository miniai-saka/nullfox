// SPDX-License-Identifier: MIT
export const HASHES = Object.freeze(["SHA-256", "SHA-512", "SHA-384", "SHA-224", "SHA-1", "MD5",
  "SHA3-224", "SHA3-256", "SHA3-384", "SHA3-512", "BLAKE2b-256", "BLAKE2b-512",
  "BLAKE2s-256", "BLAKE3-256", "CRC16-ARC", "CRC16-CCITT-FALSE", "CRC32", "CRC32C"]);
export function backoff(attempt, base, cap, random = Math.random()) {
  return Math.round(Math.min(cap, base * 2 ** Math.min(attempt, 20)) * (0.75 + random * 0.25));
}
export function validRange(value, offset) {
  const match = /^bytes (\d+)-(\d+)\/(\d+)$/.exec(value);
  if (!match) return false;
  const [start, end, total] = match.slice(1).map(Number);
  return [start, end, total].every(Number.isSafeInteger) && start === offset && end >= start && total > end;
}
export function selectedHashes(value) {
  const list = JSON.parse(value);
  if (!Array.isArray(list) || list.length > HASHES.length || list.some(x => !HASHES.includes(x))) throw new Error("Invalid hash selection");
  return [...new Set(list)];
}
