// SPDX-License-Identifier: MIT
using System.Buffers.Binary;
using System.Net;

namespace Nullfox;

internal sealed class PacketDiagnostics(IPAddress expectedSource)
{
    private readonly byte[] _source = expectedSource.GetAddressBytes();
    private long _sent, _received;
    public void Sent(ReadOnlySpan<byte> packet) {
        long count = Interlocked.Increment(ref _sent);
        if (count <= 12) Describe("tx", packet);
    }
    public void Received(ReadOnlySpan<byte> packet) {
        long count = Interlocked.Increment(ref _received);
        if (count <= 12) Describe("rx", packet);
    }
    public void Summary() => Console.Error.WriteLine($"[packet] tx={Interlocked.Read(ref _sent)} rx={Interlocked.Read(ref _received)}");
    private void Describe(string direction, ReadOnlySpan<byte> packet) {
        int header = packet.Length >= 20 ? (packet[0] & 15) * 4 : 0;
        bool valid = header >= 20 && header <= packet.Length && packet[0] >> 4 == 4 &&
            BinaryPrimitives.ReadUInt16BigEndian(packet[2..]) == packet.Length && Fold(Sum(packet[..header])) == 65535;
        string transport = "not-checked";
        if (valid && (BinaryPrimitives.ReadUInt16BigEndian(packet[6..]) & 0x3fff) == 0 && packet[9] is 6 or 17) {
            var body = packet[header..];
            if (packet[9] == 17 && body.Length >= 8 && BinaryPrimitives.ReadUInt16BigEndian(body[6..]) == 0)
                transport = "udp-omitted";
            else {
                uint sum = Sum(packet.Slice(12, 8)) + packet[9] + (uint)body.Length + Sum(body);
                transport = Fold(sum) == 65535 ? "valid" : "invalid";
            }
        }
        bool sourceMatches = valid && packet.Slice(12, 4).SequenceEqual(_source);
        bool destinationMatches = valid && packet.Slice(16, 4).SequenceEqual(_source);
        string detail = valid ? $"protocol={packet[9]}" : "";
        if (valid && packet[9] == 6 && packet.Length >= header + 20) detail += $" tcp-flags=0x{packet[header + 13]:x2}";
        if (valid && packet[9] == 1 && packet.Length >= header + 2) detail += $" icmp={packet[header]}/{packet[header + 1]}";
        Console.Error.WriteLine($"[packet] {direction} bytes={packet.Length} ipv4-valid={valid} transport={transport} assigned-source={sourceMatches} assigned-destination={destinationMatches} {detail}");
    }
    private static uint Sum(ReadOnlySpan<byte> value) {
        uint sum = 0;
        int index = 0;
        for (; index + 1 < value.Length; index += 2) sum += BinaryPrimitives.ReadUInt16BigEndian(value[index..]);
        if (index < value.Length) sum += (uint)value[index] << 8;
        return sum;
    }
    private static uint Fold(uint sum) {
        while (sum >> 16 != 0) sum = (sum & 65535) + (sum >> 16);
        return sum;
    }
}
