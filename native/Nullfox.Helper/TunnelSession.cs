// SPDX-License-Identifier: MIT
using System.Buffers;
using System.Buffers.Binary;
using System.Diagnostics;
using System.Net;
using System.Net.Sockets;
using System.Security.Cryptography;
using System.Text;
using Nullfox.Ikev2.Protocol;
using L2 = Nullfox.L2tp;

namespace Nullfox;

internal static class TunnelSession
{
    internal static async Task RunAsync(ConnectRequest request, CancellationToken cancel) {
        IPAddress[] addresses = request.EndpointAddress.Length != 0 ? [IPAddress.Parse(request.EndpointAddress)]
            : await Dns.GetHostAddressesAsync(request.Server, AddressFamily.InterNetwork, cancel);
        IPAddress endpoint = addresses.FirstOrDefault(a => !IPAddress.IsLoopback(a) && a.AddressFamily == AddressFamily.InterNetwork)
            ?? throw new IOException("No endpoint IPv4");
        using var connected = CancellationTokenSource.CreateLinkedTokenSource(cancel);
        if (request.Protocol == "ikev2") await RunIkeAsync(request, endpoint, connected);
        else await RunL2tpAsync(request, endpoint, connected);
    }

    private static async Task RunIkeAsync(ConnectRequest request, IPAddress endpoint, CancellationTokenSource lifetime) {
        var profile = new Ikev2.VpnProfile {
            Name = "Nullfox", Server = request.Server, EndpointAddress = endpoint.ToString(),
            Authentication = Ikev2.Authentication.Psk, LocalIdentity = request.LocalIdentity,
            LocalIdentityKind = Enum.Parse<Ikev2.IdentityKind>(request.LocalIdentityKind),
            ServerIdentity = request.ServerIdentity, Mtu = request.Mtu, DpdSeconds = request.DpdSeconds,
            ChildRekeySeconds = request.ChildRekeySeconds, IkeRekeySeconds = request.IkeRekeySeconds,
            DhGroup = request.DhGroup, DefaultRoute = request.DefaultRoute, IncludedNetworks = request.IncludedNetworks,
        };
        profile.Validate(probe: true);
        using var ike = new IkeConnection(profile, endpoint, new Ikev2.VpnLog());
        byte[] secret = Encoding.UTF8.GetBytes(request.Psk);
        try { await ike.AuthenticateAsync(secret, lifetime.Token); }
        finally { CryptographicOperations.ZeroMemory(secret); }
        using var stack = await StackBridge.StartAsync(request, ike.Configuration.Address, ike.Configuration.Dns, lifetime.Token);
        Task receive = ike.Transport.StartReceiver(ike.Data, stack, lifetime.Token);
        Task maintain = ike.MaintainAsync(lifetime.Token);
        Task send = stack.ReadPacketsAsync((packet, workspace, output) => {
            int count = ike.Data.Encode(packet, workspace, output);
            if (count != 0) ike.Transport.SendEsp(output[..count]);
        }, lifetime.Token);
        try { await FinishAsync([receive, maintain, send], lifetime); }
        finally { ike.SendDisconnectSafe(); }
    }

    private static async Task RunL2tpAsync(ConnectRequest request, IPAddress endpoint, CancellationTokenSource lifetime) {
        var profile = new L2.Profile { Name = "Nullfox", Server = request.Server, UserName = request.UserName,
            Tunnel = L2.TunnelKind.L2tpPsk, PppAuth = L2.PppAuth.MschapV2, Mtu = request.Mtu, DpdSeconds = request.DpdSeconds,
            EchoSeconds = request.DpdSeconds, DhGroup = (L2.DhGroup)request.DhGroup,
            IkeCipher = Enum.Parse<L2.Cipher>(request.IkeCipher), EspCipher = Enum.Parse<L2.Cipher>(request.IkeCipher),
            IkeIntegrity = Enum.Parse<L2.Integrity>(request.IkeIntegrity), EspIntegrity = Enum.Parse<L2.Integrity>(request.IkeIntegrity),
            ChildRekeySeconds = request.ChildRekeySeconds, IkeRekeySeconds = request.IkeRekeySeconds };
        profile.Validate();
        var connection = new L2.ConnectionRequest(profile, new L2.SecretFields(request.Password, request.Psk));
        IPAddress local = L2.Engine.IkeChannel.LocalAddress(endpoint);
        using var handshake = CancellationTokenSource.CreateLinkedTokenSource(lifetime.Token);
        handshake.CancelAfter(TimeSpan.FromSeconds(150));
        await using var tunnel = await L2.Engine.L2tpTunnel.ConnectAsync(connection, local, endpoint, _ => { }, handshake.Token);
        using var ppp = new L2.Engine.PppSession(tunnel, connection, _ => { });
        var config = await ppp.NegotiateAsync(handshake.Token);
        PacketDiagnostics? diagnostics = request.Diagnostics ? new(config.Address) : null;
        using var stack = await StackBridge.StartAsync(request, config.Address, config.Dns, lifetime.Token);
        Task send = stack.ReadPacketsAsync((packet, _, _) => { diagnostics?.Sent(packet); ppp.SendIpv4(packet); }, lifetime.Token);
        Task receive = ReceiveAsync();
        Task maintain = MaintainAsync();
        await FinishAsync([send, receive, maintain], lifetime);
        async Task ReceiveAsync() {
            while (!lifetime.IsCancellationRequested) {
                var packet = await ppp.ReceiveIpv4Async(lifetime.Token);
                diagnostics?.Received(packet.Span); stack.WritePacket(packet.Span);
            }
        }
        async Task MaintainAsync() {
            using var timer = new PeriodicTimer(TimeSpan.FromSeconds(1));
            int ticks = 0;
            while (await timer.WaitForNextTickAsync(lifetime.Token)) {
                ppp.Tick(Environment.TickCount64);
                if (++ticks % 5 == 0) diagnostics?.Summary();
            }
        }
    }

