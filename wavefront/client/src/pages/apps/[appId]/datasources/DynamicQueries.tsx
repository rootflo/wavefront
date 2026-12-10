import ListHeader from '@app/components/ListHeader';
import { ResourceListSkeleton } from '@app/components/ResourceList';
import BulkDownloadDialog from '@app/components/BulkDownloadDialog';
import BulkUploadDialog, { MAX_BULK_UPLOAD_FILES } from '@app/components/BulkUploadDialog';
import { EmptyStateCard } from '@app/components/EmptyCard';
import { ErrorBanner } from '@app/components/Banner';
import { Button } from '@app/components/ui/button';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@app/components/ui/select';
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@app/components/ui/table';
import { copyToClipboard } from '@app/utils/clipboard';
import { useNotifyStore } from '@app/store';
import { DynamicQuery } from '@app/types/datasource';
import { Copy, Download, Pencil, Trash2, Upload } from 'lucide-react';
import { useMemo, useState } from 'react';
import { getDynamicQueryIdFromFileName, parseUploadedDynamicQuery } from './dynamic-query-utils';

type QueryCrudAction = 'view' | 'edit' | 'create' | 'delete' | 'execute';

const PAGE_SIZES = [10, 25, 50];

const DynamicQueries = ({
  dynamicQueries,
  isLoading = false,
  onCreate,
  onDownload,
  onDownloadMany,
  onUploadMany,
  setQueryCrud,
  setSelectedQuery,
}: {
  dynamicQueries: DynamicQuery[];
  isLoading?: boolean;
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
  const [downloadingFile, setDownloadingFile] = useState<string | null>(null);
  const [bulkDownloadOpen, setBulkDownloadOpen] = useState(false);
  const [bulkUploadOpen, setBulkUploadOpen] = useState(false);
  const [bulkError, setBulkError] = useState('');
  const [pageSize, setPageSize] = useState(PAGE_SIZES[0]);
  const [page, setPage] = useState(0);
  const { notifySuccess, notifyError } = useNotifyStore();

  const filteredQueries = useMemo(() => {
    const term = searchTerm.trim().toLowerCase();
    if (!term) return dynamicQueries;
    return dynamicQueries.filter((query) => {
      const id = getDynamicQueryIdFromFileName(query.file).toLowerCase();
      return query.version.toLowerCase().includes(term) || query.file.toLowerCase().includes(term) || id.includes(term);
    });
  }, [dynamicQueries, searchTerm]);

  // Paged here, not by the API: search and the bulk dialogs need every query.
  const pageCount = Math.max(1, Math.ceil(filteredQueries.length / pageSize));
  // Clamped so deleting the last query on the last page doesn't leave an empty page.
  const currentPage = Math.min(page, pageCount - 1);
  const firstShown = currentPage * pageSize;
  const pageQueries = filteredQueries.slice(firstShown, firstShown + pageSize);

  const handleSearchChange = (value: string) => {
    setSearchTerm(value);
    setPage(0);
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
            disabled: dynamicQueries.length === 0,
          },
          { label: 'Upload', icon: Upload, onClick: () => setBulkUploadOpen(true) },
        ]}
        primary={{ label: 'Create dynamic query', onClick: onCreate }}
      />

      {bulkError ? <ErrorBanner message={bulkError} onDismiss={() => setBulkError('')} /> : null}

      {isLoading ? (
        <ResourceListSkeleton view="table" />
      ) : filteredQueries.length === 0 ? (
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
                {pageQueries.map((query) => {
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

          <div className="frost-text-muted flex shrink-0 flex-wrap items-center justify-between gap-3 pt-3 text-sm">
            <span className="tabular-nums">
              {firstShown + 1}–{firstShown + pageQueries.length} of {filteredQueries.length}
            </span>
            <div className="flex items-center gap-2">
              <Select
                value={String(pageSize)}
                onValueChange={(value) => {
                  setPageSize(Number(value));
                  setPage(0);
                }}
              >
                <SelectTrigger className="h-8 w-auto gap-1.5 text-xs">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {PAGE_SIZES.map((size) => (
                    <SelectItem key={size} value={String(size)}>
                      {size} per page
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <Button variant="outline" size="sm" disabled={currentPage === 0} onClick={() => setPage(currentPage - 1)}>
                Previous
              </Button>
              <Button
                variant="outline"
                size="sm"
                disabled={currentPage >= pageCount - 1}
                onClick={() => setPage(currentPage + 1)}
              >
                Next
              </Button>
            </div>
          </div>
        </>
      )}

      <BulkDownloadDialog
        isOpen={bulkDownloadOpen}
        onOpenChange={setBulkDownloadOpen}
        title="Download Dynamic Queries"
        description="Select the YAML files you want to download."
        emptyLabel="No dynamic queries available"
        items={dynamicQueries}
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
        parseFile={(filename, content, seen) => {
          const existingIds = new Set(dynamicQueries.map((query) => getDynamicQueryIdFromFileName(query.file)));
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
