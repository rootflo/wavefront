import { EmptyStateCard } from '@app/components/EmptyCard';
import ListHeader from '@app/components/ListHeader';
import MultiSelect from '@app/components/MultiSelect';
import { Alert, AlertDescription, AlertTitle } from '@app/components/ui/alert';
import { Button } from '@app/components/ui/button';
import { Input } from '@app/components/ui/input';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@app/components/ui/select';
import { Skeleton } from '@app/components/ui/skeleton';
import { useGetHmacKeys, useGetPayloadEncryptionRules, useUpdatePayloadEncryptionRules } from '@app/hooks';
import { extractErrorMessage } from '@app/lib/errors';
import { cn } from '@app/lib/utils';
import { HmacKey, PayloadEncryptionAction } from '@app/types/payload-encryption';
import { AlertTriangle, KeyRound, Lock, Plus, Save, Trash2, Undo2 } from 'lucide-react';
import React, { useMemo, useState } from 'react';
import {
  ACTION_LABELS,
  MAX_RULES,
  RuleDraft,
  emptyRule,
  hasErrors,
  rulesChanged,
  toDrafts,
  toRules,
  validateRule,
} from './payload-encryption-rules';

const getKeyId = (key: HmacKey) => key.client_key;

interface PayloadEncryptionTabProps {
  appId: string | undefined;
  /** Unsaved edits, held by the page so they survive switching tabs; null follows the saved rules. */
  drafts: RuleDraft[] | null;
  onDraftsChange: (drafts: RuleDraft[] | null) => void;
  /** Switches to the API keys tab. */
  onGoToKeys: () => void;
}

