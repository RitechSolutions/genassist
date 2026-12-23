import { useCallback, useEffect, useMemo, useRef } from "react";
import type { Dispatch, SetStateAction } from "react";
import type { Node } from "reactflow";
import { useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import type { UseQueryResult } from "@tanstack/react-query";
import { getAllNodeSchemas } from "@/services/workflows";
import { loadReferenceTargets } from "../utils/referenceTargets";
import {
  ConnectionLists,
  LookedUpIds,
  autoFillIsLoading,
  fillConnections,
  kindsToLoad,
  kindsToReload,
} from "../utils/setupConnections";
import type { ReferenceKind, ReferenceTarget } from "../utils/workflowReferences";
import { useHiddenReferenceKinds } from "./useHiddenReferenceKinds";

const listKey = (kind: ReferenceKind) => ["setupConnections", kind];

interface SetupConnectionsOptions {
  nodes: Node[];
  setNodes: Dispatch<SetStateAction<Node[]>>;
  // The wizard is showing
  open: boolean;
  // The loaded workflow is the saved baseline, so a fill counts as an unsaved change
  settled: boolean;
}

// Lists the tenant's connections while the Setup Wizard is open, each kind once per opening,
// and fills the blocks it can the first time.
export const useSetupConnections = ({
  nodes,
  setNodes,
  open,
  settled,
}: SetupConnectionsOptions): ConnectionLists => {
  const queryClient = useQueryClient();
  const hiddenKinds = useHiddenReferenceKinds();
  const { data: nodeSchemas } = useQuery({
    queryKey: ["nodeSchemas"],
    queryFn: getAllNodeSchemas,
    enabled: open,
  });

  const kindList = open ? kindsToLoad(nodes, hiddenKinds).join() : "";
  const kinds = useMemo(() => (kindList ? (kindList.split(",") as ReferenceKind[]) : []), [kindList]);
  const combine = useCallback(
    (results: UseQueryResult<ReferenceTarget[] | null>[]): ConnectionLists =>
      Object.fromEntries(
        results.map(({ data, isFetching, isError }, i) => [
          kinds[i],
          isFetching ? "loading" : isError ? null : (data ?? null),
        ])
      ),
    [kinds]
  );
  const lists = useQueries({
    queries: kinds.map((kind) => ({
      queryKey: listKey(kind),
      queryFn: () => loadReferenceTargets(kind),
      staleTime: 0,
      refetchOnWindowFocus: false,
      refetchOnReconnect: false,
    })),
    combine,
  });

  const lookedUp = useRef<LookedUpIds>(new Map());
  const autoFilled = useRef(false);
  useEffect(() => {
    if (!open) {
      lookedUp.current.clear();
      return;
    }
    const reload = kindsToReload(nodes, lists, lookedUp.current);
    for (const kind of reload) void queryClient.invalidateQueries({ queryKey: listKey(kind) });

    // A list older than a picked connection would replace it, so the fill waits for the reload
    if (reload.length > 0 || autoFillIsLoading(lists)) return;
    if (!settled || autoFilled.current || nodes.length === 0 || !nodeSchemas) return;
    autoFilled.current = true;
    setNodes((nds) => fillConnections(nds, nodeSchemas, lists));
  }, [open, settled, nodes, nodeSchemas, lists, queryClient, setNodes]);

  return lists;
};
