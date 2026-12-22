import ListHeader from '@app/components/ListHeader';
import ListPagination from '@app/components/ListPagination';
import { ResourceListSkeleton } from '@app/components/ResourceList';
import BulkDownloadDialog from '@app/components/BulkDownloadDialog';
import BulkUploadDialog, { MAX_BULK_UPLOAD_FILES } from '@app/components/BulkUploadDialog';
import { EmptyStateCard } from '@app/components/EmptyCard';
import { ErrorBanner } from '@app/components/Banner';
import { Button } from '@wavefront/ui/button';
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@wavefront/ui/table';
import { useGetAllDynamicQueries, useGetDynamicQueriesPage } from '@app/hooks';
import { DEFAULT_PAGE_SIZE, clampPageOffset } from '@app/lib/pagination';
import { copyToClipboard } from '@app/utils/clipboard';
import { useNotifyStore } from '@app/store';
import { DynamicQuery } from '@app/types/datasource';
import { Copy, Download, Pencil, Trash2, Upload } from 'lucide-react';
import { useEffect, useState } from 'react';
import { getDynamicQueryIdFromFileName, parseUploadedDynamicQuery } from './dynamic-query-utils';

type QueryCrudAction = 'view' | 'edit' | 'create' | 'delete' | 'execute';

const DynamicQueries = ({
  appId,
  datasourceId,
  onCreate,
  onDownload,
  onDownloadMany,
  onUploadMany,
  setQueryCrud,
  setSelectedQuery,
}: {
  appId?: string;
  datasourceId?: string;
  onCreate: () => void;
  onDownload: (query: DynamicQuery) => Promise<void>;
  onDownloadMany: (queries: DynamicQuery[]) => Promise<string>;
  onUploadMany: (files: { name: string; id: string; content: string }[]) => Promise<string>;
  setQueryCrud: React.Dispatch<
    React.SetStateAction<{ view: boolean; edit: boolean; create: boolean; delete: boolean; execute: boolean }>
  >;
  setSelectedQuery: React.Dispatch<React.SetStateAction<string | null>>;
}) => {
  const [searchTerm, setSearchTerm] = useState('');
  const [debouncedSearch, setDebouncedSearch] = useState('');
  const [pageSize, setPageSize] = useState<number>(DEFAULT_PAGE_SIZE);
  const [offset, setOffset] = useState(0);
  const [downloadingFile, setDownloadingFile] = useState<string | null>(null);
  const [bulkDownloadOpen, setBulkDownloadOpen] = useState(false);
  const [bulkUploadOpen, setBulkUploadOpen] = useState(false);
  const [bulkError, setBulkError] = useState('');
  const { notifySuccess, notifyError } = useNotifyStore();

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
    data: dynamicQueriesPage,
    isLoading,
    isFetching,
  } = useGetDynamicQueriesPage(appId, datasourceId, {
    search: debouncedSearch || undefined,
    limit: pageSize,
    offset,
  });
  const dynamicQueries = dynamicQueriesPage?.yamls ?? [];
  const total = dynamicQueriesPage?.total ?? 0;

  const pageHasEverything = total <= dynamicQueries.length && !debouncedSearch;
  // Uploads always need the full list: a missed duplicate could replace an existing item.
  const needsFullList = bulkUploadOpen || (bulkDownloadOpen && !pageHasEverything);
  const allQueriesQuery = useGetAllDynamicQueries(appId, datasourceId, needsFullList);
  const fetchedAllQueries = allQueriesQuery.data ?? [];
  const allQueries = pageHasEverything ? dynamicQueries : fetchedAllQueries;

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

  const setOnly = (key: QueryCrudAction, filePath: string) => {
    setQueryCrud({
      view: false,
      edit: false,
      create: false,
      delete: false,
      execute: false,
      [key]: true,
    });
    setSelectedQuery(filePath);
  };

  const handleCopyId = async (id: string) => {
    const copied = await copyToClipboard(id);
    if (copied) {
      notifySuccess('Copied ID to clipboard');
    } else {
      notifyError('Failed to copy ID');
    }
  };

  const handleDownload = async (query: DynamicQuery) => {
    setDownloadingFile(query.file);
    try {
      await onDownload(query);
    } finally {
      setDownloadingFile(null);
    }
  };

  return (
    <div className="flex h-full min-h-0 flex-col overflow-hidden max-md:overflow-y-auto">
      <ListHeader
        className="md:justify-end"
        search={{ value: searchTerm, onChange: handleSearchChange, placeholder: 'Search queries' }}
        secondary={[
          {
            label: 'Download',
            icon: Download,
            onClick: () => setBulkDownloadOpen(true),
            disabled: isLoading || (total === 0 && !debouncedSearch),
          },
          { label: 'Upload', icon: Upload, onClick: () => setBulkUploadOpen(true) },
        ]}
        primary={{ label: 'Create dynamic query', onClick: onCreate }}
      />

      {bulkError ? <ErrorBanner message={bulkError} onDismiss={() => setBulkError('')} /> : null}

      {isLoading ? (
        <ResourceListSkeleton view="table" />
      ) : dynamicQueries.length === 0 ? (
        <div className="mt-10 flex justify-center">
          <EmptyStateCard
            title="No dynamic queries"
            description="Create a dynamic query to run YAML-defined queries against this datasource"
            actionText="Create Dynamic Query"
            onActionClick={onCreate}
          />
        </div>
      ) : (
        <>
          <div className="frost-table-panel ring-frost-border min-h-0 flex-1 overflow-auto rounded-xl border ring-1 max-md:flex-none">
            <Table cards>
              <TableHeader>
                <TableRow>
                  <TableHead>Version</TableHead>
                  <TableHead>ID</TableHead>
                  <TableHead>File</TableHead>
                  <TableHead className="text-right">Actions</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {dynamicQueries.map((query) => {
                  const queryId = getDynamicQueryIdFromFileName(query.file);
                  return (
                    <TableRow
                      key={query.full_path}
                      className="cursor-pointer"
                      onClick={() => setOnly('view', query.file)}
                    >
                      <TableCell className="whitespace-nowrap">{query.version}</TableCell>
                      <TableCell className="max-w-[240px]" onClick={(e) => e.stopPropagation()}>
                        <div className="flex items-center gap-1">
                          <span className="truncate font-mono text-xs" title={queryId}>
                            {queryId}
                          </span>
                          <Button variant="ghost" size="sm" title="Copy ID" onClick={() => void handleCopyId(queryId)}>
                            <Copy className="h-3.5 w-3.5" />
                          </Button>
                        </div>
                      </TableCell>
                      <TableCell className="max-w-[360px] truncate" title={query.file}>
                        {query.file}
                      </TableCell>
                      <TableCell className="text-right" onClick={(e) => e.stopPropagation()}>
                        <div className="flex items-center justify-end gap-2">
                          <Button variant="outline" size="sm" onClick={() => setOnly('execute', query.file)}>
                            Execute
                          </Button>
                          <Button
                            variant="ghost"
                            size="sm"
                            title="Download"
                            loading={downloadingFile === query.file}
                            onClick={() => void handleDownload(query)}
                          >
                            <Download className="h-4 w-4" />
                          </Button>
                          <Button variant="ghost" size="sm" title="Edit" onClick={() => setOnly('edit', query.file)}>
                            <Pencil className="h-4 w-4" />
                          </Button>
                          <Button
                            variant="ghost"
                            size="sm"
                            title="Delete"
                            onClick={() => setOnly('delete', query.file)}
                          >
                            <Trash2 className="h-4 w-4 text-red-600" />
                          </Button>
                        </div>
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          </div>

          <ListPagination
            offset={offset}
            pageSize={pageSize}
            itemCount={dynamicQueries.length}
            total={total}
            isFetching={isFetching}
            pageSizeLabel="Dynamic queries per page"
            onPageSizeChange={handlePageSizeChange}
            onOffsetChange={setOffset}
          />
        </>
      )}

      <BulkDownloadDialog
        isOpen={bulkDownloadOpen}
        onOpenChange={setBulkDownloadOpen}
        title="Download Dynamic Queries"
        description="Select the YAML files you want to download."
        emptyLabel="No dynamic queries available"
        items={allQueries}
        getItemId={(query) => query.full_path}
        getItemLabel={(query) => query.file}
        onDownload={async (queries) => {
          setBulkError(await onDownloadMany(queries));
        }}
      />
      <BulkUploadDialog
        isOpen={bulkUploadOpen}
        onOpenChange={setBulkUploadOpen}
        title="Upload Dynamic Queries"
        description={`Upload up to ${MAX_BULK_UPLOAD_FILES} YAML files. Files whose id already exists will be skipped.`}
        existingItems={allQueriesQuery}
        parseFile={(filename, content, seen) => {
          const existingIds = new Set(fetchedAllQueries.map((query) => getDynamicQueryIdFromFileName(query.file)));
          const parsed = parseUploadedDynamicQuery(filename, content, existingIds, seen);
          return { ...parsed, label: parsed.id };
        }}
        onUpload={async (files) => {
          const uploaded = files.map(({ filename, id, content }) => ({ name: filename, id, content }));
          setBulkError(await onUploadMany(uploaded));
        }}
      />
    </div>
  );
};

export default DynamicQueries;
