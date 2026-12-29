export const SERVICES: Record<string, { label: string; company: string; host: string; vendor: string }> = {
  anthropic: { label: "Claude", company: "Anthropic", host: "api.anthropic.com", vendor: "anthropic" },
  openai: { label: "OpenAI", company: "OpenAI", host: "api.openai.com", vendor: "openai" },
  ollama_cloud: { label: "Ollama Cloud", company: "Ollama", host: "ollama.com", vendor: "ollama" },
};

export const serviceOf = (provider: string | null | undefined) => (provider ? SERVICES[provider] : undefined);
