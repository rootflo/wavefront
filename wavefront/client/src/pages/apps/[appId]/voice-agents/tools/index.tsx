import { rowKey } from '@app/lib/namespace';
import ListHeader from '@app/components/ListHeader';
import { toneClass } from '@app/lib/tones';
import ResourceCard from '@app/components/ResourceCard';
import ResourceList, { ListViewToggle, ResourceListSkeleton } from '@app/components/ResourceList';
import { useListView } from '@app/lib/list-view';
import DeleteConfirmationDialog from '@app/components/DeleteConfirmationDialog';
import { EmptyStateCard } from '@app/components/EmptyCard';
import { Button } from '@wavefront/ui/button';
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@wavefront/ui/table';
import { Badge } from '@wavefront/ui/badge';
import { useDeleteTool, useGetVoiceAgentTools } from '@app/hooks';
import { extractErrorMessage } from '@app/lib/errors';
import { VoiceAgentTool } from '@app/types/tool';
import { Pencil, Trash2, Wrench } from 'lucide-react';
import React, { useState } from 'react';
import { useParams } from 'react-router';
import ToolFormDialog from './ToolFormDialog';
import { useDeleteConfirm, useNamespace } from '@app/hooks';
import { matchesSearch } from '@app/utils/search';

const ToolsPage: React.FC = () => {
  const { app } = useParams<{ app: string }>();
  const { inNamespace, showsAll } = useNamespace();
  const [view, setView] = useListView('voice-agent-tools');
  const deleteTool = useDeleteTool(app);
  const deletion = useDeleteConfirm<VoiceAgentTool>((item) =>
    deleteTool.mutateAsync({ toolId: item.id, namespace: item.namespace })
  );

  const [searchQuery, setSearchQuery] = useState('');
  const [createDialogOpen, setCreateDialogOpen] = useState(false);
  const [editItem, setEditItem] = useState<VoiceAgentTool | null>(null);

  // Fetch tools
  const { data: tools = [], isLoading: toolsLoading, isError, error, refetch } = useGetVoiceAgentTools(app);

  const handleEditClick = (e: React.MouseEvent, tool: VoiceAgentTool) => {
    e.stopPropagation();
    setEditItem(tool);
  };

  const handleCreateTool = inNamespace(() => {
    setCreateDialogOpen(true);
  });

  const filteredTools = tools.filter((tool) =>
    matchesSearch(searchQuery, tool.name, tool.display_name, tool.description, tool.tool_type)
  );

  const getToolTypeColor = (type: string) => {
    if (type === 'api') return toneClass.info;
    if (type === 'app') return toneClass.emerald;
    return toneClass.violet;
  };

  const getApiMethod = (tool: VoiceAgentTool) => {
    if (tool.tool_type === 'api' && tool.config && 'method' in tool.config) {
      return tool.config.method;
    }
    return '-';
  };

  const getApiUrl = (tool: VoiceAgentTool) => {
    if (tool.tool_type === 'api' && tool.config && 'url' in tool.config) {
      return tool.config.url;
    }
    return '-';
  };

  return (
    <div className="flex h-full min-h-0 w-full flex-col overflow-hidden max-md:overflow-y-auto">
      <ListHeader
        extras={<ListViewToggle view={view} onChange={setView} />}
        search={{ value: searchQuery, onChange: setSearchQuery, placeholder: 'Search' }}
        primary={{ label: 'Create tool', onClick: handleCreateTool }}
        className="md:justify-end"
      />

      {isError ? (
        <div className="mt-10 flex justify-center">
          <EmptyStateCard
            title="Error loading tools"
            description={extractErrorMessage(error) || 'Failed to fetch voice agent tools. Please try again.'}
            actionText="Retry"
            onActionClick={() => refetch()}
          />
        </div>
      ) : toolsLoading ? (
        <ResourceListSkeleton view={view} />
      ) : filteredTools.length === 0 ? (
        <div className="mt-10 flex justify-center">
          <EmptyStateCard
            title="No tools found"
            description={
              searchQuery ? 'No tools match your search.' : 'Get started by creating your first tool for voice agents'
            }
            actionText="Create Tool"
            onActionClick={handleCreateTool}
          />
        </div>
      ) : (
        <ResourceList
          view={view}
          cards={
            <>
              {filteredTools.map((tool) => (
                <ResourceCard
                  key={rowKey(tool)}
                  icon={Wrench}
                  title={tool.display_name}
                  description={tool.description || undefined}
                  namespace={tool.namespace}
                  metadata={[
                    { label: 'Name', value: tool.name },
                    { label: 'Type', value: tool.tool_type.toUpperCase(), className: getToolTypeColor(tool.tool_type) },
                    ...(getApiMethod(tool) ? [{ label: 'Method', value: getApiMethod(tool), isMono: true }] : []),
                    ...(getApiUrl(tool) ? [{ label: 'URL', value: getApiUrl(tool), isMono: true }] : []),
                  ]}
                  onEditClick={(e) => handleEditClick(e, tool)}
                  onDeleteClick={(e) => deletion.ask(tool, e)}
                  deleteTitle="Delete tool"
                />
              ))}
            </>
          }
          table={
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Name</TableHead>
                  <TableHead>Display Name</TableHead>
                  {showsAll && <TableHead>Namespace</TableHead>}
                  <TableHead>Type</TableHead>
                  <TableHead>Method</TableHead>
                  <TableHead>URL</TableHead>
                  <TableHead>Description</TableHead>
                  <TableHead className="text-right">Actions</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {filteredTools.map((tool) => (
                  <TableRow key={rowKey(tool)}>
                    <TableCell className="text-sm">{tool.name}</TableCell>
                    <TableCell className="font-medium">{tool.display_name}</TableCell>
                    {showsAll && <TableCell>{tool.namespace}</TableCell>}
                    <TableCell>
                      <Badge className={getToolTypeColor(tool.tool_type)}>{tool.tool_type.toUpperCase()}</Badge>
                    </TableCell>
                    <TableCell className="font-mono text-xs">{getApiMethod(tool)}</TableCell>
                    <TableCell className="max-w-xs truncate text-xs">{getApiUrl(tool)}</TableCell>
                    <TableCell className="max-w-md truncate">{tool.description || '-'}</TableCell>
                    <TableCell className="text-right" onClick={(e) => e.stopPropagation()}>
                      <div className="flex items-center justify-end gap-2">
                        <Button variant="ghost" size="sm" onClick={(e) => handleEditClick(e, tool)} title="Edit">
                          <Pencil className="h-4 w-4" />
                        </Button>
                        <Button variant="ghost" size="sm" onClick={(e) => deletion.ask(tool, e)} title="Delete">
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

      {/* Delete Confirmation Dialog */}
      <DeleteConfirmationDialog
        {...deletion.dialogProps}
        title="Delete Tool"
        message={`Are you sure you want to delete "${deletion.item?.display_name}"? This will also detach it from all voice agents.`}
      />

      {/* Create Tool Dialog */}
      {app && <ToolFormDialog isOpen={createDialogOpen} onOpenChange={setCreateDialogOpen} />}

      {/* Edit Tool Dialog */}
      {app && editItem && (
        <ToolFormDialog isOpen={!!editItem} onOpenChange={(open) => !open && setEditItem(null)} tool={editItem} />
      )}
    </div>
  );
};

export default ToolsPage;
