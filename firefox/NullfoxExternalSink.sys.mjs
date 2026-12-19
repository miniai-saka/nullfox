// SPDX-License-Identifier: MIT
import { Downloads } from "resource://gre/modules/Downloads.sys.mjs";
import { PrivateBrowsingUtils } from "resource://gre/modules/PrivateBrowsingUtils.sys.mjs";

export class NullfoxExternalSink {
  QueryInterface = ChromeUtils.generateQI(["nsIStreamListener", "nsIRequestObserver"]);
  onStartRequest(request) {
    request.suspend();
    this.start(request).catch(() => { request.cancel(Cr.NS_BINDING_ABORTED); try { request.resume(); } catch {} });
  }
  async start(request) {
    const channel = request.QueryInterface(Ci.nsIChannel);
    let name = "null-download";
    try { name = channel.contentDispositionFilename || name; } catch {}
    name = name.replace(/[\\/\x00-\x1f<>:"|?*]/g, "_").slice(0, 160) || "null-download";
    const download = await Downloads.createDownload({ source: { url: channel.URI.spec,
      isPrivate: PrivateBrowsingUtils.isChannelPrivate(channel), userContextId: channel.loadInfo.originAttributes.userContextId,
      loadingPrincipal: channel.loadInfo.loadingPrincipal, cookieJarSettings: channel.loadInfo.cookieJarSettings },
      target: PathUtils.join(PathUtils.tempDir, name), saver: { type: "nullfox" } });
    download.nullfoxDiscarded = true;
    download.saver.external = { request, listener: this };
    const list = await Downloads.getList(download.source.isPrivate ? Downloads.PRIVATE : Downloads.PUBLIC);
    await list.add(download);
    await download.start();
  }
  onDataAvailable(...args) { if (this.delegate) this.delegate.onDataAvailable(...args); else args[0].cancel(Cr.NS_BINDING_ABORTED); }
  onStopRequest(...args) { this.delegate?.onStopRequest(...args); this.delegate = null; }
}
