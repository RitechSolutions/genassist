import { useEffect, useState } from "react";
import { useIsFetching, useQueryClient } from "@tanstack/react-query";

const MAX_READS = 3;

/**
 * Reads the queries again while two of them disagree, for example on which version is live.
 * `disagreement` names what differs, or is null when they agree; a new one gets its own tries.
 * It waits for running requests, tries a few times (one may fail, or change again meanwhile),
 * then stops. Returns true while it is still trying.
 */
export const useRereadWhile = (disagreement: string | null, queryKeys: string[][]): boolean => {
  const queryClient = useQueryClient();
  const [tried, setTried] = useState<{ disagreement: string | null; reads: number }>({ disagreement: null, reads: 0 });
  const reads = tried.disagreement === disagreement ? tried.reads : 0;
  const keys = JSON.stringify(queryKeys);
  const busy =
    useIsFetching({
      predicate: ({ queryKey }) => queryKeys.some((key) => key.every((part, i) => queryKey[i] === part)),
    }) > 0;

  useEffect(() => {
    if (disagreement === null) {
      setTried((last) => (last.disagreement === null ? last : { disagreement: null, reads: 0 }));
      return;
    }
    if (busy || reads >= MAX_READS) return;
    const timer = setTimeout(() => {
      setTried({ disagreement, reads: reads + 1 });
      for (const queryKey of JSON.parse(keys) as string[][]) void queryClient.invalidateQueries({ queryKey });
    }, reads * 1000);
    return () => clearTimeout(timer);
  }, [disagreement, busy, reads, keys, queryClient]);

  return disagreement !== null && (busy || reads < MAX_READS);
};
