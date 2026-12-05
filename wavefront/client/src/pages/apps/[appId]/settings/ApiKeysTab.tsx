import DeleteConfirmationDialog from '@app/components/DeleteConfirmationDialog';
import { EmptyStateCard } from '@app/components/EmptyCard';
import ListHeader from '@app/components/ListHeader';
import ResourceCard from '@app/components/ResourceCard';
import ResourceList, { ResourceListSkeleton } from '@app/components/ResourceList';
import { Alert, AlertDescription, AlertTitle } from '@app/components/ui/alert';
import {
  AlertDialog,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@app/components/ui/alert-dialog';
import { Button } from '@app/components/ui/button';
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@app/components/ui/table';
import {
  useCreateHmacKey,
  useDeleteConfirm,
  useDeleteHmacKey,
  useGetHmacKeys,
  useGetPayloadEncryptionRules,
} from '@app/hooks';
import { extractErrorMessage } from '@app/lib/errors';
import { CreatedHmacKey, HmacKey, HmacKeyInUseData } from '@app/types/payload-encryption';
import { matchesSearch } from '@app/utils/search';
import { isAxiosError } from 'axios';
import dayjs from 'dayjs';
import { AlertTriangle, KeyRound, Trash2 } from 'lucide-react';
import React, { useMemo, useState } from 'react';
import CopyButton from './CopyButton';
import CreatedKeyDialog from './CreatedKeyDialog';

type InUse = { clientKey: string; paths: string[] };

/** The rule paths from a 409 on delete, or null for any other error. */
const referencingPaths = (error: unknown): string[] | null => {
  if (!isAxiosError(error) || error.response?.status !== 409) return null;
  const data = (error.response.data as { data?: HmacKeyInUseData } | undefined)?.data;
  return data?.paths ?? [];
};

const formatCreated = (createdAt: string) => dayjs(createdAt).format('DD MMM YYYY, HH:mm');

interface ApiKeysTabProps {
  appId: string | undefined;
  /** Switches to the payload-encryption tab, to take a key out of the rules naming it. */
  onEditRules: () => void;
}

const ApiKeysTab: React.FC<ApiKeysTabProps> = ({ appId, onEditRules }) => {
  const { data: keys = [], isLoading, isError, error } = useGetHmacKeys(appId);
  const { data: rules = [] } = useGetPayloadEncryptionRules(appId);
  const createKey = useCreateHmacKey(appId);
  const deleteKey = useDeleteHmacKey(appId);

  const [searchQuery, setSearchQuery] = useState('');
  const [created, setCreated] = useState<CreatedHmacKey | null>(null);
  const [inUse, setInUse] = useState<InUse | null>(null);

  const deletion = useDeleteConfirm<HmacKey>(async (key) => {
    try {
      await deleteKey.mutateAsync(key.client_key);
    } catch (deleteError) {
      const paths = referencingPaths(deleteError);
      if (paths === null) throw deleteError;
      // Close the confirmation and say which rules still name it.
      setInUse({ clientKey: key.client_key, paths });
    }
  });

  // How many encryption rules name each key, so a key in use is visible before trying to delete it.
  const ruleCounts = useMemo(() => {
    const counts = new Map<string, number>();
    rules.forEach((rule) => rule.client_keys.forEach((key) => counts.set(key, (counts.get(key) ?? 0) + 1)));
    return counts;
  }, [rules]);
  const usageLabel = (clientKey: string) => {
    const count = ruleCounts.get(clientKey) ?? 0;
    return count === 0 ? 'Not used' : `${count} rule${count > 1 ? 's' : ''}`;
  };

  const handleCreate = () => createKey.mutate(undefined, { onSuccess: setCreated });

  const filteredKeys = keys.filter((key) => matchesSearch(searchQuery, key.client_key));

  return (
    <>
      <ListHeader
        search={{ value: searchQuery, onChange: setSearchQuery, placeholder: 'Search keys' }}
        primary={{
          label: createKey.isPending ? 'Creating…' : 'Create key',
          onClick: handleCreate,
          disabled: createKey.isPending,
        }}
      />

      <p className="frost-text-muted mb-4 shrink-0 text-[13.5px]">
        Clients use these keys to sign requests with HMAC and to encrypt request bodies for routes that require payload
        encryption. Each key's secret is shown once, when it's created.
      </p>

      {isLoading ? (
        <ResourceListSkeleton view="table" count={3} />
      ) : isError ? (
        <Alert variant="destructive">
          <AlertTriangle className="h-4 w-4" />
          <AlertTitle>Couldn't load API keys</AlertTitle>
          <AlertDescription>{extractErrorMessage(error) || 'Something went wrong'}</AlertDescription>
        </Alert>
      ) : filteredKeys.length === 0 ? (
        <div className="mt-10 flex justify-center">
          <EmptyStateCard
            icon={searchQuery ? undefined : KeyRound}
            title={searchQuery ? 'No keys match your search' : 'No API keys yet'}
            description={
              searchQuery
                ? 'No keys match your search.'
                : 'Create a key for each client that signs or encrypts requests to this app.'
            }
            actionText={searchQuery ? '' : 'Create key'}
            onActionClick={handleCreate}
          />
        </div>
      ) : (
        <ResourceList
          view="table"
          cards={filteredKeys.map((key) => (
            <ResourceCard
              key={key.id}
              icon={KeyRound}
              title={key.client_key}
              metadata={[
                { label: 'Client key', value: key.client_key, isMono: true, isCopyable: true },
                { label: 'Created', value: dayjs(key.created_at).format('DD MMM YYYY') },
                { label: 'Rules', value: usageLabel(key.client_key) },
              ]}
              onDeleteClick={(e) => deletion.ask(key, e)}
              deleteTitle="Delete key"
            />
          ))}
          table={
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Client key</TableHead>
                  <TableHead>Created</TableHead>
                  <TableHead>Encryption rules</TableHead>
                  <TableHead className="text-right">Actions</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {filteredKeys.map((key) => (
                  <TableRow key={key.id}>
                    <TableCell>
                      <div className="flex items-center gap-1">
                        <code className="frost-text font-mono text-[13px]">{key.client_key}</code>
                        <CopyButton value={key.client_key} label={`Copy ${key.client_key}`} />
                      </div>
                    </TableCell>
                    <TableCell className="frost-text-muted">{formatCreated(key.created_at)}</TableCell>
                    <TableCell className="frost-text-muted">{usageLabel(key.client_key)}</TableCell>
                    <TableCell className="text-right">
                      <Button
                        variant="ghost"
                        size="sm"
                        onClick={(e) => deletion.ask(key, e)}
                        title="Delete key"
                        aria-label={`Delete ${key.client_key}`}
                      >
                        <Trash2 className="h-4 w-4 text-red-600" />
                      </Button>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          }
        />
      )}

      <DeleteConfirmationDialog
        {...deletion.dialogProps}
        title="Delete API key"
        message={`Delete "${deletion.item?.client_key}"? Clients using it will no longer be able to sign or encrypt requests. This action cannot be undone.`}
      />

      <AlertDialog open={inUse !== null} onOpenChange={(open) => !open && setInUse(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Key in use</AlertDialogTitle>
            <AlertDialogDescription>
              {inUse?.clientKey} can't be deleted while these payload encryption rules use it. Remove it from them
              first.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <ul className="frost-text list-disc space-y-1 pl-5 text-sm">
            {inUse?.paths.map((path) => (
              <li key={path}>
                <code className="font-mono text-[13px] break-all">{path}</code>
              </li>
            ))}
          </ul>
          <AlertDialogFooter>
            <Button type="button" variant="outline" onClick={() => setInUse(null)}>
              Close
            </Button>
            <Button
              type="button"
              onClick={() => {
                setInUse(null);
                onEditRules();
              }}
            >
              Edit rules
            </Button>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      <CreatedKeyDialog created={created} onClose={() => setCreated(null)} />
    </>
  );
};

export default ApiKeysTab;
