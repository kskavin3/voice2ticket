const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const test = require("node:test");

const web = path.join(__dirname, "../web");
const read = name => fs.readFileSync(path.join(web, name), "utf8");
const context = vm.createContext({
  Intl, URLSearchParams, location: { search: "" }, navigator: { languages: ["ml-IN"] },
});
vm.runInContext(read("messages.js") + read("i18n.js"), context);
const messages = vm.runInContext("visitMessages", context);
const placeholders = text => (text.match(/\{\w+\}/g) || []).sort();

test("every language covers the full interface and its substitution values", () => {
  assert.deepEqual(Object.keys(messages).sort(), ["en", "hi", "kn", "ml", "ta", "te"]);
  const keys = Object.keys(messages.en).sort();
  for (const [locale, pack] of Object.entries(messages)) {
    assert.deepEqual(Object.keys(pack).sort(), keys, locale);
    for (const key of keys) {
      assert.ok(pack[key].trim(), locale + "." + key);
      assert.deepEqual(placeholders(pack[key]), placeholders(messages.en[key]));
    }
    for (const [, key] of read("index.html").matchAll(/data-i18n="([^"]+)"/g)) {
      assert.ok(pack[key], locale + "." + key);
    }
  }
});

test("region variants, preference order, fallback and interpolation", () => {
  assert.equal(vm.runInContext("language", context), "ml");
  assert.equal(vm.runInContext('chooseLanguage(["de", "te-IN", "hi"])', context), "te");
  assert.equal(vm.runInContext('chooseLanguage(["unsupported"])', context), "en");
  const saved = vm.runInContext('translate("saved", { ticket: "FIELD-17" })', context);
  assert.ok(saved.includes("FIELD-17"));
  assert.match(saved, /\p{Script=Malayalam}/u);
});

test("the localized connection badge names the configured ticket system", () => {
  const element = { dataset: { provider: "Simpro" } };
  context.label(element, "liveSession");
  assert.ok(element.textContent.includes("Simpro"));
  assert.match(element.textContent, /\p{Script=Malayalam}/u);
  delete element.dataset.provider;
  context.label(element, "liveSession");
  assert.ok(element.textContent.includes("Jira"));
});
