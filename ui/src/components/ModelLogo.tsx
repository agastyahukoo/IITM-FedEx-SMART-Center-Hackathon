import claude from "@lobehub/icons-static-svg/icons/claude-color.svg?raw";
import claudecode from "@lobehub/icons-static-svg/icons/claudecode-color.svg?raw";
import codex from "@lobehub/icons-static-svg/icons/codex-color.svg?raw";
import deepseek from "@lobehub/icons-static-svg/icons/deepseek-color.svg?raw";
import google from "@lobehub/icons-static-svg/icons/google-color.svg?raw";
import huggingface from "@lobehub/icons-static-svg/icons/huggingface-color.svg?raw";
import ibm from "@lobehub/icons-static-svg/icons/ibm.svg?raw";
import kimi from "@lobehub/icons-static-svg/icons/kimi.svg?raw";
import lmstudio from "@lobehub/icons-static-svg/icons/lmstudio.svg?raw";
import meta from "@lobehub/icons-static-svg/icons/meta-color.svg?raw";
import microsoft from "@lobehub/icons-static-svg/icons/microsoft-color.svg?raw";
import minimax from "@lobehub/icons-static-svg/icons/minimax-color.svg?raw";
import mistral from "@lobehub/icons-static-svg/icons/mistral-color.svg?raw";
import nvidia from "@lobehub/icons-static-svg/icons/nvidia-color.svg?raw";
import ollama from "@lobehub/icons-static-svg/icons/ollama.svg?raw";
import openai from "@lobehub/icons-static-svg/icons/openai.svg?raw";
import qwen from "@lobehub/icons-static-svg/icons/qwen-color.svg?raw";
import vllm from "@lobehub/icons-static-svg/icons/vllm-color.svg?raw";
import zai from "@lobehub/icons-static-svg/icons/zai.svg?raw";
import { Cpu, Server } from "lucide-react";
import { useId } from "react";
import { Monogram } from "./Monogram";
import styles from "./ModelLogo.module.css";

const LOGOS: Record<string, { label: string; svg: string }> = {
  claude: { label: "Claude", svg: claude },
  claudecode: { label: "Claude Code", svg: claudecode },
  codex: { label: "Codex", svg: codex },
  deepseek: { label: "DeepSeek", svg: deepseek },
  google: { label: "Google", svg: google },
  huggingface: { label: "Hugging Face", svg: huggingface },
  ibm: { label: "IBM", svg: ibm },
  kimi: { label: "Kimi", svg: kimi },
  lmstudio: { label: "LM Studio", svg: lmstudio },
  meta: { label: "Meta", svg: meta },
  microsoft: { label: "Microsoft", svg: microsoft },
  minimax: { label: "MiniMax", svg: minimax },
  mistral: { label: "Mistral AI", svg: mistral },
  nvidia: { label: "NVIDIA", svg: nvidia },
  ollama: { label: "Ollama", svg: ollama },
  openai: { label: "OpenAI", svg: openai },
  qwen: { label: "Qwen", svg: qwen.replaceAll("#082dff", "#7a72f5") },
  vllm: { label: "vLLM", svg: vllm },
  zai: { label: "Z.ai", svg: zai },
};

const ALIASES: [RegExp, string][] = [
  [/^qwen|^qwq|^alibaba/, "qwen"],
  [/^deepseek/, "deepseek"],
  [/^llama-?cpp/, ""],
  [/^vllm/, "vllm"],
  [/^lmstudio/, "lmstudio"],
  [/^llama|^meta/, "meta"],
  [/^gemma|^gemini|^google/, "google"],
  [/^phi|^microsoft/, "microsoft"],
  [/^mistral|^ministral|^magistral|^devstral|^codestral|^mixtral/, "mistral"],
  [/^claudecode/, "claudecode"],
  [/^claude|^anthropic/, "claude"],
  [/codex/, "codex"],
  [/^gpt|^chatgpt|^openai|^o\d/, "openai"],
  [/^nemotron|^nvidia/, "nvidia"],
  [/^granite|^ibm/, "ibm"],
  [/^kimi|^moonshot/, "kimi"],
  [/^glm|^zai|^z\.ai/, "zai"],
  [/^minimax/, "minimax"],
  [/^hugging/, "huggingface"],
  [/^ollama/, "ollama"],
];

export function logoKey(...names: (string | null | undefined)[]): string | null {
  for (const name of names) {
    const key = (name ?? "").trim().toLowerCase();
    const hit = key && ALIASES.find(([pattern]) => pattern.test(key));
    if (hit) return hit[1];
  }
  return null;
}

function inline(svg: string, own: string): string {
  return svg
    .replace(/<title>.*?<\/title>/s, "")
    .replace(/ id="([^"]+)"/g, ` id="${own}$1"`)
    .replace(/url\(#([^)]+)\)/g, `url(#${own}$1)`)
    .replace(/xlink:href="#([^"]+)"/g, `xlink:href="#${own}$1"`)
    .replace("<svg ", '<svg aria-hidden="true" focusable="false" ');
}

export function ModelLogo({ family, vendor, size = 44 }: { family: string; vendor?: string | null; size?: number }) {
  const own = useId().replace(/\W/g, "");
  const key = logoKey(family, vendor);
  const logo = key ? LOGOS[key] : undefined;
  const Plain = family === "llamacpp" ? Cpu : family === "server" ? Server : null;
  if (Plain)
    return (
      <span className={size < 24 ? styles.plain : styles.tile} style={{ width: size, height: size }} aria-hidden="true">
        <Plain size={Math.round(size * 0.5)} strokeWidth={1.7} />
      </span>
    );
  if (!logo) return <Monogram family={family} size={size} label={`${family} model`} />;
  return (
    <span
      role="img"
      aria-label={`${logo.label} logo`}
      data-logo={key}
      className={size < 24 ? styles.plain : styles.tile}
      style={{ width: size, height: size, fontSize: Math.round(size * (size < 24 ? 0.9 : 0.58)) }}
      dangerouslySetInnerHTML={{ __html: inline(logo.svg, own) }}
    />
  );
}
