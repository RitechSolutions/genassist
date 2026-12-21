import { useEffect, useState, useMemo, useRef } from "react";
import { subDays } from "date-fns";
import { toExactActivityParams, toUtcBucketDateParams } from "@/helpers/dateRange";
import { Settings2, TrendingDown, ShieldCheck, ThumbsUp, ThumbsDown } from "lucide-react";
import { DateRange } from "react-day-picker";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/select";
import { DataTable, type Column } from "@/components/ui/data-table";
import { SummaryStatsCards } from "../components/reports/SummaryStatsCards";
import { AgentExecutionChart } from "../components/reports/AgentExecutionChart";
import { AgentNodeBreakdownDialog } from "../components/reports/AgentNodeBreakdownDialog";
import { AnalyticsFilters } from "../components/AnalyticsFilters";
import { AnalyticsFilterMenu } from "../components/AnalyticsFilterMenu";
import { AnalyticsPageHeader } from "../components/AnalyticsPageHeader";
import { analyticsFadeUpClass } from "../constants/animations";
import {
  AgentPerformanceTableEmptyState,
  AnalyticsAggregatedDataEmptyState,
} from "../components/AnalyticsEmptyStates";
import { AgentPerformancePageSkeleton } from "../components/skeletons";
import { cn } from "@/helpers/utils";
import { toast } from "react-hot-toast";
import { updateAgentConfig } from "@/services/api";
import { currentUserIsAdmin } from "@/services/auth";
import { extractErrorMessage } from "@/helpers/apiError";
import { containmentStats } from "../helpers/containment";
import { useAnalyticsFilters } from "../hooks/useAnalyticsFilters";
import {
  aggregateAgentRows,
  toConversationCountsByAgent,
  type AgentAggregated,
} from "../helpers/agentRows";
import { usePersistedDateRange, COMPARE_DATE_RANGE_STORAGE_KEY } from "@/hooks/usePersistedDateRange";
import {
  fetchAgentStatsSummary,
  fetchAgentDailyStats,
  fetchAgentNodeBreakdown,
} from "@/services/analyticsReports";
import type {
  AgentStatsSummaryResponse,
  AgentDailyStatsItem,
  NodeTypeBreakdownResponse,
} from "@/interfaces/analyticsReports.interface";
import { nodeTypeLabel } from "@/helpers/nodeTypeLabel";
import { ExportButton } from "@/components/ui/ExportButton";
const LS_KEY = (agentId: string) => `analytics_escalation_node_${agentId}`;

function getResponseTimeColor(ms: number): string {
  if (ms < 3000) return "text-emerald-600 dark:text-emerald-400";
  if (ms < 10000) return "text-amber-600 dark:text-amber-400";
  return "text-rose-600 dark:text-rose-400";
}

function formatResponseTime(ms: number | null): string {
  if (ms == null) return "—";
  return ms < 1000 ? `${Math.round(ms)} ms` : `${(ms / 1000).toFixed(1)}s`;
}

