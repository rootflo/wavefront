import { itemPath, rowKey } from '@app/lib/namespace';
import ListHeader from '@app/components/ListHeader';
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
import { useDeleteMessageProcessor, useGetMessageProcessors } from '@app/hooks';
import { getMessageProcessorsKey } from '@app/hooks/data/query-keys';
import { copyToClipboard } from '@app/utils/clipboard';
import { createZipBlob, downloadBlobFile, downloadTextFile, getYamlFilename } from '@app/utils/download';
import { useDashboardStore, useNotifyStore } from '@app/store';
import { MessageProcessorListItem } from '@app/types/message-processor';
import { useQueryClient } from '@tanstack/react-query';
import { Copy, Download, Trash2, Braces, Upload } from 'lucide-react';
import React, { useMemo, useState } from 'react';
import { useNavigate, useParams } from 'react-router';
import CreateFunctionDialog from './CreateFunctionDialog';
import { parseUploadedFunction } from './function-utils';
import PageBreadcrumb from '@app/components/PageBreadcrumb';
import { useDeleteConfirm, useNamespace } from '@app/hooks';
import { matchesSearch } from '@app/utils/search';

const formatCreatedAt = (value?: string) => {
  if (!value) return '—';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '—';
  return date.toLocaleString();
};

const FunctionsManagement: React.FC = () => {
  const { app: appId } = useParams<{ app: string }>();
  const { inNamespace, showsAll } = useNamespace();
  const navigate = useNavigate();
  const [view, setView] = useListView('functions');
  const queryClient = useQueryClient();
  const deleteMessageProcessor = useDeleteMessageProcessor(appId);
  const deletion = useDeleteConfirm<MessageProcessorListItem>((item) =>
    deleteMessageProcessor.mutateAsync({ processorId: item.id, namespace: item.namespace })
  );
  const [searchTerm, setSearchTerm] = useState('');
  const [createDialogOpen, setCreateDialogOpen] = useState(false);
  const [bulkDownloadOpen, setBulkDownloadOpen] = useState(false);
  const [bulkUploadOpen, setBulkUploadOpen] = useState(false);
  const [downloadingId, setDownloadingId] = useState<string | null>(null);
  const [bulkError, setBulkError] = useState('');

  const { selectedApp } = useDashboardStore();
  const { notifySuccess, notifyError } = useNotifyStore();

  const { data: processors = [], isLoading: loading } = useGetMessageProcessors(appId);

  const filteredProcessors = useMemo(() => {
    const filtered = processors.filter((processor) =>
      matchesSearch(searchTerm, processor.name, processor.id, processor.description)
    );

    return [...filtered].sort((a, b) => a.name.localeCompare(b.name, undefined, { sensitivity: 'base' }));
  }, [processors, searchTerm]);

  const handleCreateProcessor = inNamespace(() => {
    setCreateDialogOpen(true);
  });

  const handleProcessorClick = (processor: MessageProcessorListItem) => {
    navigate(itemPath(`/apps/${appId}/functions/${processor.id}`, processor.namespace));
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
    const service = floConsoleService.in(processor.namespace).messageProcessorService;
    const response = await service.getMessageProcessor(processor.id);
    const data = response.data?.data?.processor;
    if (!data?.yaml_content) return null;
    return {
      filename: getYamlFilename(processor.name),
      content: data.yaml_content,
    };
  };

  const handleFunctionDownload = async (processor: MessageProcessorListItem) => {
    setDownloadingId(rowKey(processor));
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
        count={filteredProcessors.length || undefined}
        subtitle={<>Manage and configure functions for {selectedApp?.app_name}</>}
        search={{ value: searchTerm, onChange: setSearchTerm, placeholder: 'Search functions' }}
        secondary={[
          {
            label: 'Download',
            icon: Download,
            onClick: () => setBulkDownloadOpen(true),
            disabled: processors.length === 0,
          },
          { label: 'Upload', icon: Upload, onClick: inNamespace(() => setBulkUploadOpen(true)) },
        ]}
        primary={{ label: 'Create function', onClick: handleCreateProcessor }}
      />

      {bulkError ? <ErrorBanner message={bulkError} onDismiss={() => setBulkError('')} /> : null}

      {loading ? (
        <ResourceListSkeleton view={view} />
      ) : filteredProcessors.length === 0 ? (
        <div className="mt-10 flex justify-center">
          <EmptyStateCard
            title="No functions found"
            description="Get started by creating your first function"
            actionText="Create Function"
            onActionClick={handleCreateProcessor}
          />
        </div>
      ) : (
        <ResourceList
          view={view}
          cards={
            <>
              {filteredProcessors.map((processor) => (
                <ResourceCard
                  key={rowKey(processor)}
                  icon={Braces}
                  title={processor.name}
                  description={processor.description || undefined}
                  namespace={processor.namespace}
                  metadata={[
                    { label: 'Id', value: processor.id, isMono: true, isCopyable: true },
                    { label: 'Created', value: formatCreatedAt(processor.created_at) },
                  ]}
                  onClick={() => handleProcessorClick(processor)}
                  onDeleteClick={() => deletion.ask(processor)}
                  deleteTitle="Delete function"
                  extraActions={[
                    {
                      label: 'Download',
                      icon: Download,
                      disabled: downloadingId === rowKey(processor),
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
                  {showsAll && <TableHead>Namespace</TableHead>}
                  <TableHead>ID</TableHead>
                  <TableHead>Description</TableHead>
                  <TableHead>Created</TableHead>
                  <TableHead className="text-right">Actions</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {filteredProcessors.map((processor) => (
                  <TableRow
                    key={rowKey(processor)}
                    className="cursor-pointer"
                    onClick={() => handleProcessorClick(processor)}
                  >
                    <TableCell className="max-w-[220px] truncate font-medium" title={processor.name}>
                      {processor.name}
                    </TableCell>
                    {showsAll && <TableCell>{processor.namespace}</TableCell>}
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
                    <TableCell className="text-sm whitespace-nowrap">{formatCreatedAt(processor.created_at)}</TableCell>
                    <TableCell className="text-right" onClick={(e) => e.stopPropagation()}>
                      <div className="flex items-center justify-end gap-2">
                        <Button
                          variant="ghost"
                          size="sm"
                          title="Download"
                          loading={downloadingId === rowKey(processor)}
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
        items={processors}
        getItemId={rowKey}
        getItemLabel={(processor) => getYamlFilename(processor.name)}
        onDownload={handleFunctionDownloadMany}
      />
      <BulkUploadDialog
        isOpen={bulkUploadOpen}
        onOpenChange={setBulkUploadOpen}
        title="Upload Functions"
        description={`Upload up to ${MAX_BULK_UPLOAD_FILES} YAML files. The file name (without .yaml) is used as the function name. Only valid function YAML files are accepted. Files whose name already exists will be skipped.`}
        parseFile={(filename, content, seen) => {
          const existingNames = new Set(processors.map((processor) => processor.name.trim().toLowerCase()));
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
