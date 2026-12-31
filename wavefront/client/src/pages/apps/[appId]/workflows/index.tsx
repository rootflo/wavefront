import ListHeader, { FilterSelect } from '@app/components/ListHeader';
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
import ListPagination from '@app/components/ListPagination';
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@wavefront/ui/table';
import { useDeleteWorkflow, useGetNamespaces, useGetWorkflows, useGetWorkflowsPage } from '@app/hooks';
import { getWorkflowsKey } from '@app/hooks/data/query-keys';
import { copyToClipboard } from '@app/utils/clipboard';
import { createZipBlob, downloadBlobFile, downloadTextFile, getYamlFilename } from '@app/utils/download';
import { useNotifyStore } from '@app/store';
import { WorkflowListItem } from '@app/types/workflow';
import { useQueryClient } from '@tanstack/react-query';
import { Copy, Download, Trash2, Workflow, Upload } from 'lucide-react';
import React, { useCallback, useEffect, useState } from 'react';
import { useNavigate, useParams } from 'react-router';
import { useWorkflowUpdatedListener } from './useWorkflowDraftSave';
import { DEFAULT_WORKFLOW_PAGE_SIZE, clampWorkflowOffset, parseUploadedWorkflow } from './workflow-utils';
import { useDeleteConfirm } from '@app/hooks';

const formatCreatedAt = (value?: string) => {
  if (!value) return '—';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return '—';
  return date.toLocaleString();
};

const ALL_NAMESPACES = '__all__';

