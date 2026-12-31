import { IApiResponse } from '@app/lib/axios';

export type InferenceEngineType =
  | 'gemini'
  | 'openai'
  | 'ollama'
  | 'vllm'
  | 'anthropic'
  | 'azure_openai'
  | 'groq'
  | 'bedrock';

export interface LLMInferenceConfig {
  id: string;
  namespace?: string;
  llm_model: string;
  display_name: string;
  type: InferenceEngineType;
  model_type?: string;
  base_url?: string;
  parameters?: Record<string, unknown> | null;
  /** Whether a key is stored. The key itself is never returned. */
  has_api_key: boolean;
  is_deleted: boolean;
  created_at: string;
  updated_at: string;
}

export interface CreateLLMConfigRequest {
  llm_model: string;
  display_name: string;
  api_key?: string;
  type: InferenceEngineType;
  model_type?: string;
  base_url?: string;
  parameters?: Record<string, unknown> | null;
}

export interface UpdateLLMConfigRequest {
  llm_model?: string;
  display_name?: string;
  api_key?: string | null;
  type?: InferenceEngineType;
  model_type?: string;
  base_url?: string | null;
  parameters?: Record<string, unknown> | null;
}

export interface LLMConfigListData {
  configs: LLMInferenceConfig[];
}

export type LLMConfigResponse = IApiResponse<LLMInferenceConfig>;
export type LLMConfigListResponse = IApiResponse<LLMConfigListData>;
