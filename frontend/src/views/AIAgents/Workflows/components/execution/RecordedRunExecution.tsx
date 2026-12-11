import React, { useMemo } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Loader2 } from 'lucide-react';
import { getWorkflowById } from '@/services/workflows';
import { buildExecutionViewModel } from '../../utils/executionView';
import NodeExecutionView from './NodeExecutionView';

interface RecordedRunExecutionProps {
  response: unknown;
  workflowId: string | null | undefined;
  ranAt: string | null | undefined;
  editedNote: string;
  emptyNote: string;
  loading?: boolean;
}

const RecordedRunExecution: React.FC<RecordedRunExecutionProps> = ({
  response,
  workflowId,
  ranAt,
  editedNote,
  emptyNote,
  loading = false,
}) => {
  const workflow = useQuery({
    queryKey: ['recorded-run-workflow', workflowId],
    queryFn: () => getWorkflowById(workflowId as string),
    enabled: Boolean(workflowId),
    staleTime: 60_000,
    retry: false,
  });

  const graph = workflow.data ?? null;
  const steps = useMemo(() => (response ? buildExecutionViewModel(response, graph).totalNodes : 0), [response, graph]);
  // Saving in the editor changes a version in place, so the graph can differ from what ran.
  const editedSince =
    graph?.updated_at && ranAt && new Date(graph.updated_at).getTime() > new Date(ranAt).getTime();

  return (
    <>
      {editedSince && <p className="text-xs text-muted-foreground">{editedNote}</p>}
      {loading || workflow.isLoading ? (
        <div role="status" className="flex h-60 items-center justify-center text-muted-foreground">
          <Loader2 className="h-5 w-5 animate-spin" aria-hidden="true" />
          <span className="sr-only">Loading the steps</span>
        </div>
      ) : !response || !steps ? (
        <p className="py-10 text-center text-sm text-muted-foreground">{emptyNote}</p>
      ) : (
        <NodeExecutionView response={response} testing={false} error={null} workflow={graph} />
      )}
    </>
  );
};

export default RecordedRunExecution;
