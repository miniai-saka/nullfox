// SPDX-License-Identifier: MIT
const MODE = "nullfox.userAgent.mode";
const CUSTOM = "nullfox.userAgent.custom";
const OVERRIDE = "general.useragent.override";

export function validateUserAgent(value) {
  if (typeof value !== "string" || !/^[\x20-\x7e]{1,512}$/.test(value) || !value.trim()) {
    throw new Error("User-Agentは512文字以内の半角英数字・記号で入力してください。");
  }
  return value.trim();
}

export function firefoxUserAgent(os, version) {
  const major = /^\d+/.exec(version)?.[0];
  if (!major) throw new Error("ブラウザーのバージョンを確認できませんでした。");
  const platform = os === "WINNT" ? "Windows NT 10.0; Win64; x64" : "X11; Linux x86_64";
  return `Mozilla/5.0 (${platform}; rv:${major}.0) Gecko/20100101 Firefox/${major}.0`;
}

export const NullfoxUserAgent = {
  get current() {
    return Cc["@mozilla.org/network/protocol;1?name=http"].getService(Ci.nsIHttpProtocolHandler).userAgent;
  },
  settings() {
    const override = Services.prefs.getStringPref(OVERRIDE, "");
    let mode = Services.prefs.getStringPref(MODE, override ? "custom" : "default");
    if (!["default", "firefox", "custom"].includes(mode)) mode = override ? "custom" : "default";
    return { mode, custom: Services.prefs.getStringPref(CUSTOM, override), current: this.current };
  },
  apply(mode, custom = "") {
    if (!["default", "firefox", "custom"].includes(mode)) throw new Error("User-Agentの設定を確認してください。");
    const value = mode === "custom" ? validateUserAgent(custom)
      : mode === "firefox" ? firefoxUserAgent(Services.appinfo.OS, Services.appinfo.platformVersion) : "";
    if (mode === "default") Services.prefs.clearUserPref(OVERRIDE);
    else Services.prefs.setStringPref(OVERRIDE, value);
    if (mode === "custom") Services.prefs.setStringPref(CUSTOM, value);
    Services.prefs.setStringPref(MODE, mode);
    Services.prefs.savePrefFile(null);
    return this.settings();
  },
};
