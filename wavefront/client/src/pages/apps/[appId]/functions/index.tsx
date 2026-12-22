import ListHeader from '@app/components/ListHeader';
import ListPagination from '@app/components/ListPagination';
import ResourceCard from '@app/components/ResourceCard';
import ResourceList, { ListViewToggle, ResourceListSkeleton } from '@app/components/ResourceList';
import { useListView } from '@app/lib/list-view';
import floConsoleService from '@app/api';
import BulkDownloadDialog from '@app/components/BulkDownloadDialog';
import BulkUploadDialog, { MAX_BULK_UPLOAD_FILES } from '@app/components/BulkUploadDialog';
import DeleteConfirmationDialog from '@app/components/DeleteConfirmationDialog';
import { EmptyStateCard } from '@app/components/EmptyCard';
import { ErrorBanner } from '@app/components/Banner';
import { Button } from '@wavefront/ui/button';
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@wavefront/ui/table';
import { useDeleteMessageProcessor, useGetMessageProcessors, useGetMessageProcessorsPage } from '@app/hooks';
import { getMessageProcessorsKey } from '@app/hooks/data/query-keys';
import { DEFAULT_PAGE_SIZE, clampPageOffset } from '@app/lib/pagination';
import { copyToClipboard } from '@app/utils/clipboard';
import { createZipBlob, downloadBlobFile, downloadTextFile, getYamlFilename } from '@app/utils/download';
import { useDashboardStore, useNotifyStore } from '@app/store';
import { MessageProcessorListItem } from '@app/types/message-processor';
import { useQueryClient } from '@tanstack/react-query';
import { Copy, Download, Trash2, Braces, Upload } from 'lucide-react';
import React, { useEffect, useState } from 'react';
import { useNavigate, useParams } from 'react-router';
import CreateFunctionDialog from './CreateFunctionDialog';
import { parseUploadedFunction } from './function-utils';
import PageBreadcrumb from '@app/components/PageBreadcrumb';
import { useDeleteConfirm } from '@app/hooks';

const formatCreatedAt = (value?: string) => {
  if (!value) return '—';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '—';
  return date.toLocaleString();
};

