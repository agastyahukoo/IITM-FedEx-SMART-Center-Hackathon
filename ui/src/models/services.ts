interface Service {
  label: string;
  company: string;
  host: string;
  vendor: string;
}

export const SERVICES: Record<string, Service> = {
  anthropic: { label: "Claude", company: "Anthropic", host: "api.anthropic.com", vendor: "anthropic" },
  openai: { label: "OpenAI", company: "OpenAI", host: "api.openai.com", vendor: "openai" },
  ollama_cloud: { label: "Ollama Cloud", company: "Ollama", host: "ollama.com", vendor: "ollama" },
  claude_code: { label: "Claude Code", company: "Anthropic", host: "api.anthropic.com", vendor: "claudecode" },
  codex: { label: "Codex", company: "OpenAI", host: "chatgpt.com", vendor: "codex" },
};

/** One company, however it is reached. Most people have a plan already; a key is the other way in. */
export interface Provider {
  id: "claude" | "openai" | "ollama_cloud";
  label: string;
  vendor: string;
  note: string;
  /** The assistant on this computer that carries the person's own plan, and the name of that plan. */
  agent: string | null;
  plan: string;
  key: string;
}

export const PROVIDERS: readonly Provider[] = [
  { id: "claude", label: "Claude", vendor: "claude", note: "Models from Anthropic", agent: "claude_code", plan: "Claude plan", key: "anthropic" },
  { id: "openai", label: "OpenAI", vendor: "openai", note: "GPT and Codex models from OpenAI", agent: "codex", plan: "ChatGPT plan", key: "openai" },
  { id: "ollama_cloud", label: "Ollama Cloud", vendor: "ollama", note: "Large open models that Ollama hosts", agent: null, plan: "", key: "ollama_cloud" },
];

const SERVER_KINDS = {
  llamacpp: { label: "llama.cpp", vendor: "llamacpp" },
  vllm: { label: "vLLM", vendor: "vllm" },
  lmstudio: { label: "LM Studio", vendor: "lmstudio" },
  other: { label: "Model server", vendor: "server" },
};

const LM_STUDIO_PORT = ":1234";

/** The program behind an address. LM Studio does not name itself, so its usual port has to do. */
export const kindOf = (server: { kind: string | null; address: string }) =>
  SERVER_KINDS[server.kind === "llamacpp" || server.kind === "vllm" ? server.kind : server.address.endsWith(LM_STUDIO_PORT) ? "lmstudio" : "other"];

export const serviceOf = (provider: string | null | undefined) => (provider ? SERVICES[provider] : undefined);

export const isServer = (provider: string | null | undefined) => Boolean(provider?.startsWith("srv_"));

/** Where the questions of a model go, in the words the person sees. */
export function placeOf(provider: string | null | undefined): string {
  if (isServer(provider)) return "Model server";
  const from = PROVIDERS.find((p) => p.agent === provider || p.key === provider);
  if (!from) return "On this computer";
  return from.agent === provider ? `${from.label}, with your plan through ${serviceOf(provider)?.label}` : `${from.label}, with an API key`;
}
