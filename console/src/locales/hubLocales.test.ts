import { describe, expect, it } from "vitest";

import i18n, { i18nReady, localeLoaders } from "../i18n";
import en from "./en.json";
import zh from "./zh.json";

const fullHubLocales = { en, zh };
const supportedLanguages = Object.keys(localeLoaders);

function leafPaths(value: unknown, prefix = ""): string[] {
  if (typeof value === "string") {
    return [prefix];
  }
  if (typeof value !== "object" || value === null) {
    return [];
  }
  return Object.entries(value).flatMap(([key, child]) =>
    leafPaths(child, prefix ? `${prefix}.${key}` : key),
  );
}

function getTranslation(value: unknown, path: string): unknown {
  return path.split(".").reduce<unknown>((current, key) => {
    if (typeof current !== "object" || current === null) {
      return undefined;
    }
    return (current as Record<string, unknown>)[key];
  }, value);
}

function interpolationKeys(value: string): string[] {
  return Array.from(value.matchAll(/{{(\w+)}}/g), (match) => match[1]).sort();
}

describe("Hub locale coverage", () => {
  const requiredPaths = leafPaths(en.hub).sort();

  it.each(Object.entries(fullHubLocales))(
    "%s includes every Hub translation",
    (_localeName, locale) => {
      expect(leafPaths(locale.hub).sort()).toEqual(requiredPaths);
    },
  );

  it.each(supportedLanguages)(
    "%s resolves every Hub message through the console locale configuration",
    async (language) => {
      await i18nReady;
      await i18n.loadLanguages(language);
      const translate = i18n.getFixedT(language);
      for (const path of requiredPaths) {
        const key = `hub.${path}`;
        const translation = translate(key);
        expect(translation, key).not.toBe(key);
        expect(translation, key).not.toBe("");
      }
    },
  );

  it.each(supportedLanguages)(
    "%s preserves Hub interpolation variables after language fallback",
    async (language) => {
      await i18nReady;
      await i18n.loadLanguages(language);
      const translate = i18n.getFixedT(language);
      for (const path of requiredPaths) {
        const source = String(getTranslation(en.hub, path));
        const translation = translate(`hub.${path}`, {
          skipInterpolation: true,
        });

        expect(interpolationKeys(translation), path).toEqual(
          interpolationKeys(source),
        );
      }
    },
  );
});
