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
  const service = serviceOf(provider);
  return service ? service.label : isServer(provider) ? "Model server" : "On this computer";
}
