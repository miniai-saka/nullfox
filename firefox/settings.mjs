// SPDX-License-Identifier: MIT
// The document's module loader has a separate module map. Stateful services must
// come from the same privileged loader used by BrowserGlue and DownloadCore.
const { NullfoxService: vpn } = ChromeUtils.importESModule("resource:///modules/NullfoxService.sys.mjs");
const { HASHES } = ChromeUtils.importESModule("resource:///modules/NullfoxPolicy.sys.mjs");
const { NullfoxDownloads } = ChromeUtils.importESModule("resource:///modules/NullfoxDownloads.sys.mjs");
const { NullfoxUserAgent } = ChromeUtils.importESModule("resource:///modules/NullfoxUserAgent.sys.mjs");

const $ = id => document.getElementById(id);
let selected = vpn.activeId || vpn.profiles[0]?.id || "";
const numberKeys = new Set(["mtu", "dpdSeconds", "childRekeySeconds", "ikeRekeySeconds", "dhGroup"]);
function feedback(message) { $("feedback").textContent = message; }
async function act(callback) { try { await callback(); } catch (error) { feedback(error.message); } }

function showProfile(id) {
  selected = id;
  const profile = vpn.profiles.find(p => p.id === id) || vpn.defaults;
  for (const [key, value] of Object.entries(vpn.defaults)) {
    const input = $(key);
    if (typeof value === "boolean") input.checked = profile[key] ?? value;
    else input.value = profile[key] ?? value;
  }
  $("psk").value = ""; $("password").value = "";
  const readonly = !!id && id === vpn.activeId;
  $("profile-fields").disabled = readonly; $("readonly").hidden = !readonly;
  $("remove").disabled = !id || readonly;
  $("profiles").value = id;
}
function refresh() {
  const select = $("profiles"); select.replaceChildren();
  const profiles = vpn.profiles;
  if (selected && !profiles.some(p => p.id === selected)) showProfile(profiles[0]?.id || "");
  if (!selected) { const empty = document.createElement("option"); empty.value = ""; empty.textContent = profiles.length ? "新しいプロファイル" : "プロファイルがありません"; select.append(empty); }
  for (const profile of profiles) { const option = document.createElement("option"); option.value = profile.id; option.textContent = `${profile.name} · ${profile.protocol === "ikev2" ? "IKEv2" : "L2TP"}`; select.append(option); }
  select.value = selected;
  $("vpn-status").textContent = vpn.message || (vpn.armed ? "未接続 · VPN保護により通信を遮断しています" : "未接続 · 通常の接続を使用しています");
  $("connect").disabled = !select.value || !!vpn.activeId;
  $("disconnect").disabled = !vpn.activeId;
  $("release").disabled = !vpn.armed;
  const readonly = !!selected && selected === vpn.activeId;
  $("profile-fields").disabled = readonly; $("readonly").hidden = !readonly; $("remove").disabled = !selected || readonly;
}
vpn.init();
const observer = { observe: refresh };
Services.obs.addObserver(observer, "nullfox-status");
window.addEventListener("unload", () => Services.obs.removeObserver(observer, "nullfox-status"), { once: true });
$("profiles").addEventListener("change", () => { showProfile($("profiles").value); refresh(); });
$("add").addEventListener("click", () => { showProfile(""); refresh(); $("name").focus(); });
$("connect").addEventListener("click", () => act(() => vpn.connect($("profiles").value)));
$("disconnect").addEventListener("click", () => act(() => vpn.disconnect()));
$("release").addEventListener("click", () => act(async () => {
  if (Services.prompt.confirm(window, "VPN保護を解除", "通常のインターネット接続に戻しますか？")) await vpn.release();
}));
$("remove").addEventListener("click", () => act(async () => {
  if (Services.prompt.confirm(window, "プロファイルを削除", "選択したプロファイルを削除しますか？")) { await vpn.remove(selected); selected = vpn.profiles[0]?.id || ""; refresh(); showProfile(selected); }
}));
$("profile-form").addEventListener("submit", event => {
  event.preventDefault(); act(async () => {
    const profile = { id: selected };
    for (const [key, value] of Object.entries(vpn.defaults)) profile[key] = typeof value === "boolean" ? $(key).checked : numberKeys.has(key) ? Number($(key).value) : $(key).value.trim();
    selected = await vpn.save(profile, { psk: $("psk").value, password: $("password").value });
    refresh(); showProfile(selected); feedback("プロファイルを保存しました。");
  });
});
$("null-mode").checked = NullfoxDownloads.enabled;
$("null-mode").addEventListener("change", () => { Services.prefs.setBoolPref("nullfox.downloads.null", $("null-mode").checked); Services.prefs.savePrefFile(null); });
const policy = NullfoxDownloads.settings();
for (const name of HASHES) {
  const label = document.createElement("label"); label.className = "check";
  const input = document.createElement("input"); input.type = "checkbox"; input.value = name; input.checked = policy.hashes.includes(name);
  label.append(input, document.createTextNode(name)); $("hashes").append(label);
  input.addEventListener("change", () => { const values = [...$("hashes").querySelectorAll("input:checked")].map(el => el.value); Services.prefs.setStringPref("nullfox.downloads.hashes", JSON.stringify(values)); Services.prefs.savePrefFile(null); });
}
for (const [key, value] of Object.entries({ retries: policy.retries, backoffMs: policy.base, maxBackoffMs: policy.cap, timeoutMs: policy.timeout, failedFiles: policy.failed })) {
  $(key).value = value;
  $(key).addEventListener("change", () => {
    if (!$(key).checkValidity()) { $(key).reportValidity(); return; }
    if (typeof value === "number") Services.prefs.setIntPref(`nullfox.downloads.${key}`, Number($(key).value));
    else Services.prefs.setStringPref(`nullfox.downloads.${key}`, $(key).value);
    Services.prefs.savePrefFile(null);
  });
}
function refreshUserAgent() {
  const value = NullfoxUserAgent.settings();
  $("ua-mode").value = value.mode; $("ua-custom").value = value.custom;
  $("ua-custom").disabled = value.mode !== "custom";
  $("ua-current").value = value.current;
}
$("ua-mode").addEventListener("change", () => { $("ua-custom").disabled = $("ua-mode").value !== "custom"; });
$("user-agent-form").addEventListener("submit", event => {
  event.preventDefault(); act(() => {
    NullfoxUserAgent.apply($("ua-mode").value, $("ua-custom").value);
    refreshUserAgent(); feedback("User-Agentの設定を適用しました。");
  });
});
$("ua-reset").addEventListener("click", () => act(() => {
  NullfoxUserAgent.apply("default"); refreshUserAgent(); feedback("User-Agentを既定値に戻しました。");
}));
refreshUserAgent();
refresh(); showProfile($("profiles").value);
