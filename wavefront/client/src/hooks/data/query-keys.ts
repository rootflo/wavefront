/**
 * The key of one item, or of something below it. Two namespaces can have copies of it, with the same id. The
 * namespace goes last, so that the key without one is a prefix of every copy's.
 */
const itemKey = (key: (string | number)[], namespace?: string) => (namespace ? [...key, namespace] : key);

const getAgentsKey = (appId: string, namespace?: string) => {
  if (namespace) {
    return ['agents', appId, namespace];
  }
  return ['agents', appId];
};
const getChatbotsKey = (appId: string, namespace?: string) => {
  if (namespace) {
    return ['chatbots', appId, namespace];
  }
  return ['chatbots', appId];
};
/** Also the prefix of everything about single namespaces. */
const getNamespacesKey = (appId: string) => ['namespaces', appId];
const getNamespaceResourcesKey = (appId: string, name: string) => ['namespaces', appId, 'resources', name];
const getAllAppsKey = () => ['apps'];
const getAllDatasourcesKey = (appId: string) => ['datasources', appId];
const getDatasourceKey = (appId: string, datasourceId: string, namespace?: string) =>
  itemKey(['datasource', appId, datasourceId], namespace);
const getAllDynamicQueriesKey = (appId: string, datasourceId: string, namespace?: string) =>
  itemKey(['dynamic-queries', appId, datasourceId], namespace);
const readDynamicQueryKey = (appId: string, datasourceId: string, queryId: string, namespace?: string) =>
  itemKey(['dynamic-query', appId, datasourceId, queryId], namespace);
const getDatasourceResourcesKey = (appId: string, datasourceId: string, namespace?: string) =>
  itemKey(['datasource-resources', appId, datasourceId], namespace);
const getCurrentUserKey = () => ['whoami'];
const getApiServicesKey = (appId: string) => ['api-services', appId];
const getAuthenticatorsKey = (appId: string) => ['authenticators', appId];
const getAuthenticatorKey = (appId: string, authId: string) => ['authenticator', appId, authId];
const getOAuthAppsKey = (appId: string) => ['oauth-apps', appId];
const getOAuthAppKey = (appId: string, oauthAppId: string, namespace?: string) =>
  itemKey(['oauth-app', appId, oauthAppId], namespace);
const getSecretsKey = (appId: string) => ['secrets', appId];
const getHmacKeysKey = (appId: string) => ['hmac-keys', appId];
const getPayloadEncryptionRulesKey = (appId: string) => ['payload-encryption-rules', appId];
const getEmailConnectionsKey = (appId: string) => ['email-connections', appId];
const getEmailConnectionKey = (appId: string, connectionId: string) => ['email-connection', appId, connectionId];
const getLLMConfigsKey = (appId: string) => ['llm-configs', appId];
const getGuardrailPoliciesKey = (appId: string) => ['guardrail-policies', appId];
const getGuardrailPolicyKey = (appId: string, namespace: string) => ['guardrail-policy', appId, namespace];
const getGuardrailAdaptersKey = (appId: string) => ['guardrail-adapters', appId];
const getGuardrailPiiEntitiesKey = (appId: string) => ['guardrail-pii-entities', appId];
const getLLMConfigKey = (appId: string, configId: string, namespace?: string) =>
  itemKey(['llm-config', appId, configId], namespace);
const getKnowledgeBasesKey = (appId: string) => ['knowledge-bases', appId];
const getKnowledgeBaseKey = (appId: string, kbId: string, namespace?: string) =>
  itemKey(['knowledge-base', appId, kbId], namespace);
const getKnowledgeBaseDocumentsKey = (appId: string, kbId: string, namespace?: string) =>
  itemKey(['knowledge-base-documents', appId, kbId], namespace);
const getKnowledgeBaseIndexStatusKey = (appId: string, kbId: string, namespace?: string) =>
  itemKey(['knowledge-base-index-status', appId, kbId], namespace);
const getWorkflowsKey = (appId: string, namespace?: string) => {
  if (namespace) {
    return ['workflows', appId, namespace];
  }
  return ['workflows', appId];
};
const getVoiceAgentsKey = (appId: string) => ['voice-agents', appId];
const getTtsConfigsKey = (appId: string) => ['tts-configs', appId];
const getSttConfigsKey = (appId: string) => ['stt-configs', appId];
const getTelephonyConfigsKey = (appId: string) => ['telephony-configs', appId];
const getVoiceAgentKey = (appId: string, agentId: string, namespace?: string) =>
  itemKey(['voice-agent', appId, agentId], namespace);
const getTtsConfigKey = (appId: string, configId: string, namespace?: string) =>
  itemKey(['tts-config', appId, configId], namespace);
