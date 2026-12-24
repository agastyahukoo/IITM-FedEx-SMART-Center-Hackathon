import { readFileSync } from "node:fs";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { ModelLogo, logoKey } from "./ModelLogo";

describe("ModelLogo", () => {
  it("maps families and vendors to bundled logos", () => {
    expect(logoKey("Qwen")).toBe("qwen");
    expect(logoKey("DeepSeek")).toBe("deepseek");
    expect(logoKey("Llama")).toBe("meta");
    expect(logoKey("Gemma")).toBe("gemma");
    expect(logoKey("Phi")).toBe("microsoft");
    expect(logoKey("Mistral")).toBe("mistral");
    expect(logoKey("granite", "IBM")).toBeNull();
    expect(logoKey("unknown", "Alibaba Cloud")).toBe("qwen");
  });

  it("has a logo for every family in the model catalogue", () => {
    const catalogue = readFileSync(new URL("../../../config/model_catalog.toml", import.meta.url), "utf8");
    const families = [...catalogue.matchAll(/^family = "(.+)"$/gm)].map((match) => match[1]);
    expect(families.length).toBeGreaterThan(0);
    expect(families.filter((family) => logoKey(family) === null)).toEqual([]);
  });

  it("labels the logo and uses the monochrome variant on dark surfaces", () => {
    const dark = renderToStaticMarkup(<ModelLogo family="Qwen" size={20} />);
    expect(dark).toContain('role="img"');
    expect(dark).toContain('aria-label="Qwen logo"');
    expect(dark).toContain('data-variant="mono"');
    expect(dark).toContain('fill="currentColor"');
    expect(dark).toContain('aria-hidden="true"');
    expect(dark).not.toContain("<title>");
    const light = renderToStaticMarkup(<ModelLogo family="Qwen" size={20} surface="light" />);
    expect(light).toContain('data-variant="color"');
  });

  it("falls back to a labelled monogram for families without a logo", () => {
    const html = renderToStaticMarkup(<ModelLogo family="Granite" />);
    expect(html).toContain('aria-label="Granite model"');
    expect(html).toContain(">G<");
  });

  it("never loads a logo from the network", () => {
    const html = renderToStaticMarkup(<ModelLogo family="Mistral" />);
    expect(html).not.toMatch(/https?:\/\/(?!www\.w3\.org)/);
  });
});
