import { useCallback, useEffect, useState } from "react";
import { modelsApi } from "./api";
import type { Agent, Connection, ModelServers } from "./types";

const LOOK_AGAIN_MS = 15000;

export interface SourceData {
  agents: Agent[];
  connections: Connection[];
  servers: ModelServers | null;
}

/** Assistants, paid services and model servers, looked at again while the page is open. */
export function useSources(enabled: boolean): { data: SourceData; loaded: boolean; reload: () => Promise<void> } {
  const [data, setData] = useState<SourceData>({ agents: [], connections: [], servers: null });
  const [loaded, setLoaded] = useState(false);
  const reload = useCallback(async () => {
    const [agents, connections, servers] = await Promise.allSettled([modelsApi.agents(), modelsApi.connections(), modelsApi.servers()]);
    setData((old) => ({
      agents: agents.status === "fulfilled" ? agents.value : old.agents,
      connections: connections.status === "fulfilled" ? connections.value.connections : old.connections,
      servers: servers.status === "fulfilled" ? servers.value : old.servers,
    }));
    setLoaded(true);
  }, []);
  useEffect(() => {
    if (!enabled) return;
    void reload();
    const timer = window.setInterval(() => document.visibilityState === "visible" && void reload(), LOOK_AGAIN_MS);
    return () => window.clearInterval(timer);
  }, [enabled, reload]);
  return { data, loaded, reload };
}
