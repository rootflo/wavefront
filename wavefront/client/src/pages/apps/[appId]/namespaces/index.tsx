import { InfoBanner } from '@app/components/Banner';
import DeleteConfirmationDialog from '@app/components/DeleteConfirmationDialog';
import { EmptyStateCard } from '@app/components/EmptyCard';
import ListHeader from '@app/components/ListHeader';
import PageBreadcrumb from '@app/components/PageBreadcrumb';
import ResourceCard, { ResourceCardSkeleton } from '@app/components/ResourceCard';
import { useDeleteConfirm, useDeleteNamespace, useGetNamespaceList } from '@app/hooks';
import { DEFAULT_NAMESPACE } from '@app/lib/namespace';
import { useDashboardStore, useNotifyStore } from '@app/store';
import { NamespaceContentsData, NamespaceItem } from '@app/types/namespace';
import { matchesSearch } from '@app/utils/search';
import {
  AlertDialog,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from '@wavefront/ui/alert-dialog';
import { Button } from '@wavefront/ui/button';
import { isAxiosError } from 'axios';
import dayjs from 'dayjs';
import { Layers } from 'lucide-react';
import React, { useState } from 'react';
import { useNavigate, useParams } from 'react-router';
import NamespaceFormDialog from './NamespaceFormDialog';
import { kindLabel, NOT_ENFORCED } from './labels';

type InUse = { name: string; contents: Record<string, number> };

/** What the namespace still holds, from a 409 on delete, or null for any other error. */
const remainingContents = (error: unknown): Record<string, number> | null => {
  if (!isAxiosError(error) || error.response?.status !== 409) return null;
  return (error.response.data as { data?: NamespaceContentsData } | undefined)?.data?.contents ?? null;
};

const NamespacesPage: React.FC = () => {
  const { app } = useParams<{ app: string }>();
  const navigate = useNavigate();
  const { selectedApp } = useDashboardStore();
  const { reset: hideError } = useNotifyStore();
  const { data: list, isLoading } = useGetNamespaceList(app);
  const deleteNamespace = useDeleteNamespace(app);

  const [searchQuery, setSearchQuery] = useState('');
  const [formOpen, setFormOpen] = useState(false);
  const [formNamespace, setFormNamespace] = useState<NamespaceItem | null>(null);
  const [inUse, setInUse] = useState<InUse | null>(null);

  const deletion = useDeleteConfirm<NamespaceItem>(async ({ name }) => {
    try {
      await deleteNamespace.mutateAsync(name);
    } catch (error) {
      const contents = remainingContents(error);
      if (contents === null) throw error;
      // Close the confirmation and say what is still in it, without the error covering that.
      hideError();
      setInUse({ name, contents });
    }
  });

  const openForm = (namespace: NamespaceItem | null) => {
    setFormNamespace(namespace);
    setFormOpen(true);
  };

  const openNamespace = (name: string) => navigate(`/apps/${app}/namespaces/${encodeURIComponent(name)}`);

  const namespaces = (list?.namespaces ?? []).filter((item) => matchesSearch(searchQuery, item.name, item.description));

  return (
    <div className="flex h-full w-full flex-col p-4 sm:p-8">
      <PageBreadcrumb className="shrink-0" items={[{ label: 'Namespaces', to: `/apps/${app}/namespaces` }]} />

      <ListHeader
        title="Namespaces"
        count={namespaces.length || undefined}
        subtitle={<>Keep the things of different teams or use cases apart in {selectedApp?.app_name}</>}
        search={{ value: searchQuery, onChange: setSearchQuery, placeholder: 'Search namespaces' }}
        primary={{ label: 'Create namespace', onClick: () => openForm(null) }}
      />

      {list && list.enforcement !== 'enforce' ? <InfoBanner message={NOT_ENFORCED} /> : null}

      <div className="-mx-1 -mt-2 grid gap-3 px-1 pt-2 pb-24 sm:grid-cols-2 sm:gap-6 sm:pb-10 lg:grid-cols-3">
        {isLoading ? (
          Array.from({ length: 6 }).map((_, index) => (
            <ResourceCardSkeleton key={index} showDescription metadataCount={1} />
          ))
        ) : namespaces.length === 0 ? (
          <div className="col-span-full mt-10 flex justify-center">
            <EmptyStateCard
              title="No namespaces found"
              description={
                searchQuery ? 'No namespaces match your search.' : 'Create a namespace to keep a use case apart'
              }
              actionText="Create Namespace"
              onActionClick={() => openForm(null)}
            />
          </div>
        ) : (
          namespaces.map((namespace) => (
            <ResourceCard
              key={namespace.name}
              icon={Layers}
              title={namespace.name}
              description={namespace.description || undefined}
              metadata={[{ label: 'Created', value: dayjs(namespace.created_at).format('DD MMM YYYY') }]}
              onClick={() => openNamespace(namespace.name)}
              onEditClick={(e) => {
                e.stopPropagation();
                openForm(namespace);
              }}
              editTitle="Edit namespace"
              onDeleteClick={namespace.name === DEFAULT_NAMESPACE ? undefined : (e) => deletion.ask(namespace, e)}
              deleteTitle="Delete namespace"
            />
          ))
        )}
      </div>

      <DeleteConfirmationDialog
        {...deletion.dialogProps}
        title="Delete Namespace"
        message={`Are you sure you want to delete "${deletion.item?.name}"? Only an empty namespace can be deleted.`}
      />

      <AlertDialog open={inUse !== null} onOpenChange={(open) => !open && setInUse(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Namespace not empty</AlertDialogTitle>
            <AlertDialogDescription>{inUse?.name} can't be deleted while it holds:</AlertDialogDescription>
          </AlertDialogHeader>
          <ul className="frost-text list-disc space-y-1 pl-5 text-sm">
            {Object.entries(inUse?.contents ?? {}).map(([kind, count]) => (
              <li key={kind}>
                {kindLabel(kind)}: {count}
              </li>
            ))}
          </ul>
          <AlertDialogFooter>
            <Button type="button" variant="outline" onClick={() => setInUse(null)}>
              Close
            </Button>
            <Button type="button" onClick={() => inUse && openNamespace(inUse.name)}>
              Show contents
            </Button>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>

      <NamespaceFormDialog isOpen={formOpen} onOpenChange={setFormOpen} namespace={formNamespace} />
    </div>
  );
};

export default NamespacesPage;
