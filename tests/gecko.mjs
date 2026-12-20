// SPDX-License-Identifier: MIT
import { readFile } from "node:fs/promises";
import vm from "node:vm";

export async function loadGecko(file, globals = {}, imports = {}) {
  const context = vm.createContext(globals);
  const code = await readFile(new URL(`../firefox/${file}`, import.meta.url), "utf8");
  const module = new vm.SourceTextModule(code, { context, identifier: file });
  await module.link(async specifier => {
    const values = imports[specifier];
    if (!values) throw new Error(`Unexpected Gecko import: ${specifier}`);
    return new vm.SyntheticModule(Object.keys(values), function () {
      for (const [key, value] of Object.entries(values)) this.setExport(key, value);
    }, { context });
  });
  await module.evaluate();
  return module.namespace;
}

export function preferences(initial = {}) {
  const values = new Map(Object.entries(initial));
  return {
    values,
    getBoolPref: (key, fallback) => values.has(key) ? values.get(key) : fallback,
    getIntPref: (key, fallback) => values.has(key) ? values.get(key) : fallback,
    getStringPref: (key, fallback) => values.has(key) ? values.get(key) : fallback,
    setBoolPref: (key, value) => values.set(key, value),
    setIntPref: (key, value) => values.set(key, value),
    setStringPref: (key, value) => values.set(key, value),
    clearUserPref: key => values.delete(key),
    prefHasUserValue: key => values.has(key),
    savePrefFile() {},
  };
}
