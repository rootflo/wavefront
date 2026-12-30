import NamespaceGate from '@app/components/NamespaceGate';
import Dashboard from '@app/pages/apps';
import Agents from '@app/pages/apps/[appId]/agents';
import AgentDetail from '@app/pages/apps/[appId]/agents/[id]';
import ApiServiceManagement from '@app/pages/apps/[appId]/api-services';
import ApiServiceDetail from '@app/pages/apps/[appId]/api-services/[id]';
import AuthenticatorsPage from '@app/pages/apps/[appId]/authenticators';
import AuthenticatorDetailPage from '@app/pages/apps/[appId]/authenticators/[authId]';
import ChatbotsPage from '@app/pages/apps/[appId]/chatbots';
import DatasourcesManagement from '@app/pages/apps/[appId]/datasources';
import DatasourceDetail from '@app/pages/apps/[appId]/datasources/[datasourceId]';
import EmailConnectionsPage from '@app/pages/apps/[appId]/email-connections';
import OAuthAppsPage from '@app/pages/apps/[appId]/oauth-apps';
import ScheduledJobsPage from '@app/pages/apps/[appId]/scheduled-jobs';
import SecretsPage from '@app/pages/apps/[appId]/secrets';
import SettingsPage from '@app/pages/apps/[appId]/settings';
// import TriggersPage from '@app/pages/apps/[appId]/triggers';
import ConfigurationsManagement from '@app/pages/apps/[appId]/configurations';
import ConfigurationDetail from '@app/pages/apps/[appId]/configurations/[configKey]';
import NamespacesPage from '@app/pages/apps/[appId]/namespaces';
import NamespaceDetail from '@app/pages/apps/[appId]/namespaces/[name]';
import FunctionsManagement from '@app/pages/apps/[appId]/functions';
import FunctionDetail from '@app/pages/apps/[appId]/functions/[functionId]';
import KnowledgeBaseDetailPage from '@app/pages/apps/[appId]/knowledge-bases/[kbId]';
import KnowledgeBasesListPage from '@app/pages/apps/[appId]/knowledge-bases/index';
import GuardrailsManagement from '@app/pages/apps/[appId]/guardrails';
import ModelHub from '@app/pages/apps/[appId]/model-hub';
import ModelDetail from '@app/pages/apps/[appId]/model-hub/[configId]';
import VoiceAgentsPage from '@app/pages/apps/[appId]/voice-agents';
import VoiceAgentsLayout from '@app/pages/apps/[appId]/voice-agents/layout';
import SttConfigsPage from '@app/pages/apps/[appId]/voice-agents/stt-configs';
import TelephonyConfigsPage from '@app/pages/apps/[appId]/voice-agents/telephony-configs';
import ToolsPage from '@app/pages/apps/[appId]/voice-agents/tools';
import TtsConfigsPage from '@app/pages/apps/[appId]/voice-agents/tts-configs';
import WorkflowManagement from '@app/pages/apps/[appId]/workflows';
import WorkflowDetail from '@app/pages/apps/[appId]/workflows/[id]';
import WorkflowEditorPage from '@app/pages/apps/[appId]/workflows/editor';
import { WORKFLOW_EDITOR_NEW_PATH, WORKFLOW_EDITOR_PATH } from './standalone-paths';
import WorkflowsLayout from '@app/pages/apps/[appId]/workflows/layout';
import UsersPage from '@app/pages/apps/users';
import CreateApp from '@app/pages/apps/create';
import EditApp from '@app/pages/apps/edit/[appId]';
import AppLayout from '@app/pages/apps/layout';
import ForgotPassword from '@app/pages/forgot-password';
import Login from '@app/pages/login';
import Logout from '@app/pages/logout';
import ResetPassword from '@app/pages/reset-password';
import { Navigate } from 'react-router';

