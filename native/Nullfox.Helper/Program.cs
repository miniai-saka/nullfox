// SPDX-License-Identifier: MIT
using System.Text.Json;
using System.Text.Json.Serialization;

namespace Nullfox;

internal static class Program
{
    internal static readonly Lock OutputGate = new();
    internal static void Publish(BrokerEvent value) { lock (OutputGate) Console.WriteLine(JsonSerializer.Serialize(value, WireJson.Default.BrokerEvent)); }

    public static async Task<int> Main(string[] args) {
        bool diagnostics = false;
        try {
            if (args.Length > 0 && args[0] == "hash") return Hashing.Run(args.Skip(1).ToArray());
            if (args.SequenceEqual(["self-test"])) { ConnectRequest.SelfTest(); Hashing.SelfTest(); PlatformCrypto.SelfTest(); await StackBridge.SelfTestAsync(); return 0; }
            if (args.SequenceEqual(["self-test-pipe-peer"])) return await StackBridge.EchoTestFrameAsync();
            if (args.Length != 0) return 2;
            using var stop = new CancellationTokenSource();
            string? line = await Console.In.ReadLineAsync();
            if (line == null || line.Length > 32768) return 2;
            var request = JsonSerializer.Deserialize(line, WireJson.Default.ConnectRequest) ?? throw new ArgumentException("Invalid request");
            diagnostics = request.Diagnostics;
            request.Validate();
            // EOF from the parent, including a browser crash, tears down the tunnel.
            Task parent = Task.Run(async () => { while (await Console.In.ReadLineAsync() is string command) { if (command == "stop") break; } await stop.CancelAsync(); });
            try { await TunnelSession.RunAsync(request, stop.Token); }
            finally { await stop.CancelAsync(); }
            return 0;
        } catch (OperationCanceledException) { return 0; }
        catch (Exception error) {
            if (diagnostics) Console.Error.WriteLine(error);
            Publish(new("error", Message: "VPN helper failed. Check the profile and network connectivity.")); return 1;
        }
    }
}

internal sealed record ConnectRequest {
    // Setters let the generated JSON reader retain defaults for omitted fields.
    public string Protocol { get; set; } = "ikev2";
    public string Server { get; set; } = "";
    public string EndpointAddress { get; set; } = "";
    public string Psk { get; set; } = "";
    public string UserName { get; set; } = "";
    public string Password { get; set; } = "";
    public string LocalIdentity { get; set; } = "";
    public string LocalIdentityKind { get; set; } = "Fqdn";
    public string ServerIdentity { get; set; } = "";
    public string Dns { get; set; } = "";
    public int Mtu { get; set; } = 1360;
    public int DpdSeconds { get; set; } = 30;
    public int ChildRekeySeconds { get; set; } = 3300;
    public int IkeRekeySeconds { get; set; } = 25200;
    public int DhGroup { get; set; } = 14;
    public string IkeCipher { get; set; } = "Aes128";
    public string IkeIntegrity { get; set; } = "Sha1";
    public bool DefaultRoute { get; set; } = true;
    public string IncludedNetworks { get; set; } = "";
    public bool Diagnostics { get; set; }
    public void Validate() {
        if (Protocol is null || Server is null || EndpointAddress is null || Psk is null || UserName is null ||
            Password is null || LocalIdentity is null || LocalIdentityKind is null || ServerIdentity is null || Dns is null ||
            IkeCipher is null || IkeIntegrity is null || IncludedNetworks is null) throw new ArgumentException("Null profile field");
        if (Protocol is not ("ikev2" or "l2tp") || Uri.CheckHostName(Server) is not (UriHostNameType.Dns or UriHostNameType.IPv4) || Psk.Length is 0 or > 4096 || Password.Length > 1024 ||
            Mtu is < 576 or > 1400 || DpdSeconds is < 5 or > 600 || ChildRekeySeconds is < 60 or > 86400 || IkeRekeySeconds is < 300 or > 604800 || DhGroup is not (2 or 14 or 19 or 20)) throw new ArgumentException("Invalid profile");
        if (Protocol == "ikev2" && (LocalIdentity.Length == 0 || DhGroup == 2)) throw new ArgumentException("IKEv2 requires a local identity and DH14/19/20");
        if (LocalIdentityKind is not ("Fqdn" or "KeyId" or "Email" or "IPv4")) throw new ArgumentException("Invalid local identity type");
        if (Protocol == "l2tp" && (UserName.Length == 0 || Password.Length == 0 || DhGroup is not (2 or 14))) throw new ArgumentException("L2TP requires PPP credentials and DH2/14");
        if (!DefaultRoute && Nullfox.Ikev2.IpPrefix.ParseList(IncludedNetworks).Count == 0) throw new ArgumentException("Include at least one tunnel network");
        if (EndpointAddress.Length != 0 && !Nullfox.Ikev2.IpNumbers.TryIPv4(EndpointAddress, out _)) throw new ArgumentException("Invalid endpoint IPv4");
        foreach (string dns in Dns.Split(',', StringSplitOptions.TrimEntries | StringSplitOptions.RemoveEmptyEntries)) if (!Nullfox.Ikev2.IpNumbers.TryIPv4(dns, out _)) throw new ArgumentException("Invalid DNS IPv4");
    }
    internal static void SelfTest() {
        foreach (string json in new[] {
            """{"server":"vpn.invalid","psk":"fixture-key","localIdentity":"client.invalid"}""",
            """{"protocol":"l2tp","server":"vpn.invalid","psk":"fixture-key","userName":"fixture-user","password":"fixture-password"}"""
        }) {
            var request = JsonSerializer.Deserialize(json, WireJson.Default.ConnectRequest) ?? throw new IOException("Missing profile");
            request.Validate();
            if (!request.DefaultRoute || request.Mtu != 1360 || request.DpdSeconds != 30 || request.Dns != "" || request.LocalIdentityKind != "Fqdn")
                throw new IOException("Profile JSON defaults were not preserved");
        }
        var split = JsonSerializer.Deserialize("""{"server":"vpn.invalid","psk":"fixture-key","localIdentity":"client.invalid","defaultRoute":false}""", WireJson.Default.ConnectRequest)!;
        if (split.DefaultRoute) throw new IOException("Explicit split-route setting was lost");
        try { split.Validate(); throw new IOException("Missing split routes were accepted"); }
        catch (ArgumentException) { }
        Console.WriteLine("Profile serialization defaults passed");
    }
}

internal sealed record BrokerEvent(string State, int Port = 0, string Token = "", string Address = "", string[]? Dns = null, string Message = "");

[JsonSourceGenerationOptions(PropertyNamingPolicy = JsonKnownNamingPolicy.CamelCase)]
[JsonSerializable(typeof(ConnectRequest))]
[JsonSerializable(typeof(BrokerEvent))]
[JsonSerializable(typeof(Dictionary<string, string>))]
internal sealed partial class WireJson : JsonSerializerContext;
