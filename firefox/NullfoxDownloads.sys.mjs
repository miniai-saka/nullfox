// SPDX-License-Identifier: MIT
import { Subprocess } from "resource://gre/modules/Subprocess.sys.mjs";
import { NetUtil } from "resource://gre/modules/NetUtil.sys.mjs";
import { setTimeout, clearTimeout } from "resource://gre/modules/Timer.sys.mjs";
import { helperPath } from "resource:///modules/NullfoxService.sys.mjs";
import { backoff, validRange, selectedHashes } from "resource:///modules/NullfoxPolicy.sys.mjs";

const pref = (key, fallback) => typeof fallback === "number"
  ? Services.prefs.getIntPref(`nullfox.downloads.${key}`, fallback)
  : Services.prefs.getStringPref(`nullfox.downloads.${key}`, fallback);
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
const header = (channel, key) => { try { return channel.getResponseHeader(key); } catch { return ""; } };
function settings() {
  return { retries: Math.max(0, Math.min(20, pref("retries", 3))), base: Math.max(100, pref("backoffMs", 1000)),
    cap: Math.max(100, pref("maxBackoffMs", 60000)), timeout: Math.max(1000, pref("timeoutMs", 30000)),
    failed: pref("failedFiles", "keep"), hashes: selectedHashes(pref("hashes", '["SHA-256"]')) };
}

class HashWorker {
  static async start(names) {
    const value = new HashWorker();
    value.process = await Subprocess.call({ command: helperPath(), arguments: ["hash", ...names], stderr: "ignore" });
    return value;
  }
  write(bytes) { return this.process.stdin.write(bytes.byteOffset === 0 && bytes.byteLength === bytes.buffer.byteLength
    ? bytes.buffer : bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.byteLength)); }
  async finish() {
    await this.process.stdin.close();
    let result = "", chunk;
    while ((chunk = await this.process.stdout.readString())) { result += chunk; if (result.length > 32768) throw new Error("Invalid hash response"); }
    const { exitCode } = await this.process.wait();
    if (exitCode !== 0) throw new Error("Hash calculation failed");
    return JSON.parse(result);
  }
  abort() { this.process?.kill(); }
}

export const NullfoxDownloads = {
  get enabled() { return Services.prefs.getBoolPref("nullfox.downloads.null", false); },
  settings,
  confirmDiscard() {
    const flags = Ci.nsIPromptService.BUTTON_POS_0 * Ci.nsIPromptService.BUTTON_TITLE_IS_STRING +
      Ci.nsIPromptService.BUTTON_POS_1 * Ci.nsIPromptService.BUTTON_TITLE_CANCEL + Ci.nsIPromptService.BUTTON_POS_1_DEFAULT;
    return Services.prompt.confirmEx(null, "ファイルを保存せず破棄します", "nullモードがオンです。受信した内容は保存されず、後から開くことはできません。続行しますか？",
      flags, "破棄して続行", null, null, null, {}) === 0;
  },
  async prepare(download) {
    if (this.enabled && !(download.saver instanceof NullfoxSaver)) {
      const saver = new NullfoxSaver(); saver.download = download; download.saver = saver;
    }
    if (download.saver instanceof NullfoxSaver) { download.nullfoxDiscarded = true; download.launchWhenSucceeded = false; }
    else if (settings().failed !== "delete") download.tryToKeepPartialData = true;
  },
  async execute(download, progress, properties) {
    if (download.saver instanceof NullfoxSaver) return download.saver.execute(progress, properties);
    const policy = settings();
    for (let attempt = 0; ; attempt++) {
      let last = Date.now(), timer, timedOut = false;
      const watch = () => {
        if (Date.now() - last >= policy.timeout) { timedOut = true; download.saver.cancel(); }
        else timer = setTimeout(watch, Math.min(1000, policy.timeout));
      };
      timer = setTimeout(watch, Math.min(1000, policy.timeout));
      try {
        await download.saver.execute((...values) => { last = Date.now(); progress(...values); }, properties);
        clearTimeout(timer);
        if (policy.hashes.length) {
          const worker = await HashWorker.start(policy.hashes);
          try {
            const size = (await IOUtils.stat(download.target.path)).size;
            for (let offset = 0; offset < size; offset += 256 * 1024) {
              if (download._promiseCanceled) throw new Error("Canceled");
              await worker.write(await IOUtils.read(download.target.path, { offset, maxBytes: Math.min(256 * 1024, size - offset) }));
            }
            download.nullfoxHashes = await worker.finish(); download._notifyChange();
          } catch (error) { worker.abort(); download.nullfoxHashError = "ハッシュ計算に失敗しました。"; download._notifyChange(); }
        }
        return;
      } catch (error) {
        clearTimeout(timer);
        const resumeRejected = [Cr.NS_ERROR_ENTITY_CHANGED, Cr.NS_ERROR_NOT_RESUMABLE].includes(error.result);
        if (download._promiseCanceled || download.canceled || attempt >= policy.retries ||
            (!timedOut && !resumeRejected && !error.becauseSourceFailed)) {
          if (policy.failed === "quarantine" && download.target.partFilePath && !download._promiseCanceled) {
            try { await IOUtils.move(download.target.partFilePath, download.target.partFilePath + ".failed", { noOverwrite: true }); download.hasPartialData = false; } catch {}
          }
          throw error;
        }
        if (resumeRejected) { await download.saver.removeData(false); download.saver.entityID = null; }
        await sleep(backoff(attempt, policy.base, policy.cap));
        if (download._promiseCanceled || download.canceled) throw error;
      }
    }
  },
};