const routes = {
  public: [
    {
      path: '/',
      element: <Navigate to="/login" />,
    },
    {
      path: '/login',
      element: <Login />,
    },
    {
      path: '/forgot-password',
      element: <ForgotPassword />,
    },
    {
      path: '/reset-password',
      element: <ResetPassword />,
    },
  ],
  private: [
    {
      path: '/apps',
      element: <Dashboard />,
    },
    {
      path: '/logout',
      element: <Logout />,
    },
    {
      path: '/apps/users',
      element: <UsersPage />,
    },
    {
      path: 'apps/:app',
      element: (
        <NamespaceGate>
          <AppLayout />
        </NamespaceGate>
      ),
      children: [
        {
          path: 'agents',
          element: <Agents />,
        },
        {
          path: 'agents/:id',
          element: <AgentDetail />,
        },
        {
          path: 'api-services',
          element: <ApiServiceManagement />,
        },
        {
          path: 'api-services/:id',
          element: <ApiServiceDetail />,
        },
        {
          path: 'secrets',
          element: <SecretsPage />,
        },
        {
          path: 'namespaces',
          element: <NamespacesPage />,
        },
        {
          path: 'namespaces/:name',
          element: <NamespaceDetail />,
        },
        {
          path: 'settings',
          element: <SettingsPage />,
        },
        {
          path: 'datasources',
          element: <DatasourcesManagement />,
        },
        {
          path: 'datasources/:datasourceId',
          element: <DatasourceDetail />,
        },
        {
          path: 'email-connections',
          element: <EmailConnectionsPage />,
        },
        {
          path: 'oauth-apps',
          element: <OAuthAppsPage />,
        },
        // {
        //   path: 'triggers',
        //   element: <TriggersPage />,
        // },
        {
          path: 'scheduled-jobs',
          element: <ScheduledJobsPage />,
        },
        {
          path: 'knowledge-bases',
          element: <KnowledgeBasesListPage />,
        },
        {
          path: 'knowledge-bases/:kbId',
          element: <KnowledgeBaseDetailPage />,
        },
        {
          path: 'model-hub',
          element: <ModelHub />,
        },
        {
          path: 'model-hub/:modelId',
          element: <ModelDetail />,
        },
        {
          path: 'guardrails',
          element: <GuardrailsManagement />,
        },
        {
          path: 'workflows',
          element: <WorkflowsLayout />,
          children: [
            {
              index: true,
              element: <WorkflowManagement />,
            },
            {
              path: ':id',
              element: <WorkflowDetail />,
            },
          ],
        },
        {
          path: 'chatbots',
          element: <ChatbotsPage />,
        },
        {
          path: 'configurations',
          element: <ConfigurationsManagement />,
        },
        {
          path: 'configurations/:namespace/:configKey',
          element: <ConfigurationDetail />,
        },
        {
          path: 'functions',
          element: <FunctionsManagement />,
        },
        {
          path: 'functions/:functionId',
          element: <FunctionDetail />,
        },
        {
          path: 'voice-agents',
          element: <VoiceAgentsLayout />,
          children: [
            {
              index: true,
              element: <VoiceAgentsPage />,
            },
            {
              path: 'tools',
              element: <ToolsPage />,
            },
            {
              path: 'tts-configs',
              element: <TtsConfigsPage />,
            },
            {
              path: 'stt-configs',
              element: <SttConfigsPage />,
            },
            {
              path: 'telephony-configs',
              element: <TelephonyConfigsPage />,
            },
          ],
        },
        {
          path: 'authenticators',
          element: <AuthenticatorsPage />,
        },
        {
          path: 'authenticators/:authId',
          element: <AuthenticatorDetailPage />,
        },
      ],
    },
    {
      path: '/apps/create',
      element: <CreateApp />,
    },
    {
      path: '/apps/edit/:appId',
      element: <EditApp />,
    },
  ],
  // Authenticated pages rendered without the dashboard chrome (top bar, scrolling main)
  fullscreen: [
    {
      // The workflow editor always opens in its own browser tab
      path: WORKFLOW_EDITOR_NEW_PATH,
      element: (
        <NamespaceGate>
          <WorkflowEditorPage />
        </NamespaceGate>
      ),
    },
    {
      path: WORKFLOW_EDITOR_PATH,
      element: (
        <NamespaceGate>
          <WorkflowEditorPage />
        </NamespaceGate>
      ),
    },
  ],
  admin: [],
  manager: [],
};

export default routes;
