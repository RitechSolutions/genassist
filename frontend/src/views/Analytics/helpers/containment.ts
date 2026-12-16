import type { NodeTypeBreakdownItem } from "@/interfaces/analyticsReports.interface";

export const containmentStats = (
  totalConversations: number,
  escalationNode: string,
  items: NodeTypeBreakdownItem[]
) => {
  if (!escalationNode || totalConversations <= 0) return null;
  const reached =
    items.find((item) => item.node_type === escalationNode)
      ?.unique_conversations ?? 0;
  const escalated = Math.min(reached, totalConversations);
  const escalationRate = escalated / totalConversations;
  return { escalated, escalationRate, containmentRate: 1 - escalationRate };
};