const PayloadEncryptionTab: React.FC<PayloadEncryptionTabProps> = ({ appId, drafts, onDraftsChange, onGoToKeys }) => {
  const rulesQuery = useGetPayloadEncryptionRules(appId);
  const keysQuery = useGetHmacKeys(appId);
  const saveRules = useUpdatePayloadEncryptionRules(appId);

  const saved = useMemo(() => rulesQuery.data ?? [], [rulesQuery.data]);
  const savedDrafts = useMemo(() => toDrafts(saved), [saved]);
  const rows = drafts ?? savedDrafts;
  const keys = useMemo(() => keysQuery.data ?? [], [keysQuery.data]);
  const knownKeys = useMemo(
    () => (keysQuery.isSuccess ? new Set(keys.map(getKeyId)) : undefined),
    [keys, keysQuery.isSuccess]
  );

  // Rows whose errors are shown: saved ones, and new ones once they've been edited.
  const [touched, setTouched] = useState<Set<string>>(new Set());
  const savedIds = useMemo(() => new Set(savedDrafts.map((draft) => draft.id)), [savedDrafts]);
  const showErrorsFor = (id: string) => savedIds.has(id) || touched.has(id);
  const touch = (id: string) => setTouched((current) => (current.has(id) ? current : new Set(current).add(id)));

  const errors = useMemo(() => rows.map((row) => validateRule(row, knownKeys)), [rows, knownKeys]);
  const isValid = errors.every((error) => !hasErrors(error));
  const isDirty = drafts !== null && rulesChanged(drafts, saved);

  const update = (next: RuleDraft[]) => {
    saveRules.reset();
    onDraftsChange(next);
  };
  const updateRow = (id: string, patch: Partial<RuleDraft>) =>
    update(rows.map((row) => (row.id === id ? { ...row, ...patch } : row)));
  const addRule = () => update([...rows, emptyRule()]);
  const removeRule = (id: string) => update(rows.filter((row) => row.id !== id));
  const discard = () => {
    saveRules.reset();
    setTouched(new Set());
    onDraftsChange(null);
  };

  const handleSave = () => {
    if (!isDirty || !isValid) return;
    saveRules.mutate(
      { rules: toRules(rows) },
      {
        onSuccess: () => {
          setTouched(new Set());
          onDraftsChange(null);
        },
      }
    );
  };

  const isLoading = rulesQuery.isLoading || keysQuery.isLoading;
  const loadError = rulesQuery.error ?? keysQuery.error;
  const canAdd = !isLoading && !loadError && rows.length < MAX_RULES;

  return (
    <>
      <ListHeader
        secondary={[
          { label: 'Discard changes', icon: Undo2, onClick: discard, disabled: !isDirty || saveRules.isPending },
        ]}
        primary={{
          label: saveRules.isPending ? 'Saving…' : 'Save rules',
          icon: Save,
          onClick: handleSave,
          disabled: !isDirty || !isValid || saveRules.isPending,
        }}
      />

      <p className="frost-text-muted mb-4 shrink-0 text-[13.5px]">
        Requests to matching routes must send an encrypted body; GET, HEAD and OPTIONS requests are not affected. Use{' '}
        <code className="font-mono">{'{param}'}</code> to match one path segment. An Exclude rule overrides any rule
        that requires encryption.
      </p>

      {saveRules.error ? (
        <Alert variant="destructive" className="mb-4 shrink-0">
          <AlertTriangle className="h-4 w-4" />
          <AlertTitle>Couldn't save the rules</AlertTitle>
          <AlertDescription>{extractErrorMessage(saveRules.error) || 'Something went wrong'}</AlertDescription>
        </Alert>
      ) : null}

      {isLoading ? (
        <div className="flex flex-col gap-3" aria-label="Loading">
          {Array.from({ length: 3 }).map((_, index) => (
            <Skeleton key={index} className="h-14 w-full rounded-xl" />
          ))}
        </div>
      ) : loadError ? (
        <Alert variant="destructive">
          <AlertTriangle className="h-4 w-4" />
          <AlertTitle>Couldn't load payload encryption settings</AlertTitle>
          <AlertDescription>{extractErrorMessage(loadError) || 'Something went wrong'}</AlertDescription>
        </Alert>
      ) : rows.length === 0 && keys.length === 0 ? (
        <div className="mt-10 flex justify-center">
          <EmptyStateCard
            icon={KeyRound}
            title="Create an API key first"
            description="Encrypted requests are sealed with an API key. Create one on the API keys tab, then come back to choose the routes that require encryption."
            actionText="Go to API keys"
            onActionClick={onGoToKeys}
          />
        </div>
      ) : rows.length === 0 ? (
        <div className="mt-10 flex justify-center">
          <EmptyStateCard
            icon={Lock}
            title="No encryption rules"
            description={
              drafts !== null
                ? 'Saving now removes every rule, so all routes accept plain JSON bodies.'
                : 'Every route accepts a plain JSON body. Add a rule to require encryption on a route.'
            }
            actionText="Add rule"
            onActionClick={addRule}
          />
        </div>
      ) : (
        <div className="flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto pb-24 md:pb-10">
          {keys.length === 0 && (
            <Alert variant="info">
              <KeyRound className="h-4 w-4" />
              <AlertTitle>No API keys</AlertTitle>
              <AlertDescription>
                A rule that requires encryption needs at least one key.{' '}
                <button type="button" className="text-brand cursor-pointer hover:underline" onClick={onGoToKeys}>
                  Create one on the API keys tab
                </button>
                .
              </AlertDescription>
            </Alert>
          )}

          <div className="frost-table-panel ring-frost-border rounded-xl border ring-1">
            <div className="frost-text-muted border-frost-border hidden grid-cols-[minmax(0,1fr)_12rem_18rem_2.25rem] gap-3 border-b px-4 py-2.5 text-xs font-medium md:grid">
              <span>Path</span>
              <span>Action</span>
              <span>Allowed keys</span>
              <span className="sr-only">Remove</span>
            </div>
            <ul>
              {rows.map((row, index) => {
                const rowErrors = showErrorsFor(row.id) ? errors[index] : {};
                return (
                  <li
                    key={row.id}
                    data-testid="encryption-rule"
                    className="border-frost-border grid grid-cols-1 gap-3 border-b px-4 py-3 last:border-b-0 md:grid-cols-[minmax(0,1fr)_12rem_18rem_2.25rem] md:items-start"
                  >
                    <div>
                      <Input
                        value={row.path}
                        onChange={(e) => updateRow(row.id, { path: e.target.value })}
                        onBlur={() => touch(row.id)}
                        placeholder="/floware/v1/orders/{order_id}"
                        aria-label={`Rule ${index + 1} path`}
                        aria-invalid={!!rowErrors.path}
                        className={cn('font-mono', rowErrors.path && 'border-red-500/60')}
                        spellCheck={false}
                        autoComplete="off"
                      />
                      {rowErrors.path && <p className="mt-1 text-xs text-red-500">{rowErrors.path}</p>}
                    </div>

                    <Select
                      value={row.action}
                      onValueChange={(value) => {
                        touch(row.id);
                        updateRow(row.id, { action: value as PayloadEncryptionAction });
                      }}
                    >
                      <SelectTrigger aria-label={`Rule ${index + 1} action`}>
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="allow">{ACTION_LABELS.allow}</SelectItem>
                        <SelectItem value="deny">{ACTION_LABELS.deny}</SelectItem>
                      </SelectContent>
                    </Select>

                    <div>
                      {row.action === 'allow' ? (
                        <>
                          <MultiSelect
                            items={keys}
                            selectedIds={row.clientKeys}
                            onChange={(clientKeys) => {
                              touch(row.id);
                              updateRow(row.id, { clientKeys });
                            }}
                            getId={getKeyId}
                            getLabel={getKeyId}
                            placeholder="Choose keys"
                            searchPlaceholder="Search keys"
                            emptyLabel="No API keys yet."
                            selectedCountLabel={(count) => `${count} keys`}
                            allItemsGroupHeading="All keys"
                            aria-invalid={!!rowErrors.clientKeys}
                          />
                          {rowErrors.clientKeys && <p className="mt-1 text-xs text-red-500">{rowErrors.clientKeys}</p>}
                        </>
                      ) : (
                        <p className="frost-text-muted flex h-9 items-center text-[13px]">
                          Never encrypted, for any key
                        </p>
                      )}
                    </div>

                    <Button
                      type="button"
                      variant="ghost"
                      size="icon"
                      onClick={() => removeRule(row.id)}
                      title="Remove rule"
                      aria-label={`Remove rule ${index + 1}`}
                      className="max-md:justify-self-end"
                    >
                      <Trash2 className="h-4 w-4 text-red-600" />
                    </Button>
                  </li>
                );
              })}
            </ul>
          </div>

          <div className="flex items-center justify-between gap-3">
            <Button type="button" variant="outline" onClick={addRule} disabled={!canAdd}>
              <Plus className="size-4" />
              Add rule
            </Button>
            {isDirty && <span className="frost-text-muted text-xs">Unsaved changes</span>}
          </div>
        </div>
      )}
    </>
  );
};

export default PayloadEncryptionTab;