const FunctionsManagement: React.FC = () => {
  const { app: appId } = useParams<{ app: string }>();
  const navigate = useNavigate();
  const [view, setView] = useListView('functions');
  const queryClient = useQueryClient();
  const deleteMessageProcessor = useDeleteMessageProcessor(appId);
  const deletion = useDeleteConfirm<MessageProcessorListItem>((item) => deleteMessageProcessor.mutateAsync(item.id));
  const [searchTerm, setSearchTerm] = useState('');
  const [debouncedSearch, setDebouncedSearch] = useState('');
  const [pageSize, setPageSize] = useState<number>(DEFAULT_PAGE_SIZE);
  const [offset, setOffset] = useState(0);
  const [createDialogOpen, setCreateDialogOpen] = useState(false);
  const [bulkDownloadOpen, setBulkDownloadOpen] = useState(false);
  const [bulkUploadOpen, setBulkUploadOpen] = useState(false);
  const [downloadingId, setDownloadingId] = useState<string | null>(null);
  const [bulkError, setBulkError] = useState('');

  const { selectedApp } = useDashboardStore();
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
    data: processorsPage,
    isLoading: loading,
    isFetching,
  } = useGetMessageProcessorsPage(appId, {
    search: debouncedSearch || undefined,
    limit: pageSize,
    offset,
  });
  const processors = processorsPage?.processors ?? [];
  const total = processorsPage?.total ?? 0;

  const pageHasEverything = total <= processors.length && !debouncedSearch;
  // Uploads always need the full list: a missed duplicate could replace an existing item.
  const needsFullList = bulkUploadOpen || (bulkDownloadOpen && !pageHasEverything);
  const allProcessorsQuery = useGetMessageProcessors(appId, needsFullList);
  const fetchedAllProcessors = allProcessorsQuery.data ?? [];
  const allProcessors = pageHasEverything ? processors : fetchedAllProcessors;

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

  const handleCreateProcessor = () => {
    setCreateDialogOpen(true);
  };

  const handleProcessorClick = (processorId: string) => {
    navigate(`/apps/${appId}/functions/${processorId}`);
  };

  const handleCopyId = async (id: string) => {
    const copied = await copyToClipboard(id);
    if (copied) {
      notifySuccess('Copied ID to clipboard');
    } else {
      notifyError('Failed to copy ID');
    }
  };

  const fetchFunctionYaml = async (processor: MessageProcessorListItem) => {
    const response = await floConsoleService.messageProcessorService.getMessageProcessor(processor.id);
    const data = response.data?.data?.processor;
    if (!data?.yaml_content) return null;
    return {
      filename: getYamlFilename(processor.name),
      content: data.yaml_content,
    };
  };

  const handleFunctionDownload = async (processor: MessageProcessorListItem) => {
    setDownloadingId(processor.id);
    try {
      const file = await fetchFunctionYaml(processor);
      if (!file) {
        notifyError('Failed to download function');
        return;
      }
      downloadTextFile(file.filename, file.content);
    } catch {
      notifyError('Failed to download function');
    } finally {
      setDownloadingId(null);
    }
  };

  const handleFunctionDownloadMany = async (selected: MessageProcessorListItem[]) => {
    const files: { filename: string; content: string }[] = [];
    const failed: string[] = [];
    for (const processor of selected) {
      const filename = getYamlFilename(processor.name);
      try {
        const file = await fetchFunctionYaml(processor);
        if (file) files.push(file);
        else failed.push(filename);
      } catch {
        failed.push(filename);
      }
    }

    if (files.length === 0) {
      setBulkError(`Failed to download functions: ${failed.join(', ')}`);
      return;
    }

    downloadBlobFile('functions.zip', createZipBlob(files));
    setBulkError(failed.length > 0 ? `Failed to download: ${failed.join(', ')}` : '');
  };

  const handleFunctionUploadMany = async (files: { name: string; description?: string; content: string }[]) => {
    let created = 0;
    const failed: string[] = [];
    for (const file of files) {
      try {
        const response = await floConsoleService.messageProcessorService.createMessageProcessor({
          name: file.name,
          yaml_content: file.content,
          description: file.description,
        });
        if (response.data?.meta?.status === 'failure') {
          failed.push(file.name);
        } else {
          created += 1;
        }
      } catch {
        failed.push(file.name);
      }
    }

    queryClient.invalidateQueries({
      queryKey: getMessageProcessorsKey(appId || ''),
    });

    if (created > 0) {
      notifySuccess(`Created ${created} ${created === 1 ? 'function' : 'functions'}`);
      queryClient.invalidateQueries({ queryKey: getMessageProcessorsKey(appId || '') });
    }
    setBulkError(failed.length > 0 ? `Failed to create functions: ${failed.join(', ')}` : '');
  };

  return (
    <div className="flex h-full min-h-0 w-full flex-col overflow-hidden p-4 max-md:overflow-y-auto sm:p-8">
      <PageBreadcrumb className="shrink-0" items={[{ label: 'Functions', to: `/apps/${appId}/functions` }]} />

      <ListHeader
        extras={<ListViewToggle view={view} onChange={setView} />}
        title="Functions"
        count={total || undefined}
        subtitle={<>Manage and configure functions for {selectedApp?.app_name}</>}
        search={{ value: searchTerm, onChange: handleSearchChange, placeholder: 'Search functions' }}
        secondary={[
          {
            label: 'Download',
            icon: Download,
            onClick: () => setBulkDownloadOpen(true),
            disabled: loading || (total === 0 && !debouncedSearch),
          },
          { label: 'Upload', icon: Upload, onClick: () => setBulkUploadOpen(true) },
        ]}
        primary={{ label: 'Create function', onClick: handleCreateProcessor }}
      />

      {bulkError ? <ErrorBanner message={bulkError} onDismiss={() => setBulkError('')} /> : null}

      {loading ? (
        <ResourceListSkeleton view={view} />
      ) : processors.length === 0 ? (
        <div className="mt-10 flex justify-center">
          <EmptyStateCard
            title="No functions found"
            description="Get started by creating your first function"
            actionText="Create Function"
            onActionClick={handleCreateProcessor}
          />
        </div>
      ) : (
        <>
          <ResourceList
            view={view}
            cards={
              <>
                {processors.map((processor) => (
                  <ResourceCard
                    key={processor.id}
                    icon={Braces}
                    title={processor.name}
                    description={processor.description || undefined}
                    metadata={[
                      { label: 'Id', value: processor.id, isMono: true, isCopyable: true },
                      { label: 'Created', value: formatCreatedAt(processor.created_at) },
                    ]}
                    onClick={() => handleProcessorClick(processor.id)}
                    onDeleteClick={() => deletion.ask(processor)}
                    deleteTitle="Delete function"
                    extraActions={[
                      {
                        label: 'Download',
                        icon: Download,
                        disabled: downloadingId === processor.id,
                        onClick: () => void handleFunctionDownload(processor),
                      },
                    ]}
                  />
                ))}
              </>
            }
            table={
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead>Name</TableHead>
                    <TableHead>ID</TableHead>
                    <TableHead>Description</TableHead>
                    <TableHead>Created</TableHead>
                    <TableHead className="text-right">Actions</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {processors.map((processor) => (
                    <TableRow
                      key={processor.id}
                      className="cursor-pointer"
                      onClick={() => handleProcessorClick(processor.id)}
                    >
                      <TableCell className="max-w-[220px] truncate font-medium" title={processor.name}>
                        {processor.name}
                      </TableCell>
                      <TableCell className="max-w-[240px]" onClick={(e) => e.stopPropagation()}>
                        <div className="flex items-center gap-1">
                          <span className="truncate font-mono text-xs" title={processor.id}>
                            {processor.id}
                          </span>
                          <Button
                            variant="ghost"
                            size="sm"
                            title="Copy ID"
                            onClick={() => void handleCopyId(processor.id)}
                          >
                            <Copy className="h-3.5 w-3.5" />
                          </Button>
                        </div>
                      </TableCell>
                      <TableCell className="max-w-[280px] truncate text-sm" title={processor.description || ''}>
                        {processor.description || '—'}
                      </TableCell>
                      <TableCell className="text-sm whitespace-nowrap">
                        {formatCreatedAt(processor.created_at)}
                      </TableCell>
                      <TableCell className="text-right" onClick={(e) => e.stopPropagation()}>
                        <div className="flex items-center justify-end gap-2">
                          <Button
                            variant="ghost"
                            size="sm"
                            title="Download"
                            loading={downloadingId === processor.id}
                            onClick={() => void handleFunctionDownload(processor)}
                          >
                            <Download className="h-4 w-4" />
                          </Button>
                          <Button variant="ghost" size="sm" title="Delete" onClick={() => deletion.ask(processor)}>
                            <Trash2 className="h-4 w-4 text-red-600" />
                          </Button>
                        </div>
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            }
          />

          <ListPagination
            offset={offset}
            pageSize={pageSize}
            itemCount={processors.length}
            total={total}
            isFetching={isFetching}
            pageSizeLabel="Functions per page"
            onPageSizeChange={handlePageSizeChange}
            onOffsetChange={setOffset}
          />
        </>
      )}

      <DeleteConfirmationDialog
        {...deletion.dialogProps}
        title="Delete Function"
        message={`Are you sure you want to delete "${deletion.item?.name}"? This action cannot be undone.`}
      />

      {appId && <CreateFunctionDialog isOpen={createDialogOpen} onOpenChange={setCreateDialogOpen} appId={appId} />}

      <BulkDownloadDialog
        isOpen={bulkDownloadOpen}
        onOpenChange={setBulkDownloadOpen}
        title="Download Functions"
        description="Select functions to download. Each file is named after the function."
        emptyLabel="No functions available"
        items={allProcessors}
        getItemId={(processor) => processor.id}
        getItemLabel={(processor) => getYamlFilename(processor.name)}
        onDownload={handleFunctionDownloadMany}
      />
      <BulkUploadDialog
        isOpen={bulkUploadOpen}
        onOpenChange={setBulkUploadOpen}
        title="Upload Functions"
        description={`Upload up to ${MAX_BULK_UPLOAD_FILES} YAML files. The file name (without .yaml) is used as the function name. Only valid function YAML files are accepted. Files whose name already exists will be skipped.`}
        existingItems={allProcessorsQuery}
        parseFile={(filename, content, seen) => {
          const existingNames = new Set(fetchedAllProcessors.map((processor) => processor.name.trim().toLowerCase()));
          const parsed = parseUploadedFunction(filename, content, existingNames, seen);
          return { ...parsed, label: parsed.name };
        }}
        onUpload={(files) =>
          handleFunctionUploadMany(files.map(({ name, description, content }) => ({ name, description, content })))
        }
      />
    </div>
  );
};

export default FunctionsManagement;
