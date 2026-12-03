import type { RelayDO } from "./relay";

export interface Env {
  RELAY: DurableObjectNamespace<RelayDO>;
  RELAY_TOKEN: string;
  MCP_API_KEY: string;
}