const AgentPerformancePage = () => {
  const [dateRange, setDateRange] = usePersistedDateRange({
    from: subDays(new Date(), 7),
    to: new Date(),
  });
  const [compareDateRange, setCompareDateRange] = usePersistedDateRange(
    undefined,
    COMPARE_DATE_RANGE_STORAGE_KEY,
  );

  const {
    groups,
    showGroupFilter,
    groupFilter,
    setGroupFilter,
    agentFilter,
    setAgentFilter,
    agents,
    agentNameMap,
    filterParams,
  } = useAnalyticsFilters();
  const [summary, setSummary] = useState<AgentStatsSummaryResponse | null>(null);
  const [previousSummary, setPreviousSummary] = useState<AgentStatsSummaryResponse | null>(null);
  const [items, setItems] = useState<AgentDailyStatsItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [selectedItem, setSelectedItem] = useState<AgentDailyStatsItem | null>(null);

  const [breakdown, setBreakdown] =
    useState<NodeTypeBreakdownResponse | null>(null);
  const [savingEscalation, setSavingEscalation] = useState(false);
  const nodeBreakdown = breakdown?.items ?? [];
  const escalationNode = breakdown?.escalation_node_type ?? "";

  const dataRequestId = useRef(0);
  const breakdownRequestId = useRef(0);

  const loadData = async (
    range: DateRange | undefined,
    filters: { agent_id?: string; group_id?: string },
    compareRange: DateRange | undefined,
  ) => {
    // The picker can fire again before the last request finishes
    const request = ++dataRequestId.current;
    setLoading(true);
    setError(null);
    try {
      const params = {
        ...toUtcBucketDateParams(range),
        ...toExactActivityParams(range),
        ...filters,
      };
      const compareParams = compareRange?.from
        ? {
            ...toUtcBucketDateParams(compareRange),
            ...toExactActivityParams(compareRange),
            ...filters,
          }
        : undefined;

      const [currentData, previousData, dailyData] = await Promise.all([
        fetchAgentStatsSummary(params),
        compareParams ? fetchAgentStatsSummary(compareParams) : Promise.resolve(null),
        fetchAgentDailyStats(params),
      ]);
      if (request !== dataRequestId.current) return;
      setSummary(currentData);
      setPreviousSummary(previousData);
      setItems(dailyData?.items ?? []);
    } catch {
      if (request !== dataRequestId.current) return;
      setError("Failed to load analytics data.");
    } finally {
      if (request === dataRequestId.current) setLoading(false);
    }
  };

  const saveEscalationNode = async (agentId: string, value: string | null) => {
    const updated = await updateAgentConfig(agentId, {
      escalation_node_type: value,
    });
    const saved = !!updated && (updated.escalation_node_type ?? null) === value;
    if (saved) {
      localStorage.removeItem(LS_KEY(agentId));
      setBreakdown((prev) =>
        prev?.agent_id === agentId
          ? { ...prev, escalation_node_type: value }
          : prev
      );
    }
    return saved;
  };

  const fromTime = dateRange?.from?.getTime();
  const toTime = dateRange?.to?.getTime();
  const compareFromTime = compareDateRange?.from?.getTime();
  const compareToTime = compareDateRange?.to?.getTime();

  useEffect(() => {
    loadData(dateRange, filterParams, compareDateRange);

    if (agentFilter !== "all") {
      const request = ++breakdownRequestId.current;
      const agentId = agentFilter;
      setBreakdown(null);
      fetchAgentNodeBreakdown(agentId, toUtcBucketDateParams(dateRange))
        .then((data) => {
          if (request !== breakdownRequestId.current) return;
          setBreakdown(data);
          if (!data) return;
          const legacy = localStorage.getItem(LS_KEY(agentId));
          localStorage.removeItem(LS_KEY(agentId));
          if (!legacy || data.escalation_node_type || !canEditEscalation) return;
          saveEscalationNode(agentId, legacy)
            .then((saved) => {
              if (saved) toast.success("Escalation node saved");
            })
            .catch(() => {});
        })
        .catch(() => {
          if (request === breakdownRequestId.current) setBreakdown(null);
        });
    } else {
      breakdownRequestId.current++;
      setBreakdown(null);
    }
  }, [
    fromTime,
    toTime,
    agentFilter,
    filterParams.agent_id,
    filterParams.group_id,
    compareFromTime,
    compareToTime,
  ]);

  const handleEscalationNodeChange = async (value: string) => {
    if (agentFilter === "all") return;
    setSavingEscalation(true);
    try {
      if (await saveEscalationNode(agentFilter, value || null))
        toast.success("Escalation node saved");
      else toast.error("Failed to save escalation node");
    } catch (error) {
      toast.error(extractErrorMessage(error, "Failed to save escalation node"));
    } finally {
      setSavingEscalation(false);
    }
  };

  const escalationItem = nodeBreakdown.find((n) => n.node_type === escalationNode);
  const totalConversations = summary?.total_unique_conversations ?? 0;
  const containment = containmentStats(totalConversations, escalationNode, nodeBreakdown);
  const escalatedConversations = containment?.escalated ?? 0;
  const escalationRate = containment?.escalationRate ?? null;
  const containmentRate = containment?.containmentRate ?? null;

  const selectedAgent = agents.find((a) => a.id === agentFilter);
  const canEditEscalation =
    currentUserIsAdmin() ||
    !(selectedAgent && "is_system" in selectedAgent && selectedAgent.is_system);
  const escalationOptions = nodeBreakdown.map((n) => n.node_type);
  if (escalationNode && !escalationOptions.includes(escalationNode))
    escalationOptions.push(escalationNode);

  const conversationStatusByAgent = useMemo(
    () => toConversationCountsByAgent(summary?.conversation_status_by_agent),
    [summary?.conversation_status_by_agent],
  );

  // When all agents shown
  const aggregatedItems = useMemo(
    () => aggregateAgentRows(items, conversationStatusByAgent),
    [items, conversationStatusByAgent],
  );

  const statsColumns = useMemo(() => {
    const statCols: Column<AgentAggregated>[] = [
      {
        header: "Conversations",
        key: "unique_conversations",
        description: "Unique chat sessions with agent activity in the selected period.",
        cell: (item: AgentAggregated) => (
          <div className="flex flex-col gap-0.5">
            <span className="font-medium">{item.unique_conversations.toLocaleString()}</span>
            {(item.finalized_conversations + item.in_progress_conversations) > 0 && (
              <span className="text-xs text-muted-foreground/70">
                {item.finalized_conversations} completed · {item.in_progress_conversations} in progress
              </span>
            )}
          </div>
        ),
      },
      {
        header: "Success Rate",
        key: "success_count",
        description: "Percentage of executions that completed without errors.",
        cell: (item: AgentAggregated) => {
          const rate = item.execution_count > 0
            ? ((item.success_count / item.execution_count) * 100).toFixed(1)
            : "0.0";
          const hasErrors = item.error_count > 0;
          return (
            <div className="flex flex-col gap-0.5">
              <span className={`font-medium ${hasErrors ? "text-amber-600 dark:text-amber-400" : "text-emerald-600 dark:text-emerald-400"}`}>
                {rate}%
              </span>
              <span className="text-xs text-muted-foreground/70">
                {item.success_count} of {item.execution_count}
              </span>
            </div>
          );
        },
      },
      {
        header: "Avg Response",
        key: "avg_response_ms",
        description: "Average time from request to response.",
        cell: (item: AgentAggregated) => (
          <span className={item.avg_response_ms != null ? getResponseTimeColor(item.avg_response_ms) + " font-medium" : "text-muted-foreground"}>
            {formatResponseTime(item.avg_response_ms)}
          </span>
        ),
      },
      {
        header: <ThumbsUp className="inline-block align-middle w-4 h-4 text-emerald-600 dark:text-emerald-400" />,
        key: "thumbs_up_count",
        description: "Positive feedback from users.",
        cell: (item: AgentAggregated) => (
          <span className="text-emerald-600 dark:text-emerald-400 font-medium">
            {item.thumbs_up_count.toLocaleString()}
          </span>
        ),
      },
      {
        header: <ThumbsDown className="inline-block align-middle w-4 h-4 text-rose-500" />,
        key: "thumbs_down_count",
        description: "Negative feedback from users.",
        cell: (item: AgentAggregated) => (
          <span className={item.thumbs_down_count > 0 ? "text-rose-500 font-medium" : "text-muted-foreground"}>
            {item.thumbs_down_count.toLocaleString()}
          </span>
        ),
      },
    ];

    if (agentFilter === "all") {
      return [
        {
          header: "Agent",
          key: "agent_id",
          cell: (item: AgentAggregated) => (
            <span className="text-sm font-medium text-muted-foreground">
              {agentNameMap[item.agent_id] ?? item.agent_id.slice(0, 8) + "…"}
            </span>
          ),
        },
        ...statCols,
      ];
    }

    // Single agent: show per-day rows with date column
    return [
      {
        header: "Date",
        key: "stat_date",
        cell: (item: AgentAggregated) => (
          <span className="text-xs text-muted-foreground">
            {new Date((item as unknown as AgentDailyStatsItem).stat_date + "T00:00:00").toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric" })}
          </span>
        ),
      },
      ...statCols,
    ];
  }, [agentFilter, agentNameMap]);

  const exportParams = {
    ...filterParams,
    ...toUtcBucketDateParams(dateRange),
    ...toExactActivityParams(dateRange),
  };

  const hasSummary = summary != null;
  const hasDailyStats = items.length > 0;
  const showDetailSections = hasSummary || hasDailyStats;
  const exportRowCount =
    agentFilter === "all" ? aggregatedItems.length : items.length;
  const canExport = !loading && exportRowCount > 0;

  return (
    <>
          <div className="flex-1 p-4 sm:p-6 lg:p-8">
            <div className="max-w-7xl mx-auto space-y-6">

              <AnalyticsPageHeader
                title="Agent Performance"
                subtitle="Daily performance metrics per agent"
              >
                <AnalyticsFilters
                  dateRange={dateRange}
                  onDateRangeChange={setDateRange}
                  compareDateRange={compareDateRange}
                  onCompareDateRangeChange={setCompareDateRange}
                >
                  <AnalyticsFilterMenu
                    groups={showGroupFilter ? groups : undefined}
                    groupFilter={groupFilter}
                    onGroupFilterChange={setGroupFilter}
                    agents={agents}
                    agentFilter={agentFilter}
                    onAgentFilterChange={setAgentFilter}
                  />
                  <ExportButton
                    endpoint="/analytics/agents/export"
                    params={exportParams}
                    filename="agent-performance"
                    disabled={!canExport}
                  />
                </AnalyticsFilters>
              </AnalyticsPageHeader>

              {loading ? (
                <AgentPerformancePageSkeleton tableColumns={statsColumns.length} />
              ) : (
                <div className="space-y-6 sm:space-y-8">
              {!showDetailSections && !error && <AnalyticsAggregatedDataEmptyState />}

              {/* Summary KPIs — always shown when summary API returns data */}
              <SummaryStatsCards
                summary={summary}
                previousSummary={previousSummary}
                compareDateRange={compareDateRange}
                loading={false}
                error={error}
                containmentRate={containmentRate}
              />

              {/* Escalation tracking — only when a specific agent is selected */}
              {summary && agentFilter !== "all" && (
                <div className={cn("space-y-3", analyticsFadeUpClass)}>
                  {/* Escalation node config */}
                  <div className="flex items-center gap-3 flex-wrap">
                    <div className="flex items-center gap-1.5 text-xs text-muted-foreground">
                      <Settings2 className="w-3.5 h-3.5" />
                      <span>Escalation node:</span>
                    </div>
                    <Select
                      value={escalationNode || "__none__"}
                      onValueChange={(v) => handleEscalationNodeChange(v === "__none__" ? "" : v)}
                      disabled={!breakdown || savingEscalation || !canEditEscalation}
                    >
                      <SelectTrigger className="w-56 h-8 text-xs">
                        <SelectValue placeholder="Select node to track…" />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="__none__">
                          <span className="text-muted-foreground">None configured</span>
                        </SelectItem>
                        {escalationOptions.map((nodeType) => (
                          <SelectItem key={nodeType} value={nodeType}>
                            {nodeTypeLabel(nodeType)}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  </div>

                  {/* Escalation / Containment detail cards */}
                  {escalationRate !== null && (
                    <div className="grid grid-cols-2 gap-4">
                      {/* Trigger Rate */}
                      <div className="bg-card dark:bg-zinc-900 rounded-xl border-t-2 border-orange-400 border-x border-b border-border p-4 flex flex-col gap-3">
                        <div className="flex items-center justify-between">
                          <p className="text-xs text-muted-foreground">Escalation Rate</p>
                          <TrendingDown className="w-3.5 h-3.5 text-orange-400" />
                        </div>
                        <p className="text-3xl font-bold text-foreground leading-none">
                          {(escalationRate * 100).toFixed(1)}%
                        </p>
                        <div className="space-y-1">
                          <div className="w-full h-1.5 bg-muted rounded-full overflow-hidden">
                            <div
                              className="h-full bg-orange-400 rounded-full transition-all duration-500"
                              style={{ width: `${(escalationRate * 100).toFixed(1)}%` }}
                            />
                          </div>
                          <p className="text-xs text-muted-foreground">
                            {escalatedConversations.toLocaleString()} of {totalConversations.toLocaleString()} conversations escalated to <span className="font-medium text-muted-foreground">{nodeTypeLabel(escalationNode)}</span>
                          </p>
                          <div className="flex items-center gap-3 pt-1">
                            <span className="flex items-center gap-1 text-xs text-emerald-600 dark:text-emerald-400">
                              <ThumbsUp className="w-3 h-3" />
                              {(escalationItem?.thumbs_up_count ?? 0).toLocaleString()}
                            </span>
                            <span className="flex items-center gap-1 text-xs text-rose-500">
                              <ThumbsDown className="w-3 h-3" />
                              {(escalationItem?.thumbs_down_count ?? 0).toLocaleString()}
                            </span>
                          </div>
                        </div>
                      </div>

                      {/* Containment Rate */}
                      <div className="bg-card dark:bg-zinc-900 rounded-xl border-t-2 border-teal-400 border-x border-b border-border p-4 flex flex-col gap-3">
                        <div className="flex items-center justify-between">
                          <p className="text-xs text-muted-foreground">Containment Rate</p>
                          <ShieldCheck className="w-3.5 h-3.5 text-teal-500" />
                        </div>
                        <p className="text-3xl font-bold text-foreground leading-none">
                          {(containmentRate! * 100).toFixed(1)}%
                        </p>
                        <div className="space-y-1">
                          <div className="w-full h-1.5 bg-muted rounded-full overflow-hidden">
                            <div
                              className="h-full bg-teal-400 rounded-full transition-all duration-500"
                              style={{ width: `${(containmentRate! * 100).toFixed(1)}%` }}
                            />
                          </div>
                          <p className="text-xs text-muted-foreground">
                            Conversations resolved without escalation
                          </p>
                          <div className="flex items-center gap-3 pt-1">
                            <span className="flex items-center gap-1 text-xs text-emerald-600 dark:text-emerald-400">
                              <ThumbsUp className="w-3 h-3" />
                              {Math.max(0, (summary?.total_thumbs_up ?? 0) - (escalationItem?.thumbs_up_count ?? 0)).toLocaleString()}
                            </span>
                            <span className="flex items-center gap-1 text-xs text-rose-500">
                              <ThumbsDown className="w-3 h-3" />
                              {Math.max(0, (summary?.total_thumbs_down ?? 0) - (escalationItem?.thumbs_down_count ?? 0)).toLocaleString()}
                            </span>
                          </div>
                        </div>
                      </div>
                    </div>
                  )}
                </div>
              )}

              {showDetailSections && (
                <>
                  <AgentExecutionChart
                    items={items}
                    loading={false}
                    agentNameMap={agentNameMap}
                  />

                  <div className={analyticsFadeUpClass}>
                    <DataTable
                      data={
                        agentFilter === "all"
                          ? aggregatedItems
                          : (items as unknown as AgentAggregated[])
                      }
                      columns={statsColumns as Column<AgentAggregated>[]}
                      loading={false}
                      error={error}
                      emptyState={<AgentPerformanceTableEmptyState />}
                      keyExtractor={(item) => item.id}
                      pageSize={10}
                      onRowClick={
                        agentFilter !== "all"
                          ? (item) => setSelectedItem(item as unknown as AgentDailyStatsItem)
                          : undefined
                      }
                    />
                  </div>
                </>
              )}
                </div>
              )}

            </div>
          </div>

      {selectedItem && (
        <AgentNodeBreakdownDialog
          open={!!selectedItem}
          onClose={() => setSelectedItem(null)}
          agentId={selectedItem.agent_id}
          agentName={agentNameMap[selectedItem.agent_id] ?? selectedItem.agent_id.slice(0, 8) + "…"}
          totalExecutions={selectedItem.execution_count}
          fromDate={toUtcBucketDateParams(dateRange).from_date}
          toDate={toUtcBucketDateParams(dateRange).to_date}
        />
      )}
    </>
  );
};

export default AgentPerformancePage;
