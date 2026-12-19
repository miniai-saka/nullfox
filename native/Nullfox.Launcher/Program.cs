// SPDX-License-Identifier: MIT
using System.Buffers.Binary;
using System.Diagnostics;
using System.Formats.Tar;
using System.Security.Cryptography;

try {
    string self = Environment.ProcessPath ?? throw new IOException("No executable path");
    using var file = File.OpenRead(self);
    byte[] trailer = new byte[48]; file.Seek(-trailer.Length, SeekOrigin.End); file.ReadExactly(trailer);
    if (!trailer.AsSpan(40).SequenceEqual("NULLFOX1"u8)) throw new IOException("Missing portable payload");
    long length = BinaryPrimitives.ReadInt64LittleEndian(trailer);
    long start = file.Length - trailer.Length - length;
    if (length <= 0 || start <= 0) throw new IOException("Invalid portable payload");
    string digest = Convert.ToHexStringLower(trailer.AsSpan(8, 32));
    string parent = Path.GetDirectoryName(self)!;
    string runtime = Path.Combine(parent, ".nullfox-runtime", digest[..16]);
    Directory.CreateDirectory(Path.GetDirectoryName(runtime)!);
    // File-share locking also covers two simultaneous first launches.
    string lockPath = runtime + ".lock";
    FileStream? gate = null;
    for (int attempt = 0; gate == null; attempt++) {
        try { gate = new FileStream(lockPath, FileMode.OpenOrCreate, FileAccess.ReadWrite, FileShare.None); }
        catch (IOException) when (attempt < 600) { Thread.Sleep(100); }
    }
    using (gate) {
        if (!File.Exists(Path.Combine(runtime, ".complete"))) {
            string staging = runtime + ".staging-" + Guid.NewGuid().ToString("N");
            Directory.CreateDirectory(staging);
            try {
                file.Position = start;
                using (var limited = new PayloadStream(file, length)) {
                    byte[] actual = SHA256.HashData(limited);
                    if (!CryptographicOperations.FixedTimeEquals(actual, trailer.AsSpan(8,32))) throw new IOException("Portable payload checksum mismatch");
                }
                file.Position = start;
                using (var limited = new PayloadStream(file, length)) TarFile.ExtractToDirectory(limited, staging, overwriteFiles: false);
                File.WriteAllText(Path.Combine(staging, ".complete"), digest);
                if (Directory.Exists(runtime)) Directory.Delete(runtime, recursive: true);
                Directory.Move(staging, runtime);
            } catch { if (Directory.Exists(staging)) Directory.Delete(staging, recursive: true); throw; }
        }
    }
    string browser = Path.Combine(runtime, OperatingSystem.IsWindows() ? "nullfox.exe" : "nullfox");
    if (!File.Exists(browser)) browser = Path.Combine(runtime, OperatingSystem.IsWindows() ? "firefox.exe" : "firefox");
    string profile = Path.Combine(parent, "NullfoxData"); Directory.CreateDirectory(profile);
    var info = new ProcessStartInfo(browser) { UseShellExecute = false, WorkingDirectory = runtime };
    info.ArgumentList.Add("-no-remote"); info.ArgumentList.Add("-profile"); info.ArgumentList.Add(profile);
    foreach (string argument in args) info.ArgumentList.Add(argument);
    using var process = Process.Start(info) ?? throw new IOException("Cannot launch browser");
    process.WaitForExit(); return process.ExitCode;
} catch (Exception error) { Console.Error.WriteLine("Nullfox Portable: " + error.Message); return 1; }

sealed class PayloadStream(Stream source, long length) : Stream {
    private long remaining = length;
    public override bool CanRead => true; public override bool CanSeek => false; public override bool CanWrite => false;
    public override long Length => length; public override long Position { get => length - remaining; set => throw new NotSupportedException(); }
    public override int Read(byte[] buffer, int offset, int count) => Read(buffer.AsSpan(offset, count));
    public override int Read(Span<byte> buffer) { int count = source.Read(buffer[..(int)Math.Min(buffer.Length, remaining)]); remaining -= count; return count; }
    public override void Flush() { } public override long Seek(long offset, SeekOrigin origin) => throw new NotSupportedException();
    public override void SetLength(long value) => throw new NotSupportedException(); public override void Write(byte[] buffer, int offset, int count) => throw new NotSupportedException();
}
