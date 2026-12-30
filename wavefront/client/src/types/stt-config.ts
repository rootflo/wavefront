import { IApiResponse } from '@app/lib/axios';

export type SttProvider = 'deepgram' | 'sarvam' | 'elevenlabs' | 'azure';

export interface SttConfig {
  id: string;
  namespace?: string;
  display_name: string;
  description: string | null;
  provider: SttProvider;
  region: string | null;
  /** The api_key itself is never returned. */
  has_api_key: boolean;
  is_deleted: boolean;
  created_at: string;
  updated_at: string;
}

export interface CreateSttConfigRequest {
  display_name: string;
  description?: string | null;
  provider: SttProvider;
  api_key: string;
  region?: string | null;
}

export interface UpdateSttConfigRequest {
  display_name?: string;
  description?: string | null;
  api_key?: string;
  region?: string | null;
}

export interface SttConfigData {
  message: string;
  stt_config_id: string;
}

export interface SttConfigListData {
  stt_configs: SttConfig[];
}

export type SttConfigResponse = IApiResponse<SttConfigData>;
export type SttConfigDetailResponse = IApiResponse<SttConfig>;
export type SttConfigListResponse = IApiResponse<SttConfigListData>;

// Deepgram STT specific parameters
export interface DeepgramSttParameters {
  model?: string; // default: 'nova-3-general'
  language?: string;
  interim_results?: boolean; // default: true
  encoding?: string; // default: 'linear16'
  sample_rate?: number; // default: 8000
  endpointing?: number; // milliseconds, default: 300
  channels?: number;
  smart_format?: boolean;
  punctuate?: boolean;
  profanity_filter?: boolean;
  vad_events?: boolean;
}

// Sarvam STT specific parameters
export interface SarvamSttParameters {
  model?: string; // default: 'saaras:v4'
  language?: string;
  vad_signals?: boolean;
  high_vad_sensitivity?: boolean;
}

// ElevenLabs STT specific parameters
export interface ElevenLabsSttParameters {
  model?: string; // default: 'scribe_v2_realtime'
  language?: string; // ISO-639-1 code e.g. 'en', 'hi'
  sample_rate?: number; // default: 8000
}

// Azure STT specific parameters
export interface AzureSttParameters {
  endpoint_id?: string; // custom model endpoint ID
  sample_rate?: number;
}
