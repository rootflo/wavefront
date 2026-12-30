import { onePerId } from '@app/lib/namespace';
import { toneClass } from '@app/lib/tones';
import { Button } from '@wavefront/ui/button';
import { Switch } from '@wavefront/ui/switch';
import { Badge } from '@wavefront/ui/badge';
import {
  useAttachToolToAgent,
  useDetachToolFromAgent,
  useGetAgentTools,
  useGetVoiceAgentTools,
  useSetAgentToolEnabled,
} from '@app/hooks';
import { VoiceAgentToolWithAssociation } from '@app/types/tool';
import { Plus, SlidersHorizontal, X } from 'lucide-react';
import React, { useState } from 'react';
import { contextSummary } from './agent-tool-context';
import AgentToolContextDialog from './AgentToolContextDialog';

/** A tool picked before the agent exists; it is attached once the agent is created. */
export interface PendingAgentTool {
  toolId: string;
  isEnabled: boolean;
}

type VoiceAgentToolsManagerProps = {
  appId: string;
  /** Of the agent being edited or created. */
  namespace?: string;
} & (
  | { agentId: string }
  | {
      agentId?: undefined;
      pendingTools: PendingAgentTool[];
      onPendingToolsChange: (tools: PendingAgentTool[]) => void;
    }
);

