import { readFileSync } from "node:fs";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { ModelLogo, logoKey } from "./ModelLogo";

describe("ModelLogo", () => {
  it("maps families and vendors to bundled logos", () => {
    expect(logoKey("Qwen")).toBe("qwen");
    expect(logoKey("DeepSeek")).toBe("deepseek");
    expect(logoKey("Llama")).toBe("meta");
    expect(logoKey("Gemma")).toBe("google");
    expect(logoKey("Phi")).toBe("microsoft");
    expect(logoKey("Mistral")).toBe("mistral");
    expect(logoKey("unknown", "somebody")).toBeNull();
    expect(logoKey("claude-opus-5-6")).toBe("claude");
    expect(logoKey("gpt-5", "openai")).toBe("openai");
    expect(logoKey("something", "ollama_cloud")).toBe("ollama");
    expect(logoKey("unknown", "Alibaba Cloud")).toBe("qwen");
  });

  it("has a logo for every family in the model catalogue", () => {
    const catalogue = readFileSync(new URL("../../../config/model_catalog.toml", import.meta.url), "utf8");
    const families = [...catalogue.matchAll(/^family = "(.+)"$/gm)].map((match) => match[1]);
    expect(families.length).toBeGreaterThan(0);
    expect(families.filter((family) => logoKey(family) === null)).toEqual([]);
  });

  it("labels the logo and keeps the ids of two copies apart", () => {
    const html = renderToStaticMarkup(
      <>
        <ModelLogo family="Llama" size={20} />
        <ModelLogo family="Llama" size={20} />
      </>,
    );
    expect(html).toContain('role="img"');
    expect(html).toContain('aria-label="Meta logo"');
    expect(html).toContain('aria-hidden="true"');
    expect(html).not.toContain("<title>");
    const ids = [...html.matchAll(/ id="([^"]+)"/g)].map((match) => match[1]);
    expect(ids.length).toBeGreaterThan(0);
    expect(new Set(ids).size).toBe(ids.length);
    for (const [, used] of html.matchAll(/url\(#([^)]+)\)/g)) expect(ids).toContain(used);
  });

  it("falls back to a labelled monogram for families without a logo", () => {
    const html = renderToStaticMarkup(<ModelLogo family="Zebra" />);
    expect(html).toContain('aria-label="Zebra model"');
    expect(html).toContain(">Z<");
  });

  it("never loads a logo from the network", () => {
    const html = renderToStaticMarkup(<ModelLogo family="Mistral" />);
    expect(html).not.toMatch(/https?:\/\/(?!www\.w3\.org)/);
  });
});
