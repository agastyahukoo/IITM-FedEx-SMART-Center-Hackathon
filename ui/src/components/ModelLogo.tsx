import deepseekColor from "@lobehub/icons-static-svg/icons/deepseek-color.svg?raw";
import deepseekMono from "@lobehub/icons-static-svg/icons/deepseek.svg?raw";
import gemmaColor from "@lobehub/icons-static-svg/icons/gemma-color.svg?raw";
import gemmaMono from "@lobehub/icons-static-svg/icons/gemma.svg?raw";
import metaColor from "@lobehub/icons-static-svg/icons/meta-color.svg?raw";
import metaMono from "@lobehub/icons-static-svg/icons/meta.svg?raw";
import microsoftColor from "@lobehub/icons-static-svg/icons/microsoft-color.svg?raw";
import microsoftMono from "@lobehub/icons-static-svg/icons/microsoft.svg?raw";
import mistralColor from "@lobehub/icons-static-svg/icons/mistral-color.svg?raw";
import mistralMono from "@lobehub/icons-static-svg/icons/mistral.svg?raw";
import qwenColor from "@lobehub/icons-static-svg/icons/qwen-color.svg?raw";
import qwenMono from "@lobehub/icons-static-svg/icons/qwen.svg?raw";
import { Monogram } from "./Monogram";
import styles from "./ModelLogo.module.css";

interface Logo {
  label: string;
  color: string;
  mono: string;
}

const LOGOS: Record<string, Logo> = {
  qwen: { label: "Qwen", color: qwenColor, mono: qwenMono },
  deepseek: { label: "DeepSeek", color: deepseekColor, mono: deepseekMono },
  meta: { label: "Meta", color: metaColor, mono: metaMono },
  gemma: { label: "Google Gemma", color: gemmaColor, mono: gemmaMono },
  microsoft: { label: "Microsoft", color: microsoftColor, mono: microsoftMono },
  mistral: { label: "Mistral AI", color: mistralColor, mono: mistralMono },
};

const ALIASES: [RegExp, string][] = [
  [/^qwen|^alibaba/, "qwen"],
  [/^deepseek/, "deepseek"],
  [/^llama|^meta/, "meta"],
  [/^gemma|^google/, "gemma"],
  [/^phi|^microsoft/, "microsoft"],
  [/^mistral/, "mistral"],
];

export function logoKey(...names: (string | null | undefined)[]): string | null {
  for (const name of names) {
    const key = (name ?? "").trim().toLowerCase();
    const hit = key && ALIASES.find(([pattern]) => pattern.test(key));
    if (hit) return hit[1];
  }
  return null;
}

function inline(svg: string): string {
  return svg.replace(/<title>.*?<\/title>/s, "").replace("<svg ", '<svg aria-hidden="true" focusable="false" ');
}

export function ModelLogo({
  family,
  vendor,
  size = 44,
  surface = "dark",
}: {
  family: string;
  vendor?: string | null;
  size?: number;
  surface?: "dark" | "light";
}) {
  const key = logoKey(family, vendor);
  const logo = key ? LOGOS[key] : undefined;
  if (!logo) return <Monogram family={family} size={size} label={`${family} model`} />;
  return (
    <span
      role="img"
      aria-label={`${logo.label} logo`}
      data-logo={key}
      data-variant={surface === "dark" ? "mono" : "color"}
      className={`${styles.tile} ${surface === "dark" ? styles.dark : styles.light}`}
      style={{ width: size, height: size, fontSize: Math.round(size * 0.6) }}
      dangerouslySetInnerHTML={{ __html: inline(surface === "dark" ? logo.mono : logo.color) }}
    />
  );
}