const WorkflowManagement: React.FC = () => {
  const { app: appId } = useParams<{ app: string }>();
  const navigate = useNavigate();
  const [view, setView] = useListView('workflows');
  const queryClient = useQueryClient();
  const deleteWorkflow = useDeleteWorkflow(appId);
  const deletion = useDeleteConfirm<WorkflowListItem>((item) => deleteWorkflow.mutateAsync(item.id));
  const { notifySuccess, notifyError } = useNotifyStore();
  const [searchTerm, setSearchTerm] = useState('');
  const [debouncedSearch, setDebouncedSearch] = useState('');
  const [namespace, setNamespace] = useState('');
  const [pageSize, setPageSize] = useState<number>(DEFAULT_WORKFLOW_PAGE_SIZE);
  const [offset, setOffset] = useState(0);
  const [bulkDownloadOpen, setBulkDownloadOpen] = useState(false);
  const [bulkUploadOpen, setBulkUploadOpen] = useState(false);
  const [downloadingId, setDownloadingId] = useState<string | null>(null);
  const [bulkError, setBulkError] = useState('');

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
    data: workflowsPage,
    isLoading: loading,
    isFetching,
  } = useGetWorkflowsPage(appId, {
    namespace: namespace || undefined,
    search: debouncedSearch || undefined,
    limit: pageSize,
    offset,
  });
  const workflows = workflowsPage?.workflows ?? [];
  const total = workflowsPage?.total ?? 0;

  const pageHasEverything = total <= workflows.length && !debouncedSearch;
  // Uploads always need the full list: a missed duplicate could replace an existing item.
  const needsFullList = bulkUploadOpen || (bulkDownloadOpen && !pageHasEverything);
  const allWorkflowsQuery = useGetWorkflows(appId, namespace || undefined, needsFullList);
  const fetchedAllWorkflows = allWorkflowsQuery.data ?? [];
  const allWorkflows = pageHasEverything ? workflows : fetchedAllWorkflows;

  const { data: namespaces = [] } = useGetNamespaces(appId);

  useEffect(() => {
    if (isFetching || total <= 0 || offset < total) return;
    const clamped = clampWorkflowOffset(offset, total, pageSize);
    if (clamped !== offset) {
      setOffset(clamped);
    }
  }, [isFetching, total, offset, pageSize]);

  const handleSearchChange = (value: string) => {
    setSearchTerm(value);
    setOffset(0);
  };

  const handleNamespaceChange = (value: string) => {
    setNamespace(value === ALL_NAMESPACES ? '' : value);
    setOffset(0);
  };

  const handlePageSizeChange = (nextSize: number) => {
    setPageSize(nextSize);
    setOffset(0);
  };

  const handleCopyId = async (id: string) => {
    const copied = await copyToClipboard(id);
    if (copied) {
      notifySuccess('Copied ID to clipboard');
    } else {
      notifyError('Failed to copy ID');
    }
  };

  const fetchWorkflowYaml = async (workflow: WorkflowListItem) => {
    const response = await floConsoleService.workflowService.getWorkflow(workflow.id);
    const data = response.data?.data?.data;
    if (!data?.yaml_content) return null;
    return {
      filename: getYamlFilename(workflow.name),
      content: data.yaml_content,
    };
  };

  const handleWorkflowDownload = async (workflow: WorkflowListItem) => {
    setDownloadingId(workflow.id);
    try {
      const file = await fetchWorkflowYaml(workflow);
      if (!file) {
        notifyError('Failed to download workflow');
        return;
      }
      downloadTextFile(file.filename, file.content);
    } catch {
      notifyError('Failed to download workflow');
    } finally {
      setDownloadingId(null);
    }
  };

  const handleWorkflowDownloadMany = async (selected: WorkflowListItem[]) => {
    const files: { filename: string; content: string }[] = [];
    const failed: string[] = [];
    for (const workflow of selected) {
      const filename = getYamlFilename(workflow.name);
      try {
        const file = await fetchWorkflowYaml(workflow);
        if (file) files.push(file);
        else failed.push(filename);
      } catch {
        failed.push(filename);
      }
    }

    if (files.length === 0) {
      setBulkError(`Failed to download workflows: ${failed.join(', ')}`);
      return;
    }

    downloadBlobFile('workflows.zip', createZipBlob(files));
    setBulkError(failed.length > 0 ? `Failed to download: ${failed.join(', ')}` : '');
  };

  const handleWorkflowUploadMany = async (files: { name: string; content: string }[]) => {
    let created = 0;
    const failed: string[] = [];
    const uploadNamespace = namespace || 'default';
    for (const file of files) {
      try {
        const response = await floConsoleService.workflowService.createWorkflow(
          file.name,
          file.content,
          uploadNamespace
        );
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
      queryKey: getWorkflowsKey(appId || ''),
    });

    if (created > 0) {
      notifySuccess(`Created ${created} ${created === 1 ? 'workflow' : 'workflows'}`);
    }
    setBulkError(failed.length > 0 ? `Failed to create workflows: ${failed.join(', ')}` : '');
  };

  // Workflows are created in a separate editor tab; refresh the list when one is created or saved there
  useWorkflowUpdatedListener(
    useCallback(() => {
      queryClient.invalidateQueries({ queryKey: getWorkflowsKey(appId || '', namespace || undefined) });
    }, [queryClient, appId, namespace])
  );

  const handleCreateWorkflow = () => {
    window.open(`/apps/${appId}/workflows/new`, '_blank', 'noopener');
  };

  return (
    <div className="flex h-full min-h-0 w-full flex-col overflow-hidden max-md:overflow-y-auto">
      <ListHeader
        extras={<ListViewToggle view={view} onChange={setView} />}
        search={{ value: searchTerm, onChange: handleSearchChange, placeholder: 'Search workflows' }}
        filters={
          <FilterSelect
            label="Namespace"
            value={namespace || ALL_NAMESPACES}
            onValueChange={handleNamespaceChange}
            allValue={ALL_NAMESPACES}
            options={[
              { value: ALL_NAMESPACES, label: 'All namespaces' },
              ...namespaces.map((ns) => ({ value: ns.name, label: ns.name })),
            ]}
          />
        }
        secondary={[
          {
            label: 'Download',
            icon: Download,
            onClick: () => setBulkDownloadOpen(true),
            disabled: loading || (total === 0 && !debouncedSearch),
          },
          { label: 'Upload', icon: Upload, onClick: () => setBulkUploadOpen(true) },
        ]}
        primary={{ label: 'Create workflow', onClick: handleCreateWorkflow }}
        className="md:justify-end"
      />

      {bulkError ? <ErrorBanner message={bulkError} onDismiss={() => setBulkError('')} /> : null}

      {loading ? (
        <ResourceListSkeleton view={view} />
      ) : workflows.length === 0 ? (
        <div className="mt-10 flex justify-center">
          <EmptyStateCard
            title="No workflows found"
            description="Get started by creating your first workflow"
            actionText="Create Workflow"
            onActionClick={handleCreateWorkflow}
          />
        </div>
      ) : (
        <>
          <ResourceList
            view={view}
            cards={
              <>
                {workflows.map((workflow) => (
                  <ResourceCard
                    key={workflow.id}
                    icon={Workflow}
                    title={workflow.name}
                    metadata={[
                      { label: 'Id', value: workflow.id, isMono: true, isCopyable: true },
                      ...(workflow.namespace ? [{ label: 'Namespace', value: workflow.namespace }] : []),
                      ...(workflow.current_version !== undefined
                        ? [{ label: 'Version', value: `v${workflow.current_version}` }]
                        : []),
                      { label: 'Created', value: formatCreatedAt(workflow.created_at) },
                    ]}
                    onClick={() => navigate(`/apps/${appId}/workflows/${workflow.id}`)}
                    onDeleteClick={() => deletion.ask(workflow)}
                    deleteTitle="Delete workflow"
                    extraActions={[
                      {
                        label: 'Download',
                        icon: Download,
                        disabled: downloadingId === workflow.id,
                        onClick: () => void handleWorkflowDownload(workflow),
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
                    <TableHead>Namespace</TableHead>
                    <TableHead>Version</TableHead>
                    <TableHead>Created</TableHead>
                    <TableHead className="text-right">Actions</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {workflows.map((workflow) => (
                    <TableRow
                      key={workflow.id}
                      className="cursor-pointer"
                      onClick={() => navigate(`/apps/${appId}/workflows/${workflow.id}`)}
                    >
                      <TableCell className="max-w-[220px] truncate font-medium" title={workflow.name}>
                        {workflow.name}
                      </TableCell>
                      <TableCell className="max-w-[240px]" onClick={(e) => e.stopPropagation()}>
                        <div className="flex items-center gap-1">
                          <span className="truncate font-mono text-xs" title={workflow.id}>
                            {workflow.id}
                          </span>
                          <Button
                            variant="ghost"
                            size="sm"
                            title="Copy ID"
                            onClick={() => void handleCopyId(workflow.id)}
                          >
                            <Copy className="h-3.5 w-3.5" />
                          </Button>
                        </div>
                      </TableCell>
                      <TableCell className="frost-text-muted">{workflow.namespace || '—'}</TableCell>
                      <TableCell className="frost-text-muted">
                        {workflow.current_version !== undefined ? `v${workflow.current_version}` : '—'}
                      </TableCell>
                      <TableCell className="text-sm whitespace-nowrap">
                        {formatCreatedAt(workflow.created_at)}
                      </TableCell>
                      <TableCell className="text-right" onClick={(e) => e.stopPropagation()}>
                        <div className="flex items-center justify-end gap-2">
                          <Button
                            variant="ghost"
                            size="sm"
                            title="Download"
                            loading={downloadingId === workflow.id}
                            onClick={() => void handleWorkflowDownload(workflow)}
                          >
                            <Download className="h-4 w-4" />
                          </Button>
                          <Button variant="ghost" size="sm" title="Delete" onClick={() => deletion.ask(workflow)}>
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
            itemCount={workflows.length}
            total={total}
            isFetching={isFetching}
            pageSizeLabel="Workflows per page"
            onPageSizeChange={handlePageSizeChange}
            onOffsetChange={setOffset}
          />
        </>
      )}

      <DeleteConfirmationDialog
        {...deletion.dialogProps}
        title="Delete Workflow"
        message={`Are you sure you want to delete "${deletion.item?.name}"? This action cannot be undone.`}
      />

      <BulkDownloadDialog
        isOpen={bulkDownloadOpen}
        onOpenChange={setBulkDownloadOpen}
        title="Download Workflows"
        description="Select workflows to download. Each file is named after the workflow."
        emptyLabel="No workflows available"
        items={allWorkflows}
        getItemId={(workflow) => workflow.id}
        getItemLabel={(workflow) => getYamlFilename(workflow.name)}
        onDownload={handleWorkflowDownloadMany}
      />
      <BulkUploadDialog
        isOpen={bulkUploadOpen}
        onOpenChange={setBulkUploadOpen}
        title="Upload Workflows"
        description={`Upload up to ${MAX_BULK_UPLOAD_FILES} YAML files. The file name (without .yaml) is used as the workflow name. Only valid workflow YAML files are accepted. Files whose name already exists will be skipped.`}
        existingItems={allWorkflowsQuery}
        parseFile={(filename, content, seen) => {
          const existingNames = new Set(
            fetchedAllWorkflows.flatMap((workflow) => [
              workflow.name.trim().toLowerCase(),
              workflow.id.trim().toLowerCase(),
            ])
          );
          const parsed = parseUploadedWorkflow(filename, content, existingNames, seen);
          return { ...parsed, label: parsed.name };
        }}
        onUpload={(files) => handleWorkflowUploadMany(files.map(({ name, content }) => ({ name, content })))}
      />
    </div>
  );
};

export default WorkflowManagement;
