// SPDX-License-Identifier: MIT
using System.Security.Cryptography;
using Org.BouncyCastle.Crypto.Agreement;
using Org.BouncyCastle.Crypto.Generators;
using Org.BouncyCastle.Crypto.Parameters;
using Org.BouncyCastle.Security;

namespace Nullfox;

internal static class PlatformCrypto
{
    internal sealed class Dh : IDisposable {
        private readonly DHBasicAgreement _agreement = new();
        private readonly DHParameters _parameters;
        public byte[] Public { get; }
        public Dh(int group) {
            _parameters = group switch { 2 => DHStandardGroups.rfc2409_1024, 14 => DHStandardGroups.rfc3526_2048, _ => throw new ArgumentException("Unsupported DH group") };
            var generator = new DHKeyPairGenerator();
            generator.Init(new DHKeyGenerationParameters(new SecureRandom(), _parameters));
            var pair = generator.GenerateKeyPair();
            _agreement.Init(pair.Private);
            Public = Pad(((DHPublicKeyParameters)pair.Public).Y.ToByteArrayUnsigned());
        }
        private byte[] Pad(byte[] value) {
            int size = (_parameters.P.BitLength + 7) / 8;
            if (value.Length > size) throw new CryptographicException("Invalid DH result length");
            byte[] result = new byte[size]; value.CopyTo(result, size - value.Length); return result;
        }
        public byte[] Calculate(ReadOnlySpan<byte> peer) {
            if (peer.Length != Public.Length) throw new CryptographicException("Invalid DH public length");
            var key = new DHPublicKeyParameters(new Org.BouncyCastle.Math.BigInteger(1, peer.ToArray()), _parameters);
            return Pad(_agreement.CalculateAgreement(key).ToByteArrayUnsigned());
        }
        public void Dispose() { }
    }

    internal static void SelfTest() {
        byte[] key = RandomNumberGenerator.GetBytes(16), iv = RandomNumberGenerator.GetBytes(16), data = RandomNumberGenerator.GetBytes(64);
        byte[] cipher = new byte[64], plain = new byte[64];
        using (var aes = new Ikev2.Protocol.CngCbc(key)) { aes.Transform(data, cipher, iv, true); aes.Transform(cipher, plain, iv, false); }
        if (!data.AsSpan().SequenceEqual(plain)) throw new Exception("AES platform round trip failed");
        using var first = Ikev2.Protocol.KeyAgreement.Create(14);
        using var second = Ikev2.Protocol.KeyAgreement.Create(14);
        byte[] a = first.Calculate(second.Public), b = second.Calculate(first.Public);
        if (!CryptographicOperations.FixedTimeEquals(a, b)) throw new Exception("DH interoperability failed");
        using var md4 = new L2tp.Engine.Cng.HashKey("MD4", 16, []);
        byte[] hash = new byte[16]; md4.Compute("abc"u8, hash);
        if (Convert.ToHexStringLower(hash) != "a448017aaf21d8525fc10ae87aa6729d") throw new Exception("MD4 functional vector failed");
        Console.WriteLine("Platform crypto functional checks passed");
    }
}
