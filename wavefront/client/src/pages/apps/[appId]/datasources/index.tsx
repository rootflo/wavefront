import ListHeader from '@app/components/ListHeader';
import ListPagination from '@app/components/ListPagination';
import DatasourceCard from './DatasourceCard';
import DeleteConfirmationDialog from '@app/components/DeleteConfirmationDialog';
import { EmptyStateCard } from '@app/components/EmptyCard';
import { ResourceCardSkeleton } from '@app/components/ResourceCard';
import { useDeleteDatasource, useGetDatasourcesPage } from '@app/hooks';
import { DEFAULT_PAGE_SIZE, clampPageOffset } from '@app/lib/pagination';
import { useDashboardStore } from '@app/store';
import { Datasource } from '@app/types/datasource';
import React, { useEffect, useState } from 'react';
import { useNavigate, useParams } from 'react-router';
import CreateDatasourceDialog from './CreateDatasourceDialog';
import PageBreadcrumb from '@app/components/PageBreadcrumb';
import { useDeleteConfirm } from '@app/hooks';

const DatasourcesManagement: React.FC = () => {
  const { app: appId } = useParams<{ app: string }>();

  const [searchTerm, setSearchTerm] = useState('');
  const [debouncedSearch, setDebouncedSearch] = useState('');
  const [pageSize, setPageSize] = useState<number>(DEFAULT_PAGE_SIZE);
  const [offset, setOffset] = useState(0);
  const [createDialogOpen, setCreateDialogOpen] = useState(false);

  useEffect(() => {
    const trimmed = searchTerm.trim();
    if (!trimmed) {
      setDebouncedSearch('');
      return;
    }
    const timer = setTimeout(() => setDebouncedSearch(trimmed), 250);
    return () => clearTimeout(timer);
  }, [searchTerm]);

  const {
    data: datasourcesPage,
    isLoading: datasourcesLoading,
    isFetching,
  } = useGetDatasourcesPage(appId || '', {
    search: debouncedSearch || undefined,
    limit: pageSize,
    offset,
  });
  const datasources = datasourcesPage?.datasources ?? [];
  const total = datasourcesPage?.total ?? 0;

  const { selectedApp } = useDashboardStore();
  const navigate = useNavigate();
  const deleteDatasource = useDeleteDatasource(appId);
  const deletion = useDeleteConfirm<Datasource>((item) => deleteDatasource.mutateAsync(item.id));

  useEffect(() => {
    if (isFetching || total <= 0 || offset < total) return;
    const clamped = clampPageOffset(offset, total, pageSize);
    if (clamped !== offset) {
      setOffset(clamped);
    }
  }, [isFetching, total, offset, pageSize]);

  const handleSearchChange = (value: string) => {
    setSearchTerm(value);
    setOffset(0);
  };

  const handlePageSizeChange = (nextSize: number) => {
    setPageSize(nextSize);
    setOffset(0);
  };

  const handleCreateDatasource = () => {
    setCreateDialogOpen(true);
  };

  const handleDatasourceClick = (datasourceId: string) => {
    navigate(`/apps/${appId}/datasources/${datasourceId}`);
  };

  return (
    <div className="flex h-full min-h-0 w-full flex-col overflow-hidden p-4 max-md:overflow-y-auto sm:p-8">
      <PageBreadcrumb className="shrink-0" items={[{ label: 'Datasources', to: `/apps/${appId}/datasources` }]} />

      <ListHeader
        title="Datasources"
        count={total || undefined}
        subtitle={<>Manage data connections for {selectedApp?.app_name}</>}
        search={{ value: searchTerm, onChange: handleSearchChange, placeholder: 'Search datasources' }}
        primary={{ label: 'Create datasource', onClick: handleCreateDatasource }}
      />
      {datasourcesLoading ? (
        <div className="-mx-1 -mt-2 min-h-0 flex-1 overflow-y-auto max-md:flex-none">
          <div className="grid gap-3 px-1 pt-2 pb-24 sm:grid-cols-2 sm:gap-6 sm:pb-10 lg:grid-cols-3">
            {Array.from({ length: 6 }).map((_, index) => (
              <ResourceCardSkeleton key={index} showDescription metadataCount={3} />
            ))}
          </div>
        </div>
      ) : datasources.length === 0 ? (
        <div className="mt-10 flex justify-center">
          <EmptyStateCard
            title="No datasources found"
            description="Get started by creating your first datasource to connect to external data sources"
            actionText="Create Data Source"
            onActionClick={handleCreateDatasource}
          />
        </div>
      ) : (
        <>
          <div className="-mx-1 -mt-2 min-h-0 flex-1 overflow-y-auto max-md:flex-none">
            <div className="grid gap-3 px-1 pt-2 pb-24 sm:grid-cols-2 sm:gap-6 sm:pb-10 lg:grid-cols-3">
              {datasources.map((datasource) => (
                <DatasourceCard
                  key={datasource.id}
                  datasource={datasource}
                  onClick={handleDatasourceClick}
                  onDeleteClick={(e, item) => deletion.ask(item, e)}
                />
              ))}
            </div>
          </div>

          <ListPagination
            offset={offset}
            pageSize={pageSize}
            itemCount={datasources.length}
            total={total}
            isFetching={isFetching}
            pageSizeLabel="Datasources per page"
            onPageSizeChange={handlePageSizeChange}
            onOffsetChange={setOffset}
          />
        </>
      )}

      {/* Delete Confirmation Dialog */}
      <DeleteConfirmationDialog
        {...deletion.dialogProps}
        title="Delete Datasource"
        message={`Are you sure you want to delete "${deletion.item?.name}"? This action cannot be undone.`}
      />

      {/* Create Datasource Dialog */}
      {appId && <CreateDatasourceDialog isOpen={createDialogOpen} onOpenChange={setCreateDialogOpen} appId={appId} />}
    </div>
  );
};

export default DatasourcesManagement;
