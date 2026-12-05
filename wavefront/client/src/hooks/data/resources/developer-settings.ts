import floConsoleService from '@app/api';
import { HmacKey, PayloadEncryptionRule, PayloadEncryptionSettings } from '@app/types/payload-encryption';
import { useQueryInit } from '@app/lib/react-query';
import { UseQueryResult } from '@tanstack/react-query';
import { useResourceMutation } from './use-resource-mutation';
import { getHmacKeysKey, getPayloadEncryptionRulesKey } from '../query-keys';

// Reads

const getHmacKeysQueryFn = async (): Promise<HmacKey[]> => {
  const response = await floConsoleService.developerSettingsService.listHmacKeys();
  if (response.data?.meta?.status === 'success' && response.data.data?.secrets) {
    return response.data.data.secrets;
  }
  return [];
};

/** HMAC client keys, oldest first; their secrets are never returned. */
export const useGetHmacKeys = (appId: string | undefined, enabled = true): UseQueryResult<HmacKey[], Error> => {
  return useQueryInit(getHmacKeysKey(appId || ''), getHmacKeysQueryFn, !!appId && enabled);
};

const getPayloadEncryptionRulesQueryFn = async (): Promise<PayloadEncryptionRule[]> => {
  const response = await floConsoleService.developerSettingsService.getPayloadEncryption();
  if (response.data?.meta?.status === 'success' && response.data.data?.rules) {
    return response.data.data.rules;
  }
  return [];
};

/** The routes that take an encrypted body, and the keys allowed on each. */
export const useGetPayloadEncryptionRules = (
  appId: string | undefined,
  enabled = true
): UseQueryResult<PayloadEncryptionRule[], Error> => {
  return useQueryInit(getPayloadEncryptionRulesKey(appId || ''), getPayloadEncryptionRulesQueryFn, !!appId && enabled);
};

// Writes

/** Resolves to the new key with its secret, which the API returns only this once. */
export const useCreateHmacKey = (appId: string | undefined) =>
  useResourceMutation({
    mutationFn: async () => {
      const response = await floConsoleService.developerSettingsService.createHmacKey();
      const created = response.data?.data;
      if (!created) throw new Error('The server did not return the new key');
      return created;
    },
    // The dialog showing the secret is the confirmation.
    errorMessage: 'Failed to create key',
    invalidate: () => [appId && getHmacKeysKey(appId)],
  });

export const useDeleteHmacKey = (appId: string | undefined) =>
  useResourceMutation({
    mutationFn: (clientKey: string) => floConsoleService.developerSettingsService.deleteHmacKey(clientKey),
    successMessage: 'Key deleted',
    // A 409 (still named by an encryption rule) is shown by the page with the rule paths.
    errorMessage: false,
    invalidate: () => (appId ? [getHmacKeysKey(appId), getPayloadEncryptionRulesKey(appId)] : []),
  });

export const useUpdatePayloadEncryptionRules = (appId: string | undefined) =>
  useResourceMutation({
    mutationFn: (data: PayloadEncryptionSettings) =>
      floConsoleService.developerSettingsService.updatePayloadEncryption(data),
    successMessage: 'Encryption rules saved',
    errorMessage: 'Failed to save encryption rules',
    invalidate: () => [appId && getPayloadEncryptionRulesKey(appId)],
  });
