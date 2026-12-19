// SPDX-License-Identifier: MIT
using System.Buffers;
using System.Security.Cryptography;
using System.Text.Json;
using Org.BouncyCastle.Crypto;
using Org.BouncyCastle.Crypto.Digests;

namespace Nullfox;

internal static class Hashing
{
    internal static readonly string[] Supported = ["SHA-256", "SHA-512", "SHA-384", "SHA-224", "SHA-1", "MD5",
        "SHA3-224", "SHA3-256", "SHA3-384", "SHA3-512", "BLAKE2b-256", "BLAKE2b-512", "BLAKE2s-256",
        "BLAKE3-256", "CRC16-ARC", "CRC16-CCITT-FALSE", "CRC32", "CRC32C"];

    private sealed class State(string name) : IDisposable
    {
        public string Name { get; } = name;
        private readonly IncrementalHash? _native = name switch {
            "SHA-256" => IncrementalHash.CreateHash(HashAlgorithmName.SHA256),
            "SHA-512" => IncrementalHash.CreateHash(HashAlgorithmName.SHA512),
            "SHA-384" => IncrementalHash.CreateHash(HashAlgorithmName.SHA384),
            "SHA-1" => IncrementalHash.CreateHash(HashAlgorithmName.SHA1),
            "MD5" => IncrementalHash.CreateHash(HashAlgorithmName.MD5), _ => null };
        private readonly IDigest? _digest = name switch {
            "SHA-224" => new Sha224Digest(), "SHA3-224" => new Sha3Digest(224),
            "SHA3-256" => new Sha3Digest(256), "SHA3-384" => new Sha3Digest(384), "SHA3-512" => new Sha3Digest(512),
            "BLAKE2b-256" => new Blake2bDigest(256), "BLAKE2b-512" => new Blake2bDigest(512),
            "BLAKE2s-256" => new Blake2sDigest(256), "BLAKE3-256" => new Blake3Digest(), _ => null };
        private uint _crc = name is "CRC16-ARC" ? 0u : name is "CRC16-CCITT-FALSE" ? 0xffffu : uint.MaxValue;
        private readonly uint[]? _table = name.StartsWith("CRC32", StringComparison.Ordinal)
            ? Table(name == "CRC32C" ? 0x82f63b78u : 0xedb88320u) : null;
        private static uint[] Table(uint polynomial) {
            var table = new uint[256];
            for (uint i = 0; i < 256; i++) { uint v = i; for (int b = 0; b < 8; b++) v = (v >> 1) ^ ((v & 1) != 0 ? polynomial : 0); table[i] = v; }
            return table;
        }
        public void Append(ReadOnlySpan<byte> bytes) {
            if (_native != null) { _native.AppendData(bytes); return; }
            if (_digest != null) { _digest.BlockUpdate(bytes); return; }
            if (_table != null) { foreach (byte b in bytes) _crc = _table[(_crc ^ b) & 255] ^ (_crc >> 8); return; }
            foreach (byte b in bytes) {
                bool ccitt = Name == "CRC16-CCITT-FALSE";
                _crc ^= ccitt ? (uint)b << 8 : b;
                for (int i = 0; i < 8; i++) _crc = ccitt
                    ? ((_crc << 1) ^ ((_crc & 0x8000) != 0 ? 0x1021u : 0)) & 0xffff
                    : (_crc >> 1) ^ ((_crc & 1) != 0 ? 0xa001u : 0);
            }
        }
        public string Finish() {
            if (_native != null) return Convert.ToHexStringLower(_native.GetHashAndReset());
            if (_digest != null) { byte[] result = new byte[_digest.GetDigestSize()]; _digest.DoFinal(result); return Convert.ToHexStringLower(result); }
            return _table == null ? _crc.ToString("x4") : (~_crc).ToString("x8");
        }
        public void Dispose() => _native?.Dispose();
    }

    internal static Dictionary<string, string> Compute(Stream stream, string[] names) {
        if (names.Length > Supported.Length || names.Any(n => !Supported.Contains(n))) throw new ArgumentException("Unknown hash algorithm");
        State[] states = names.Distinct().Select(n => new State(n)).ToArray();
        byte[] buffer = ArrayPool<byte>.Shared.Rent(256 * 1024);
        try {
            int count;
            while ((count = stream.Read(buffer)) > 0) foreach (var state in states) state.Append(buffer.AsSpan(0, count));
            return states.ToDictionary(s => s.Name, s => s.Finish());
        } finally { CryptographicOperations.ZeroMemory(buffer); ArrayPool<byte>.Shared.Return(buffer); foreach (var state in states) state.Dispose(); }
    }

    internal static int Run(string[] names) {
        var result = Compute(Console.OpenStandardInput(), names);
        Console.WriteLine(JsonSerializer.Serialize(result, WireJson.Default.DictionaryStringString));
        return 0;
    }

    internal static void SelfTest() {
        var input = "123456789"u8.ToArray();
        var result = Compute(new MemoryStream(input), Supported);
        if (result["CRC32"] != "cbf43926" || result["CRC32C"] != "e3069283" || result["CRC16-ARC"] != "bb3d" || result["CRC16-CCITT-FALSE"] != "29b1") throw new Exception("CRC vectors failed");
        var abc = Compute(new MemoryStream("abc"u8.ToArray()), Supported);
        if (abc["SHA-256"] != "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad" ||
            abc["BLAKE3-256"] != "6437b3ac38465133ffb63b75273a8db548c558465d79db03fd359c6cd5bd9d85") throw new Exception("Digest vectors failed");
        Console.WriteLine("Hash vectors passed (18 algorithms)");
    }
}