export class NullfoxSaver {
  constructor(serialized = {}) { this.hashes = serialized.hashes || {}; this.download = null; this._canceled = false; }
  toSerializable() { return { type: "nullfox", hashes: this.hashes }; }
  cancel() { this._canceled = true; this.channel?.cancel(Cr.NS_BINDING_ABORTED); this.worker?.abort(); this.external?.request.cancel(Cr.NS_BINDING_ABORTED); }
  async removeData() { this.worker?.abort(); }
  getSha256Hash() { return null; }
  getSignatureInfo() { return null; }
  getRedirects() { return null; }

  async execute(progress, properties) {
    this._canceled = false; this.count = 0; this.validator = ""; this.resume = false;
    if (!NullfoxDownloads.confirmDiscard()) {
      this.download.cancel().catch(() => {});
      this.cancel(); throw Components.Exception("Null download canceled", Cr.NS_BINDING_ABORTED);
    }
    const policy = settings();
    this.progress = progress; this.properties = properties;
    this.worker = await HashWorker.start(policy.hashes);
    try {
      for (let attempt = 0; ; attempt++) {
        if (this._canceled) throw Components.Exception("Canceled", Cr.NS_BINDING_ABORTED);
        if (attempt && !this.resume) { this.worker.abort(); this.worker = await HashWorker.start(policy.hashes); this.count = 0; }
        try {
          await this.transfer(policy.timeout);
          this.hashes = await this.worker.finish(); this.worker = null;
          this.download.nullfoxHashes = this.hashes; this.download.nullfoxDiscarded = true;
          this.download.target.exists = false; this.download.target.size = 0;
          this.download.currentBytes = this.count; this.download.totalBytes = this.count;
          this.download.hasProgress = true;
          this.download._notifyChange(); return;
        } catch (error) {
          if (this._canceled || this.download._promiseCanceled || error.nonRetryable || attempt >= policy.retries) throw error;
          await sleep(backoff(attempt, policy.base, policy.cap));
        }
      }
    } finally { this.worker?.abort(); this.worker = null; }
  }

