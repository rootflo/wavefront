import { PageActionsContext } from '@app/components/PageActionsContext';
import PageBreadcrumb from '@app/components/PageBreadcrumb';
import PageTitle from '@app/components/PageTitle';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@app/components/ui/tabs';
import { useDashboardStore } from '@app/store';
import React, { useState } from 'react';
import { useParams, useSearchParams } from 'react-router';
import ApiKeysTab from './ApiKeysTab';
import PayloadEncryptionTab from './PayloadEncryptionTab';
import { RuleDraft } from './payload-encryption-rules';

const TABS = ['api-keys', 'payload-encryption'] as const;
type SettingsTab = (typeof TABS)[number];

const isSettingsTab = (value: string | null): value is SettingsTab => TABS.includes(value as SettingsTab);

/** App settings: the HMAC API keys, and the routes that require an encrypted request body (admin only). */
const SettingsPage: React.FC = () => {
  const { app } = useParams<{ app: string }>();
  const { selectedApp } = useDashboardStore();
  const [searchParams, setSearchParams] = useSearchParams();
  // Where the active tab's search and buttons render, so they sit on the title's row.
  const [actionsSlot, setActionsSlot] = useState<HTMLElement | null>(null);
  // Unsaved rule edits live here, so switching to the keys tab and back keeps them. They belong to one app.
  const [draftState, setDraftState] = useState<{ app?: string; drafts: RuleDraft[] | null }>({ drafts: null });
  const ruleDrafts = draftState.app === app ? draftState.drafts : null;
  const setRuleDrafts = (drafts: RuleDraft[] | null) => setDraftState({ app, drafts });

  const requestedTab = searchParams.get('tab');
  const activeTab: SettingsTab = isSettingsTab(requestedTab) ? requestedTab : 'api-keys';
  const selectTab = (tab: string) =>
    setSearchParams(
      (params) => {
        params.set('tab', tab);
        return params;
      },
      { replace: true }
    );

  return (
    <PageActionsContext.Provider value={{ element: actionsSlot }}>
      <div className="flex h-full min-h-0 w-full flex-col p-4 sm:p-8">
        <PageBreadcrumb className="shrink-0" items={[{ label: 'Settings', to: `/apps/${app}/settings` }]} />

        <div className="mb-5 flex shrink-0 flex-col gap-3 md:mb-6 xl:flex-row xl:items-end xl:justify-between xl:gap-5">
          <div className="min-w-0">
            <PageTitle>Settings</PageTitle>
            <p className="frost-text-muted mt-1 text-[13.5px] md:mt-2 md:text-sm">
              API keys and request encryption for {selectedApp?.app_name ?? 'this app'}
            </p>
          </div>
          <div ref={setActionsSlot} className="min-w-0 xl:shrink-0" />
        </div>

        <Tabs value={activeTab} onValueChange={selectTab} className="flex min-h-0 flex-1 flex-col">
          <TabsList className="shrink-0 self-start">
            <TabsTrigger value="api-keys">API keys</TabsTrigger>
            <TabsTrigger value="payload-encryption">Payload encryption</TabsTrigger>
          </TabsList>

          <TabsContent value="api-keys" className="mt-6 flex min-h-0 flex-1 flex-col">
            <ApiKeysTab appId={app} onEditRules={() => selectTab('payload-encryption')} />
          </TabsContent>
          <TabsContent value="payload-encryption" className="mt-6 flex min-h-0 flex-1 flex-col">
            <PayloadEncryptionTab
              appId={app}
              drafts={ruleDrafts}
              onDraftsChange={setRuleDrafts}
              onGoToKeys={() => selectTab('api-keys')}
            />
          </TabsContent>
        </Tabs>
      </div>
    </PageActionsContext.Provider>
  );
};

export default SettingsPage;
