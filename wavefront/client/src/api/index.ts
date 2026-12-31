import http from '@app/lib/axios';
import { itemHeaders } from '@app/lib/namespace';
import { AxiosInstance, AxiosRequestConfig } from 'axios';
import { AgentService } from './agent-service';
import { ApiServiceService } from './api-service-service';
import { AppService } from './app-service';
import { AppUserService } from './app-user-service';
import { AuthenticatorService } from './authenticator-service';
import { ChatbotService } from './chatbot-service';
import { ConfigurationService } from './configuration-service';
import { ConsoleAuthService } from './console-auth-service';
import { DatasourcesService } from './datasources-service';
import { DeveloperSettingsService } from './developer-settings-service';
import { GuardrailsService } from './guardrails-service';
import { EmailConnectionService } from './email-service';
import { OAuthAppService } from './oauth-app-service';
import { KnowledgeBaseService } from './knowledge-base-service';
import { LLMInferenceService } from './llm-inference-service';
import { MessageProcessorService } from './message-processor-service';
import { NamespaceService } from './namespace-service';
import { ScheduledJobService } from './scheduled-job-service';
import { SecretService } from './secret-service';
import { SttConfigService } from './stt-config-service';
import { TelephonyConfigService } from './telephony-config-service';
import { ToolService } from './tool-service';
import { TriggerService } from './trigger-service';
import { TtsConfigService } from './tts-config-service';
import { UserService } from './user-service';
import { VoiceAgentService } from './voice-agent-service';
import { WorkflowService } from './workflow-service';
import { YamlValidationService } from './yaml-validation-service';

/**
 * The verbs of `instance` with every request naming the item's `namespace`, through the same interceptors. A call that
 * names one itself wins.
 */
const naming = (instance: AxiosInstance, namespace: string) => {
  const named = (config?: AxiosRequestConfig): AxiosRequestConfig => ({
    ...config,
    headers: { ...itemHeaders(namespace), ...config?.headers },
  });
  return {
    get: (url: string, config?: AxiosRequestConfig) => instance.get(url, named(config)),
    delete: (url: string, config?: AxiosRequestConfig) => instance.delete(url, named(config)),
    post: (url: string, data?: unknown, config?: AxiosRequestConfig) => instance.post(url, data, named(config)),
    put: (url: string, data?: unknown, config?: AxiosRequestConfig) => instance.put(url, data, named(config)),
    patch: (url: string, data?: unknown, config?: AxiosRequestConfig) => instance.patch(url, data, named(config)),
  } as AxiosInstance;
};

class FloConsoleService {
  constructor(
    private http: AxiosInstance,
    private namespace?: string
  ) {}

  /** The same services for an item of `namespace`; without one, these. */
  in(namespace?: string): FloConsoleService {
    return namespace ? new FloConsoleService(naming(http, namespace), namespace) : this;
  }

  get agentService() {
    return new AgentService(this.http, this.namespace);
  }

  get apiServiceService() {
    return new ApiServiceService(this.http);
  }

  get appService() {
    return new AppService(this.http);
  }

  get appUserService() {
    return new AppUserService(this.http);
  }

  get authenticatorService() {
    return new AuthenticatorService(this.http);
  }

  get chatbotService() {
    return new ChatbotService(this.http);
  }

  get configurationService() {
    return new ConfigurationService(this.http);
  }

  get consoleAuthService() {
    return new ConsoleAuthService(this.http);
  }

  get datasourcesService() {
    return new DatasourcesService(this.http);
  }

  get developerSettingsService() {
    return new DeveloperSettingsService(this.http);
  }

  get guardrailsService() {
    return new GuardrailsService(this.http);
  }

  get emailConnectionService() {
    return new EmailConnectionService(this.http);
  }

  get oauthAppService() {
    return new OAuthAppService(this.http);
  }

  get knowledgeBaseService() {
    return new KnowledgeBaseService(this.http);
  }

  get llmInferenceService() {
    return new LLMInferenceService(this.http);
  }

  get messageProcessorService() {
    return new MessageProcessorService(this.http);
  }

  get namespaceService() {
    return new NamespaceService(this.http);
  }

  get scheduledJobService() {
    return new ScheduledJobService(this.http);
  }

  get secretService() {
    return new SecretService(this.http);
  }

  get triggerService() {
    return new TriggerService(this.http);
  }

  get sttConfigService() {
    return new SttConfigService(this.http);
  }

  get telephonyConfigService() {
    return new TelephonyConfigService(this.http);
  }

  get toolService() {
    return new ToolService(this.http);
  }

  get ttsConfigService() {
    return new TtsConfigService(this.http);
  }

  get userService() {
    return new UserService(this.http);
  }

  get voiceAgentService() {
    return new VoiceAgentService(this.http);
  }

  get workflowService() {
    return new WorkflowService(this.http);
  }

  get yamlValidationService() {
    return new YamlValidationService(this.http);
  }
}

const floConsoleService = new FloConsoleService(http);

export default floConsoleService;