  async transfer(timeout) {
    const done = Promise.withResolvers();
    this.pending = Promise.resolve(); this.expected = -1;
    let timer;
    const failStream = (request, error) => {
      this.streamError = error; this.resume = false;
      request.cancel(error.result || Cr.NS_ERROR_FAILURE);
      try { request.resume(); } catch {}
    };
    const resetTimer = () => {
      clearTimeout(timer);
      timer = setTimeout(() => {
        this.worker?.abort();
        if (this.channel) failStream(this.channel, Components.Exception("Download timed out", Cr.NS_ERROR_NET_TIMEOUT));
      }, timeout);
    };
    const initialOffset = this.count;
    const listener = {
      QueryInterface: ChromeUtils.generateQI(["nsIStreamListener", "nsIRequestObserver"]),
      onStartRequest: channel => {
        this.channel = channel; resetTimer();
        try {
          // A failed channel has no HTTP response status or response headers.
          if (!Components.isSuccessCode(channel.status)) return;
          if (channel instanceof Ci.nsIHttpChannel) {
            this.replayable = channel.requestMethod === "GET";
            const status = channel.responseStatus;
            const range = header(channel, "Content-Range");
            const etag = header(channel, "ETag"), modified = header(channel, "Last-Modified");
            const validator = etag && !etag.startsWith("W/") ? etag : modified;
            if (status === 206 && (!validRange(range, initialOffset) || (initialOffset && this.validator !== validator))) {
              this.resume = false; channel.cancel(Cr.NS_ERROR_ENTITY_CHANGED); return;
            }
            if (initialOffset && this.resume && status !== 206) {
              this.resume = false;
              if (status === 200) {
                channel.suspend(); this.count = 0;
                this.pending = this.pending.then(async () => {
                  this.worker.abort(); this.worker = await HashWorker.start(settings().hashes); channel.resume();
                }).catch(error => failStream(channel, error));
              } else { channel.cancel(Cr.NS_ERROR_NOT_RESUMABLE); return; }
            }
            if (status < 200 || status >= 300) {
              this.httpStatus = status; channel.cancel(Cr.NS_ERROR_FAILURE); return;
            }
            if (this.download.source.allowHttpStatus && !this.download.source.allowHttpStatus(this.download, status)) {
              this.nonRetryable = true; channel.cancel(Cr.NS_ERROR_FAILURE); return;
            }
            this.validator = validator;
            this.resume = !!this.validator && this.replayable && !header(channel, "Content-Encoding");
            if (status === 206) this.expected = Number(range.split("/")[1]);
            else if (!header(channel, "Content-Encoding") && channel.contentLength >= 0) this.expected = this.count + channel.contentLength;
          } else { this.resume = false; this.replayable = false; }
          this.properties({ contentType: channel.contentType });
        } catch (error) {
          failStream(channel, error);
        }
      },
      onDataAvailable: (request, input, _offset, count) => {
        resetTimer(); request.suspend();
        const stream = Cc["@mozilla.org/binaryinputstream;1"].createInstance(Ci.nsIBinaryInputStream);
        stream.setInputStream(input);
        const bytes = new Uint8Array(count); stream.readArrayBuffer(count, bytes.buffer);
        this.pending = this.pending.then(async () => {
          if (this._canceled) throw new Error("Canceled");
          await this.worker.write(bytes); this.count += count;
          this.progress(this.count, this.expected, false); request.resume(); resetTimer();
        }).catch(error => failStream(request, error));
      },
      onStopRequest: (_request, status) => {
        clearTimeout(timer);
        this.pending.then(() => {
          clearTimeout(timer);
          if (!Components.isSuccessCode(status) || this.streamError || (this.expected >= 0 && this.count !== this.expected)) {
            const error = Components.Exception("Download transfer failed", status || Cr.NS_ERROR_NET_RESET);
            error.nonRetryable = this.nonRetryable || this.replayable === false || (this.httpStatus && ![408,429,500,502,503,504].includes(this.httpStatus));
            this.httpStatus = 0; this.streamError = null; done.reject(error);
          } else done.resolve();
        }, done.reject);
      },
    };
    if (this.external) {
      const external = this.external; this.external = null;
      external.listener.delegate = listener; listener.onStartRequest(external.request); external.request.resume();
    } else {
      const source = this.download.source;
      const options = { uri: source.url, contentPolicyType: Ci.nsIContentPolicy.TYPE_SAVEAS_DOWNLOAD,
        ...(source.loadingPrincipal ? { loadingPrincipal: source.loadingPrincipal,
          triggeringPrincipal: Services.scriptSecurityManager.getSystemPrincipal(), securityFlags: Ci.nsILoadInfo.SEC_ALLOW_CROSS_ORIGIN_SEC_CONTEXT_IS_NULL }
          : { loadUsingSystemPrincipal: true }) };
      const channel = NetUtil.newChannel(options); this.channel = channel;
      if (channel instanceof Ci.nsIPrivateBrowsingChannel) channel.setPrivate(source.isPrivate);
      if (source.userContextId) channel.loadInfo.originAttributes = { ...channel.loadInfo.originAttributes, userContextId: source.userContextId };
      if (channel instanceof Ci.nsIHttpChannel) {
        if (source.referrerInfo) channel.referrerInfo = source.referrerInfo;
        if (source.cookieJarSettings) channel.loadInfo.cookieJarSettings = source.cookieJarSettings;
        if (source.authHeader) channel.setRequestHeader("Authorization", source.authHeader, true);
        channel.setRequestHeader("Accept-Encoding", "identity", false);
        if (this.count && this.resume) { channel.setRequestHeader("Range", `bytes=${this.count}-`, false); channel.setRequestHeader("If-Range", this.validator, false); }
        if (channel instanceof Ci.nsIHttpChannelInternal) { channel.channelIsForDownload = true; channel.forceAllowThirdPartyCookie = true; }
      }
      if (source.adjustChannel) await source.adjustChannel(channel);
      resetTimer(); channel.asyncOpen(listener);
    }
    try { await done.promise; } finally { clearTimeout(timer); this.channel = null; }
  }
}
