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
const getNamespacesKey = (appId: string) => ['namespaces', appId];
const getAllAppsKey = () => ['apps'];
const getAllDatasourcesKey = (appId: string, page?: { search?: string; limit?: number; offset?: number }) =>
  page
    ? ['datasources', appId, 'page', { search: page.search || '', limit: page.limit, offset: page.offset ?? 0 }]
    : ['datasources', appId];
const getDatasourceKey = (appId: string, datasourceId: string) => ['datasource', appId, datasourceId];
const getAllDynamicQueriesKey = (
  appId: string,
  datasourceId: string,
  page?: { search?: string; limit?: number; offset?: number }
) =>
  page
    ? [
        'dynamic-queries',
        appId,
        datasourceId,
        'page',
        { search: page.search || '', limit: page.limit, offset: page.offset ?? 0 },
      ]
    : ['dynamic-queries', appId, datasourceId];
const readDynamicQueryKey = (appId: string, datasourceId: string, queryId: string) => [
  'dynamic-query',
  appId,
  datasourceId,
  queryId,
];
const getDatasourceResourcesKey = (appId: string, datasourceId: string) => [
  'datasource-resources',
  appId,
  datasourceId,
];
const getCurrentUserKey = () => ['whoami'];
const getApiServicesKey = (appId: string) => ['api-services', appId];
const getAuthenticatorsKey = (appId: string) => ['authenticators', appId];
const getAuthenticatorKey = (appId: string, authId: string) => ['authenticator', appId, authId];
const getOAuthAppsKey = (appId: string) => ['oauth-apps', appId];
const getOAuthAppKey = (appId: string, oauthAppId: string) => ['oauth-app', appId, oauthAppId];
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
const getLLMConfigKey = (appId: string, configId: string) => ['llm-config', appId, configId];
const getKnowledgeBasesKey = (appId: string) => ['knowledge-bases', appId];
const getKnowledgeBaseKey = (appId: string, kbId: string) => ['knowledge-base', appId, kbId];
const getKnowledgeBaseDocumentsKey = (appId: string, kbId: string) => ['knowledge-base-documents', appId, kbId];
const getKnowledgeBaseIndexStatusKey = (appId: string, kbId: string) => ['knowledge-base-index-status', appId, kbId];
const getWorkflowsKey = (
  appId: string,
  namespace?: string,
  page?: { search?: string; limit?: number; offset?: number }
) => {
  const base = namespace ? ['workflows', appId, namespace] : ['workflows', appId];
  if (page) {
    return [...base, 'page', { search: page.search || '', limit: page.limit, offset: page.offset ?? 0 }];
  }
  return base;
};
const getVoiceAgentsKey = (appId: string) => ['voice-agents', appId];
const getTtsConfigsKey = (appId: string) => ['tts-configs', appId];
const getSttConfigsKey = (appId: string) => ['stt-configs', appId];
const getTelephonyConfigsKey = (appId: string) => ['telephony-configs', appId];
const getVoiceAgentKey = (appId: string, agentId: string) => ['voice-agent', appId, agentId];
const getTtsConfigKey = (appId: string, configId: string) => ['tts-config', appId, configId];
const getSttConfigKey = (appId: string, configId: string) => ['stt-config', appId, configId];
const getTelephonyConfigKey = (appId: string, configId: string) => ['telephony-config', appId, configId];
/** Without a version this is the prefix of every version's key, so it refreshes them all. */
const getWorkflowKey = (appId: string, workflowId: string, version?: number) =>
  version !== undefined ? ['workflow', appId, workflowId, version] : ['workflow', appId, workflowId];
const getAgentKey = (appId: string, agentId: string, version?: number) =>
  version !== undefined ? ['agent', appId, agentId, version] : ['agent', appId, agentId];
const getAgentVersionsKey = (appId: string, agentId: string) => ['agent-versions', appId, agentId];
const getWorkflowVersionsKey = (appId: string, workflowId: string) => ['workflow-versions', appId, workflowId];
const getToolsKey = (appId: string) => ['tools', appId];
const getApiServiceKey = (appId: string, serviceId: string) => ['api-service', appId, serviceId];
const getConfigurationsKey = (appId: string, namespace?: string) =>
  namespace ? ['configurations', appId, namespace] : ['configurations', appId];
const getConfigurationKey = (appId: string, namespace: string, key: string) => ['configuration', appId, namespace, key];
const getMessageProcessorsKey = (appId: string, page?: { search?: string; limit?: number; offset?: number }) =>
  page
    ? ['message-processors', appId, 'page', { search: page.search || '', limit: page.limit, offset: page.offset ?? 0 }]
    : ['message-processors', appId];
const getMessageProcessorKey = (appId: string, processorId: string) => ['message-processor', appId, processorId];
const getAppByIdKey = (appId: string) => ['app-by-id', appId];
const getAppUsersKey = (appId: string) => ['app-users', appId];
const getConsoleUsersKey = () => ['console-users'];
const getUserKey = (userId: string) => ['user', userId];
const getUserAppsKey = (userId: string) => ['user-apps', userId];
const getVoiceAgentToolsKey = (appId: string) => ['voice-agent-tools', appId];
const getVoiceAgentToolKey = (appId: string, toolId: string) => ['voice-agent-tool', appId, toolId];
const getAgentToolsKey = (appId: string, agentId: string) => ['agent-tools', appId, agentId];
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
