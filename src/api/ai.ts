import { api } from "../lib/api";

export interface AiProviderStatus {
  id: string;
  available: boolean;
  default_model: string;
  reason?: string | null;
}

export interface AiProviderListResponse {
  enabled: boolean;
  default_provider: string;
  providers: AiProviderStatus[];
}

export interface AiGenerateRequest {
  prompt: string;
  provider?: string;
  model?: string;
  temperature?: number;
  max_output_tokens?: number;
  system_prompt?: string;
}

export interface AiGenerateResponse {
  provider: string;
  model: string;
  content: string;
  usage: Record<string, number>;
}

export const aiApi = {
  providers() {
    return api.get<AiProviderListResponse>("/ai/providers");
  },
  generate(body: AiGenerateRequest) {
    return api.post<AiGenerateResponse>("/ai/generate", body, {
      timeoutMs: 180_000,
    });
  },
  stream(body: AiGenerateRequest, signal: AbortSignal) {
    return api.postStream("/ai/generate/stream", body, signal);
  },
};
