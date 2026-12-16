import { IApiResponse } from '@app/lib/axios';

/** An HMAC client key. Its secret is returned once, on creation, and never again. */
export interface HmacKey {
  id: string;
  client_key: string;
  created_at: string;
}

/** The response to creating a key: the only time `client_secret` is readable. */
export interface CreatedHmacKey {
  client_key: string;
  client_secret: string;
  created_at: string;
}

export interface HmacKeyListData {
  secrets: HmacKey[];
}

/** The `data` of a 409 from delete: the paths of the encryption rules still naming the key. */
export interface HmacKeyInUseData {
  paths: string[];
}

/** allow: the path takes only an encrypted body, sealed with one of `client_keys`. deny: never encrypted. */
export type PayloadEncryptionAction = 'allow' | 'deny';

export interface PayloadEncryptionRule {
  path: string;
  action: PayloadEncryptionAction;
  client_keys: string[];
}

export interface PayloadEncryptionSettings {
  rules: PayloadEncryptionRule[];
}

export type CreatedHmacKeyResponse = IApiResponse<CreatedHmacKey>;
export type HmacKeyListResponse = IApiResponse<HmacKeyListData>;
export type HmacKeyDeleteResponse = IApiResponse<{ client_key: string }>;
export type PayloadEncryptionSettingsResponse = IApiResponse<PayloadEncryptionSettings>;
