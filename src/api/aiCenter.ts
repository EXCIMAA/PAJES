import { api } from "../lib/api";

export interface AICenterDashboard {
  providers: { total: number; active: number };
  models: { total: number };
  agents: { total: number };
  default_provider: { id: string; name: string } | null;
}

export interface AIProvider {
  id: string;
  name: string;
  display_name: string;
  provider_type: string;
  base_url: string | null;
  is_active: boolean;
  is_default: boolean;
  health_status: string;
}

export interface AIModel {
  id: string;
  provider_id: string;
  model_key: string;
  display_name: string;
  supports_vision: boolean;
  supports_tools: boolean;
  is_active: boolean;
}

export interface AIAgent {
  id: string;
  code: string;
  name: string;
  description: string | null;
  is_active: boolean;
}

export interface AIChatTurn {
  role: "user" | "assistant";
  content: string;
}

export interface AIChatResponse {
  text: string;
  provider: string;
  model_key: string;
  prompt_tokens: number | null;
  completion_tokens: number | null;
}

export interface AIConnectivity {
  ok: boolean;
  detail: string;
  models: string[];
}

export const aiCenterApi = {
  bootstrap: () =>
    api.post<{ providers_created: string[] }>("/ai/bootstrap", {}),
  getDashboard: () => api.get<AICenterDashboard>("/ai/dashboard"),
  getProviders: () => api.get<AIProvider[]>("/ai/providers"),
  getModels: () => api.get<AIModel[]>("/ai/models"),
  getAgents: () => api.get<AIAgent[]>("/ai/agents"),
  testProvider: (providerId: string) =>
    api.post<AIConnectivity>(
      `/ai/providers/${encodeURIComponent(providerId)}/test`,
    ),
  chat: (
    agent_code: string,
    prompt: string,
    provider_id: string,
    model_key: string,
    history: AIChatTurn[] = [],
  ) =>
    api.post<AIChatResponse>(
      "/ai/chat",
      {
        agent_code,
        prompt,
        provider_id,
        model_key,
        history,
      },
      { timeoutMs: 130_000 },
    ),
};