const getSttConfigKey = (appId: string, configId: string, namespace?: string) =>
  itemKey(['stt-config', appId, configId], namespace);
const getTelephonyConfigKey = (appId: string, configId: string, namespace?: string) =>
  itemKey(['telephony-config', appId, configId], namespace);
/** Without a version this is the prefix of every version's key, so it refreshes them all. */
const getWorkflowKey = (appId: string, workflowId: string, version?: number, namespace?: string) =>
  itemKey(
    version !== undefined ? ['workflow', appId, workflowId, version] : ['workflow', appId, workflowId],
    namespace
  );
const getAgentKey = (appId: string, agentId: string, version?: number, namespace?: string) =>
  itemKey(version !== undefined ? ['agent', appId, agentId, version] : ['agent', appId, agentId], namespace);
const getAgentVersionsKey = (appId: string, agentId: string, namespace?: string) =>
  itemKey(['agent-versions', appId, agentId], namespace);
const getWorkflowVersionsKey = (appId: string, workflowId: string, namespace?: string) =>
  itemKey(['workflow-versions', appId, workflowId], namespace);
const getToolsKey = (appId: string) => ['tools', appId];
const getApiServiceKey = (appId: string, serviceId: string, namespace?: string) =>
  itemKey(['api-service', appId, serviceId], namespace);
const getConfigurationsKey = (appId: string, namespace?: string) =>
  namespace ? ['configurations', appId, namespace] : ['configurations', appId];
const getConfigurationKey = (appId: string, namespace: string, key: string) => ['configuration', appId, namespace, key];
const getMessageProcessorsKey = (appId: string) => ['message-processors', appId];
const getMessageProcessorKey = (appId: string, processorId: string, namespace?: string) =>
  itemKey(['message-processor', appId, processorId], namespace);
const getAppByIdKey = (appId: string) => ['app-by-id', appId];
const getAppUsersKey = (appId: string) => ['app-users', appId];
const getConsoleUsersKey = () => ['console-users'];
const getUserKey = (userId: string) => ['user', userId];
const getUserAppsKey = (userId: string) => ['user-apps', userId];
const getVoiceAgentToolsKey = (appId: string) => ['voice-agent-tools', appId];
const getVoiceAgentToolKey = (appId: string, toolId: string, namespace?: string) =>
  itemKey(['voice-agent-tool', appId, toolId], namespace);
const getAgentToolsKey = (appId: string, agentId: string, namespace?: string) =>
  itemKey(['agent-tools', appId, agentId], namespace);
const getScheduledJobsKey = (appId: string) => ['scheduled-jobs', appId];
const getTriggersKey = (appId: string) => ['triggers', appId];

export {
  getAgentKey,
  getAgentVersionsKey,
  getWorkflowVersionsKey,
  getAgentsKey,
  getAgentToolsKey,
  getAllAppsKey,
  getAllDatasourcesKey,
  getApiServiceKey,
  getApiServicesKey,
  getAuthenticatorKey,
  getAuthenticatorsKey,
  getChatbotsKey,
  getCurrentUserKey,
  getDatasourceKey,
  getDatasourceResourcesKey,
  getAllDynamicQueriesKey,
  getEmailConnectionKey,
  getEmailConnectionsKey,
  getOAuthAppKey,
  getOAuthAppsKey,
  getSecretsKey,
  getHmacKeysKey,
  getPayloadEncryptionRulesKey,
  readDynamicQueryKey,
  getKnowledgeBaseDocumentsKey,
  getKnowledgeBaseIndexStatusKey,
  getKnowledgeBaseKey,
  getKnowledgeBasesKey,
  getGuardrailAdaptersKey,
  getGuardrailPiiEntitiesKey,
  getGuardrailPoliciesKey,
  getGuardrailPolicyKey,
  getLLMConfigKey,
  getLLMConfigsKey,
  getConfigurationKey,
  getConfigurationsKey,
  getMessageProcessorKey,
  getMessageProcessorsKey,
  getNamespacesKey,
  getNamespaceResourcesKey,
  getSttConfigKey,
  getSttConfigsKey,
  getTelephonyConfigKey,
  getTelephonyConfigsKey,
  getToolsKey,
  getTtsConfigKey,
  getTtsConfigsKey,
  getUserKey,
  getUserAppsKey,
  getConsoleUsersKey,
  getVoiceAgentKey,
  getVoiceAgentToolKey,
  getVoiceAgentToolsKey,
  getVoiceAgentsKey,
  getWorkflowKey,
  getWorkflowsKey,
  getAppByIdKey,
  getAppUsersKey,
  getScheduledJobsKey,
  getTriggersKey,
};
