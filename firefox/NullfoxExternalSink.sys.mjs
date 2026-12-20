// SPDX-License-Identifier: MIT
import { Downloads } from "resource://gre/modules/Downloads.sys.mjs";

export class NullfoxExternalSink {
  QueryInterface = ChromeUtils.generateQI(["nsIStreamListener", "nsIRequestObserver"]);
  onStartRequest(request) {
    request.suspend();
    this.start(request).catch(error => {
      console.error("Nullfox null download failed", error);
      request.cancel(Cr.NS_BINDING_ABORTED); try { request.resume(); } catch {}
    });
  }
  async start(request) {
    const channel = request.QueryInterface(Ci.nsIChannel);
    const attributes = channel.loadInfo.originAttributes;
    const isPrivate = channel instanceof Ci.nsIPrivateBrowsingChannel
      ? channel.QueryInterface(Ci.nsIPrivateBrowsingChannel).isChannelPrivate
      : attributes.privateBrowsingId > 0;
    let name = "null-download";
    try { name = channel.contentDispositionFilename || name; } catch {}
    name = name.replace(/[\\/\x00-\x1f<>:"|?*]/g, "_").slice(0, 160) || "null-download";
    const download = await Downloads.createDownload({ source: { url: channel.URI.spec,
      isPrivate, userContextId: attributes.userContextId,
      loadingPrincipal: channel.loadInfo.loadingPrincipal, cookieJarSettings: channel.loadInfo.cookieJarSettings },
      target: PathUtils.join(PathUtils.tempDir, name), saver: { type: "nullfox" } });
    download.nullfoxDiscarded = true;
    download.saver.external = { request, listener: this };
    const list = await Downloads.getList(download.source.isPrivate ? Downloads.PRIVATE : Downloads.PUBLIC);
    await list.add(download);
    try { await download.start(); }
    catch (error) {
      if (!download.canceled) throw error;
      request.cancel(Cr.NS_BINDING_ABORTED); try { request.resume(); } catch {}
    }
  }
  onDataAvailable(...args) { if (this.delegate) this.delegate.onDataAvailable(...args); else args[0].cancel(Cr.NS_BINDING_ABORTED); }
  onStopRequest(...args) { this.delegate?.onStopRequest(...args); this.delegate = null; }
}
