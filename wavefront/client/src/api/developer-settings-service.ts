import { IApiResponse } from '@app/lib/axios';
import {
  CreatedHmacKey,
  CreatedHmacKeyResponse,
  HmacKeyDeleteResponse,
  HmacKeyListData,
  HmacKeyListResponse,
  PayloadEncryptionSettings,
  PayloadEncryptionSettingsResponse,
} from '@app/types/payload-encryption';
import { AxiosInstance } from 'axios';

/** HMAC client keys and the payload-encryption rules that use them (admin only). */
export class DeveloperSettingsService {
  constructor(private http: AxiosInstance) {}

  async listHmacKeys(): Promise<HmacKeyListResponse> {
    const response: IApiResponse<HmacKeyListData> = await this.http.get(`/v1/:appId/floware/v1/developer/secrets`);
    return response;
  }

  async createHmacKey(): Promise<CreatedHmacKeyResponse> {
    const response: IApiResponse<CreatedHmacKey> = await this.http.post(`/v1/:appId/floware/v1/developer/secrets`);
    return response;
  }

  async deleteHmacKey(clientKey: string): Promise<HmacKeyDeleteResponse> {
    const response: IApiResponse<{ client_key: string }> = await this.http.delete(
      `/v1/:appId/floware/v1/developer/secrets/${encodeURIComponent(clientKey)}`
    );
    return response;
  }

  async getPayloadEncryption(): Promise<PayloadEncryptionSettingsResponse> {
    const response: IApiResponse<PayloadEncryptionSettings> = await this.http.get(
      `/v1/:appId/floware/v1/developer/payload-encryption`
    );
    return response;
  }

  /** Replaces every rule. */
  async updatePayloadEncryption(data: PayloadEncryptionSettings): Promise<PayloadEncryptionSettingsResponse> {
    const response: IApiResponse<PayloadEncryptionSettings> = await this.http.put(
      `/v1/:appId/floware/v1/developer/payload-encryption`,
      data
    );
    return response;
  }
}