    private static async Task FinishAsync(Task[] tasks, CancellationTokenSource lifetime) {
        Task first = await Task.WhenAny(tasks);
        await lifetime.CancelAsync();
        try { await first; if (!first.IsCanceled) throw new IOException("Tunnel worker stopped"); }
        finally { try { await Task.WhenAll(tasks); } catch when (lifetime.IsCancellationRequested) { } }
    }

    private static void SendDisconnectSafe(this IkeConnection connection) { try { connection.SendDisconnect(); } catch { } }
}

internal delegate void PacketConsumer(ReadOnlySpan<byte> packet, Span<byte> workspace, Span<byte> output);

internal sealed class StackBridge : IPacketSink, IDisposable
{
    private readonly Process _process;
    private readonly Stream _input, _output;
    private readonly Lock _gate = new();
    private readonly CancellationTokenRegistration _stop;
    private StackBridge(Process process, CancellationToken cancel) {
        _process = process; _input = process.StandardInput.BaseStream; _output = process.StandardOutput.BaseStream;
        _stop = cancel.Register(() => { try { process.Kill(entireProcessTree: true); } catch { } });
    }
    public static async Task<StackBridge> StartAsync(ConnectRequest request, IPAddress address, IPAddress[] negotiated, CancellationToken cancel) {
        string[] dns = request.Dns.Split(',', StringSplitOptions.TrimEntries | StringSplitOptions.RemoveEmptyEntries);
        if (dns.Length == 0) dns = negotiated.Select(x => x.ToString()).ToArray();
        if (dns.Length == 0) throw new IOException("No tunnel DNS: configure DNS IPv4 addresses");
        string executable = Path.Combine(AppContext.BaseDirectory, OperatingSystem.IsWindows() ? "nullfox-net.exe" : "nullfox-net");
        var info = new ProcessStartInfo(executable) { UseShellExecute = false, CreateNoWindow = true,
            RedirectStandardInput = true, RedirectStandardOutput = true, RedirectStandardError = true };
        info.Environment["NULLFOX_NET_CONFIG"] = System.Text.Json.JsonSerializer.Serialize(new NetConfiguration {
            Address = address.ToString(), Dns = dns, Mtu = request.Mtu,
            Token = Convert.ToHexStringLower(RandomNumberGenerator.GetBytes(32)),
            Routes = request.DefaultRoute ? ["0.0.0.0/0"] : request.IncludedNetworks.Split([',', ';', ' ', '\n'], StringSplitOptions.RemoveEmptyEntries),
            Diagnostics = request.Diagnostics
        }, NetJson.Default.NetConfiguration);
        var process = Process.Start(info) ?? throw new IOException("Cannot start network stack");
        var bridge = new StackBridge(process, cancel);
        try {
            string? line = await process.StandardError.ReadLineAsync(cancel).AsTask().WaitAsync(TimeSpan.FromSeconds(15), cancel);
            var ready = System.Text.Json.JsonSerializer.Deserialize(line ?? "", WireJson.Default.BrokerEvent) ?? throw new IOException("No stack readiness");
            if (ready.State != "connected" || ready.Port is < 1024 or > 65535 || ready.Token.Length != 64) throw new IOException("Invalid stack readiness");
            Program.Publish(ready with { Address = address.ToString(), Dns = dns });
            _ = Task.Run(async () => {
                while (await process.StandardError.ReadLineAsync(cancel) is string diagnostic) {
                    try {
                        var value = System.Text.Json.JsonSerializer.Deserialize(diagnostic, WireJson.Default.BrokerEvent);
                        if (value?.State is "icmp-pass" or "icmp-fail") Program.Publish(new(value.State));
                    } catch { }
                }
            }, cancel);
            return bridge;
        } catch { bridge.Dispose(); throw; }
    }
    public bool WritePacket(ReadOnlySpan<byte> packet) {
        lock (_gate) {
            Span<byte> header = stackalloc byte[4]; BinaryPrimitives.WriteInt32BigEndian(header, packet.Length);
            // Process.StandardInput.BaseStream buffers small writes. A complete frame
            // must reach the stack immediately, including DNS and TCP SYN/ACK packets.
            try { _input.Write(header); _input.Write(packet); _input.Flush(); return true; } catch (IOException) { return false; }
        }
    }
    internal static async Task SelfTestAsync() {
        using var cancel = new CancellationTokenSource(TimeSpan.FromSeconds(10));
        var info = new ProcessStartInfo(Environment.ProcessPath!) {
            UseShellExecute = false, CreateNoWindow = true,
            RedirectStandardInput = true, RedirectStandardOutput = true, RedirectStandardError = true
        };
        info.ArgumentList.Add("self-test-pipe-peer");
        var process = Process.Start(info) ?? throw new IOException("Cannot start pipe self-test");
        using var bridge = new StackBridge(process, cancel.Token);
        byte[] packet = new byte[20]; packet[0] = 0x45; packet[^1] = 0xa7;
        if (!bridge.WritePacket(packet)) throw new IOException("Packet pipe write failed");
        byte[] received = new byte[packet.Length];
        await process.StandardOutput.BaseStream.ReadExactlyAsync(received, cancel.Token);
        await process.WaitForExitAsync(cancel.Token);
        if (process.ExitCode != 0 || !packet.AsSpan().SequenceEqual(received)) throw new IOException("Packet pipe round trip failed");
        Console.WriteLine("Small-packet process pipe round trip passed");
    }
    internal static async Task<int> EchoTestFrameAsync() {
        using var cancel = new CancellationTokenSource(TimeSpan.FromSeconds(10));
        using var input = Console.OpenStandardInput(); using var output = Console.OpenStandardOutput();
        byte[] header = new byte[4], packet = new byte[20];
        await input.ReadExactlyAsync(header, cancel.Token);
        if (BinaryPrimitives.ReadInt32BigEndian(header) != packet.Length) return 2;
        await input.ReadExactlyAsync(packet, cancel.Token);
        await output.WriteAsync(packet, cancel.Token); await output.FlushAsync(cancel.Token);
        return 0;
    }
    public async Task ReadPacketsAsync(PacketConsumer consume, CancellationToken cancel) {
        byte[] packet = ArrayPool<byte>.Shared.Rent(65536), workspace = ArrayPool<byte>.Shared.Rent(65536), output = ArrayPool<byte>.Shared.Rent(65536);
        byte[] header = new byte[4];
        try {
            while (!cancel.IsCancellationRequested) {
                await _output.ReadExactlyAsync(header, cancel);
                int size = BinaryPrimitives.ReadInt32BigEndian(header);
                if (size is < 20 or > 65535) throw new IOException("Invalid packet frame");
                await _output.ReadExactlyAsync(packet.AsMemory(0, size), cancel);
                consume(packet.AsSpan(0, size), workspace, output);
            }
        } finally {
            foreach (byte[] buffer in new[] { packet, workspace, output }) { CryptographicOperations.ZeroMemory(buffer); ArrayPool<byte>.Shared.Return(buffer); }
        }
    }
    public void Dispose() { _stop.Dispose(); try { if (!_process.HasExited) _process.Kill(entireProcessTree: true); } catch { } _process.Dispose(); }
}

internal sealed record NetConfiguration {
    public string Address { get; init; } = "";
    public string[] Dns { get; init; } = [];
    public int Mtu { get; init; }
    public string Token { get; init; } = "";
    public string[] Routes { get; init; } = [];
    public bool Diagnostics { get; init; }
}
[System.Text.Json.Serialization.JsonSourceGenerationOptions(PropertyNamingPolicy = System.Text.Json.Serialization.JsonKnownNamingPolicy.CamelCase)]
[System.Text.Json.Serialization.JsonSerializable(typeof(NetConfiguration))]
internal sealed partial class NetJson : System.Text.Json.Serialization.JsonSerializerContext;
