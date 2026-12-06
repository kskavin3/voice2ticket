// A spoken choice applies to this visit. New visits start in a preferred browser
// language, or in the supported language specified in a shared preview URL.
function chooseLanguage(preferences) {
  for (const value of preferences) {
    const code = String(value || "").toLowerCase().split("-")[0];
    if (Object.hasOwn(visitMessages, code)) return code;
  }
  return "en";
}

let language = chooseLanguage([
  new URLSearchParams(location.search).get("lang"),
  ...(navigator.languages || [navigator.language]),
]);

function translate(key, values = {}) {
  const template = visitMessages[language][key];
  return template.replace(/\{(\w+)\}/g, (_, field) => values[field] ?? "");
}

function label(element, key) {
  element.dataset.i18n = key;
  const text = translate(key, { provider: element.dataset.provider || "Jira" });
  if (element.textContent !== text) element.textContent = text;
}

function localizeScreen() {
  document.documentElement.lang = language;
  document.querySelectorAll(".lang [lang]").forEach(name => {
    name.setAttribute("aria-current", String(name.lang === language));
  });
  document.querySelectorAll("[data-i18n]").forEach(element => label(element, element.dataset.i18n));
}

function quantity(value, unit) {
  const options = unit ? { style: "unit", unit, unitDisplay: "long" } : {};
  return new Intl.NumberFormat(language, options).format(value);
}