const VoiceAgentToolsManager: React.FC<VoiceAgentToolsManagerProps> = (props) => {
  const { appId, agentId, namespace } = props;
  // Without an agent yet, attach / toggle / detach only edit the pending list
  const pending = props.agentId === undefined ? props : undefined;
  const setToolEnabled = useSetAgentToolEnabled(appId, agentId, namespace);
  const attachTool = useAttachToolToAgent(appId, agentId, namespace);
  const detachTool = useDetachToolFromAgent(appId, agentId, namespace);
  /** The attached tool whose call context dialog is open. */
  const [contextToolId, setContextToolId] = useState<string | null>(null);
  /** The tool whose attach, detach or toggle is in flight, to disable just its controls. */
  const loadingToolId =
    (attachTool.isPending && attachTool.variables) ||
    (detachTool.isPending && detachTool.variables) ||
    (setToolEnabled.isPending && setToolEnabled.variables?.toolId) ||
    null;

  // Fetch all tools
  const { data: toolRows = [], isLoading: allToolsLoading } = useGetVoiceAgentTools(appId);
  const allTools = onePerId(toolRows, namespace);

  // Fetch tools attached to this agent
  const { data: savedAgentTools = [], isLoading: agentToolsLoading } = useGetAgentTools(appId, agentId, namespace);

  const agentTools: VoiceAgentToolWithAssociation[] = pending
    ? pending.pendingTools.flatMap(({ toolId, isEnabled }) => {
        const tool = allTools.find((t) => t.id === toolId);
        return tool ? [{ ...tool, association: { id: '', is_enabled: isEnabled, priority: 0 } }] : [];
      })
    : savedAgentTools;

  const attachedToolIds = new Set(agentTools.map((t) => t.id));
  const contextTool = agentTools.find((t) => t.id === contextToolId);
  const contextStatus = new Map(agentTools.map((t) => [t.id, contextSummary(t, t.association.config_overrides)]));
  const availableTools = allTools.filter((t) => !attachedToolIds.has(t.id));

  const handleToggleEnabled = (toolId: string, currentEnabled: boolean) => {
    if (pending) {
      pending.onPendingToolsChange(
        pending.pendingTools.map((t) => (t.toolId === toolId ? { ...t, isEnabled: !currentEnabled } : t))
      );
      return;
    }
    if (!agentId) return;
    setToolEnabled.mutate({ toolId, enabled: !currentEnabled });
  };

  const handleAttachTool = (toolId: string) => {
    if (pending) {
      pending.onPendingToolsChange([...pending.pendingTools, { toolId, isEnabled: true }]);
      return;
    }
    if (!agentId) return;
    attachTool.mutate(toolId);
  };

  const handleDetachTool = (toolId: string) => {
    if (pending) {
      pending.onPendingToolsChange(pending.pendingTools.filter((t) => t.toolId !== toolId));
      return;
    }
    if (!agentId) return;
    detachTool.mutate(toolId);
  };

  const getToolTypeColor = (type: string) => {
    if (type === 'api') return toneClass.info;
    if (type === 'app') return toneClass.emerald;
    return toneClass.violet;
  };

  if (allToolsLoading || agentToolsLoading) {
    return (
      <div className="flex justify-center py-4">
        <div className="frost-text-muted text-sm">Loading tools...</div>
      </div>
    );
  }

  return (
    <div className="space-y-6">
      {/* Attached Tools */}
      <div>
        <h4 className="mb-3 text-sm font-semibold">Attached Tools ({agentTools.length})</h4>
        {agentTools.length === 0 ? (
          <div className="frost-text-muted rounded-md border border-dashed p-4 text-center text-sm">
            {pending
              ? 'No tools picked yet. Tools you attach below are added when the agent is created.'
              : 'No tools attached to this agent yet. Add tools from the available tools below.'}
          </div>
        ) : (
          <div className="space-y-2">
            {agentTools.map((tool) => (
              <div
                key={tool.id}
                className="frost-glass border-frost-border hover:bg-frost-glass-strong flex items-center justify-between rounded-md border p-3"
              >
                <div className="flex flex-1 items-center gap-3">
                  <Badge className={getToolTypeColor(tool.tool_type)}>{tool.tool_type.toUpperCase()}</Badge>
                  <div className="flex-1">
                    <div className="font-medium">{tool.display_name}</div>
                    <div className="frost-text-muted text-xs">Function: {tool.name}</div>
                  </div>
                </div>
                <div className="flex items-center gap-3">
                  {/* Call context needs a saved association, and only API tools use it */}
                  {!pending && tool.tool_type === 'api' && (
                    <>
                      {contextStatus.get(tool.id) && (
                        <Badge className={toneClass.success}>{contextStatus.get(tool.id)}</Badge>
                      )}
                      <Button
                        type="button"
                        variant="ghost"
                        size="sm"
                        onClick={() => setContextToolId(tool.id)}
                        title="Who fills this tool's details, and whether it runs early on calls"
                      >
                        <SlidersHorizontal className="mr-1 h-4 w-4" />
                        Call context
                      </Button>
                    </>
                  )}
                  <div className="flex items-center gap-2">
                    <span className="frost-text-muted text-sm">
                      {tool.association.is_enabled ? 'Enabled' : 'Disabled'}
                    </span>
                    <Switch
                      checked={tool.association.is_enabled}
                      onCheckedChange={() => handleToggleEnabled(tool.id, tool.association.is_enabled)}
                      disabled={loadingToolId === tool.id}
                    />
                  </div>
                  <Button
                    type="button"
                    variant="ghost"
                    size="sm"
                    onClick={() => handleDetachTool(tool.id)}
                    disabled={loadingToolId === tool.id}
                    title="Detach tool"
                  >
                    <X className="h-4 w-4 text-red-600" />
                  </Button>
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* Available Tools */}
      <div>
        <h4 className="mb-3 text-sm font-semibold">Available Tools ({availableTools.length})</h4>
        {availableTools.length === 0 ? (
          <div className="frost-text-muted rounded-md border border-dashed p-4 text-center text-sm">
            {allTools.length === 0
              ? 'No tools available. Create tools first from the Tools page.'
              : 'All available tools are already attached to this agent.'}
          </div>
        ) : (
          <div className="space-y-2">
            {availableTools.map((tool) => (
              <div
                key={tool.id}
                className="frost-glass border-frost-border hover:bg-frost-glass-strong flex items-center justify-between rounded-md border p-3"
              >
                <div className="flex flex-1 items-center gap-3">
                  <Badge className={getToolTypeColor(tool.tool_type)}>{tool.tool_type.toUpperCase()}</Badge>
                  <div className="flex-1">
                    <div className="font-medium">{tool.display_name}</div>
                    <div className="frost-text-muted text-xs">Function: {tool.name}</div>
                    <div className="frost-text-muted mt-1 text-xs">{tool.description}</div>
                  </div>
                </div>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  onClick={() => handleAttachTool(tool.id)}
                  disabled={loadingToolId === tool.id}
                >
                  <Plus className="mr-1 h-4 w-4" />
                  Attach
                </Button>
              </div>
            ))}
          </div>
        )}
      </div>

      {contextTool && agentId && (
        <AgentToolContextDialog
          key={contextTool.id}
          appId={appId}
          agentId={agentId}
          namespace={namespace}
          tool={contextTool}
          onOpenChange={(open) => !open && setContextToolId(null)}
        />
      )}
    </div>
  );
};

export default VoiceAgentToolsManager;
