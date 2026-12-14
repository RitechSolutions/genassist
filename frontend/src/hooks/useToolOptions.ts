import { useQuery } from "@tanstack/react-query";

import { fetchToolOptions, type ToolOptionsScope } from "@/services/toolOptions";

export const useToolOptions = (scope: ToolOptionsScope, enabled: boolean) =>
  useQuery({
    queryKey: [
      "tool-options",
      scope.agent_id ?? null,
      scope.from_date ?? null,
      scope.to_date ?? null,
    ],
    queryFn: () => fetchToolOptions(scope),
    enabled,
  });
