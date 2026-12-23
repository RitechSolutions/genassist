import { METRIC_COLORS } from "@/constants/chartColors";
import {
  MessageSquare,
  PlayCircle,
  CheckCircle,
  MinusCircle,
  AlertCircle,
  Radio,
  ThumbsUp,
  ThumbsDown,
  Upload,
  ChevronDown,
  RefreshCw,
  SmileIcon,
  Award,
  Zap,
  SlidersHorizontal,
  Tag,
  ArrowUpDown,
  EyeOff,
  CircleDollarSign,
  Timer,
} from "lucide-react";
import { Card } from "@/components/card";
import { Button } from "@/components/button";
import { Tabs, TabsList, TabsTrigger } from "@/components/tabs";
import { useIsMobile } from "@/hooks/useMobile";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/select";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuSub,
  DropdownMenuSubTrigger,
  DropdownMenuTrigger,
} from "@/components/dropdown-menu";
import { useState, useEffect, useMemo, useCallback, useRef, type ReactNode } from "react";
import { BackendTranscript, Transcript } from "@/interfaces/transcript.interface";
import { TranscriptDialog } from "../components/TranscriptDialog";
import { RepliesFilterChip } from "../components/RepliesFilterChip";
import { FilterSubContent } from "../components/FilterSubContent";
import { ActiveConversationDialog } from "@/views/ActiveConversations/components/ActiveConversationDialog";
import { enrichConversationItem } from "@/views/ActiveConversations/pages/ActiveConversations";
import { useWebSocketDashboardContext } from "@/context/WebSocketDashboardContext";
import { useTranscriptData } from "../hooks/useTranscriptData";
import {
  NO_REPLY_FILTERS,
  activeReplyFilterCount,
  readReplyFilters,
  replyFilterParams,
  replySortValue,
  type ReplyFilters,
} from "../helpers/replyFilters";
import { createSearchRefetchGate } from "../helpers/searchRefetchGate";
import { asLocallyFinalized, formatDuration, getEffectiveSentiment, isFinalizedWithoutAnalysis, isLiveTranscript, HOSTILITY_POSITIVE_MAX, HOSTILITY_NEUTRAL_MAX } from "../helpers/formatting";
import type { FinalizeConversationResult } from "@/interfaces/liveConversation.interface";
import { Badge } from "@/components/badge";
import { useLocation, useNavigate } from "react-router-dom";
import { useToast } from "@/hooks/useToast";
import { conversationService } from "@/services/liveConversations";
import { applyConversationUpdate, transformTranscript } from "../helpers/transformers";
import type { ConversationDataPayload } from "@/interfaces/websocket.interface";
import { UploadMediaDialog } from "@/views/MediaUpload";
import { getPaginationMeta } from "@/helpers/pagination";
import { PaginationBar } from "@/components/PaginationBar";
import { SearchInput } from "@/components/SearchInput";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/RadixTooltip";
import { useAgentsList } from "@/views/Analytics/hooks/useAgentsList";
import { DateRangePicker } from "@/components/date-range-picker";
import type { DateRange } from "react-day-picker";
import { lastDaysDateRange, toInclusiveDateParams } from "@/helpers/dateRange";
import { usePersistedDateRange } from "@/hooks/usePersistedDateRange";
import { useHasPermission } from "@/hooks/useHasPermission";
import { fetchCustomAttributeKeys } from "@/services/analyticsReports";
import { apiRequest } from "@/config/api";
import { PageListSkeleton } from "@/components/skeletons";
import { SentimentBadge } from "../components/SentimentBadge";
import { ConversationsWorkspace } from "../components/workspace/ConversationsWorkspace";
import { ConversationsViewSwitch } from "../components/workspace/ConversationsViewSwitch";
import {
  CONVERSATIONS_VIEW_STORAGE_KEY,
  readConversationsViewMode,
  type ConversationsViewMode,
} from "../helpers/conversationsView";
import { useTopicFilter } from "@/hooks/useTopicFilter";
import { topicLabel } from "@/views/ReportedFeedback/helpers/triageDraft";
import { formatDateTime } from "@/helpers/utils";

const ITEMS_PER_PAGE = 10;
// Minimum characters required before a search is sent to the backend. Short
// queries (1-2 chars) match nearly everything and are extremely slow server-side.
const MIN_SEARCH_LENGTH = 3;

// Old links carry "Billing Question" from the former fixed topic list
const topicFromParam = (value: string | null) =>
  value === "Billing Question" ? "Billing Questions" : value || "all";

type QualityFilterKey = "customer_satisfaction" | "quality_of_service" | "resolution_rate" | "efficiency";
type QualityLevel = "all" | "low" | "medium" | "high";

interface QualityFilterState {
  customer_satisfaction: QualityLevel;
  quality_of_service: QualityLevel;
  resolution_rate: QualityLevel;
  efficiency: QualityLevel;
}

const QUALITY_RANGES: Record<QualityLevel, { min?: number; max?: number }> = {
  all: {},
  low: { min: 0, max: 3 },
  medium: { min: 4, max: 6 },
  high: { min: 7, max: 10 },
};

const NO_QUALITY_FILTERS: QualityFilterState = {
  customer_satisfaction: "all",
  quality_of_service: "all",
  resolution_rate: "all",
  efficiency: "all",
};

// Icons & colors aligned with AnalyticsMetricsSection
const QUALITY_METRICS: { key: QualityFilterKey; label: string; shortLabel: string; icon: ReactNode; color: string }[] = [
  { key: "customer_satisfaction", label: "Customer Satisfaction", shortLabel: "Satisfaction", icon: <SmileIcon className="h-3.5 w-3.5" style={{ color: METRIC_COLORS.satisfaction }} />, color: METRIC_COLORS.satisfaction },
  { key: "quality_of_service", label: "Quality of Service", shortLabel: "Quality", icon: <Award className="h-3.5 w-3.5" style={{ color: METRIC_COLORS.serviceQuality }} />, color: METRIC_COLORS.serviceQuality },
  { key: "resolution_rate", label: "Resolution Rate", shortLabel: "Resolution", icon: <CheckCircle className="h-3.5 w-3.5" style={{ color: METRIC_COLORS.resolutionRate }} />, color: METRIC_COLORS.resolutionRate },
  { key: "efficiency", label: "Efficiency", shortLabel: "Efficiency", icon: <Zap className="h-3.5 w-3.5" style={{ color: METRIC_COLORS.efficiency }} />, color: METRIC_COLORS.efficiency },
];

type StatusFilter = "all" | "live" | "finalized";

const STATUS_OPTIONS: { value: StatusFilter; label: string; icon?: ReactNode }[] = [
  { value: "all", label: "All Status" },
  { value: "live", label: "Live", icon: <Radio className="w-3 h-3 text-green-500" /> },
  { value: "finalized", label: "Finalized", icon: <CheckCircle className="w-3 h-3 text-blue-500" /> },
];

const formatScorePercentage = (value: number) =>
  value > 0 ? `${Math.round((value / 10) * 100)}%` : "—";

const pillClass = (active: boolean) =>
  `flex h-8 shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full border px-2.5 text-xs ring-offset-background focus:outline-none focus:ring-2 focus:ring-ring focus:ring-offset-1 transition-colors ${
    active
      ? "border-primary/30 bg-primary/5 text-foreground"
      : "border-input bg-card text-muted-foreground hover:bg-muted"
  }`;
const ROW_BADGE = "ml-auto max-w-[9rem] truncate px-1 py-0 text-[10px]";
const selectionLabel = (labels: string[]) =>
  labels.length > 1 ? `${labels.length} selected` : labels[0];

const Transcripts = () => {
  const location = useLocation();
  const navigate = useNavigate();
  const { toast } = useToast();
  const searchParams = new URLSearchParams(location.search);
  const { agents } = useAgentsList();

  const [selectedTranscript, setSelectedTranscript] = useState<Transcript | null>(null);
  const [isModalOpen, setIsModalOpen] = useState(false);
  const [isLiveTranscriptSelected, setIsLiveTranscriptSelected] = useState(false);
  // Conversations finalized from this page. The live list can be websocket-driven, where a row
  // only disappears once the server announces it — until then it would still read as live.
  // The value says whether the finalize skipped the analysis.
  const [locallyFinalized, setLocallyFinalized] = useState<Record<string, boolean>>({});
  const [viewMode, setViewMode] = useState<ConversationsViewMode>(() =>
    readConversationsViewMode(searchParams)
  );
  const isSplitView = viewMode === "split";
  // Set when the user backs out of a conversation on a narrow screen, so the split view
  // does not immediately re-select the first row for them.
  const [selectionDismissed, setSelectionDismissed] = useState(false);
  // The deep-link effect must not reopen the dialog while the split view is showing the
  // same conversation inline, but it should not re-run when the view mode flips either.
  const viewModeRef = useRef(viewMode);
  viewModeRef.current = viewMode;
  const [activeTab, setActiveTab] = useState(searchParams.get("sentiment") || "all");
  const {
    topic: supportType,
    subtopic: subtopicFilter,
    topicChoices,
    subtopicChoices,
    setFilter: setTopicFilter,
    changeTopic,
    changeSubtopic,
    matchesTopic,
  } = useTopicFilter(
    topicFromParam(searchParams.get("type")),
    searchParams.get("subtype") || "all",
  );
  const [searchQuery, setSearchQuery] = useState(searchParams.get("query") || "");
  // The value actually sent to the backend. Only updated when the user submits
  // the search (Enter / button) so we never query on partial input.
  const [committedSearch, setCommittedSearch] = useState(searchQuery);
  const [currentPage, setCurrentPage] = useState(
    Math.max(1, parseInt(searchParams.get("page") || "1", 10) || 1)
  );
  const [isUploadDialogOpen, setIsUploadDialogOpen] = useState(false);
  const [orderBy, setOrderBy] = useState("");
  const [sortDirection, setSortDirection] = useState("desc");
  const [selectedAgentId, setSelectedAgentId] = useState(searchParams.get("agent_id") || "all");
  const [replyFilters, setReplyFilters] = useState<ReplyFilters>(() => readReplyFilters(searchParams));
  const [hideEmpty, setHideEmpty] = useState(true);
  const [qualityFilters, setQualityFilters] = useState<QualityFilterState>(NO_QUALITY_FILTERS);

  // Custom attribute filters
  const [customAttrFilters, setCustomAttrFilters] = useState<Record<string, string>>({});
  const [availableAttrKeys, setAvailableAttrKeys] = useState<string[]>([]);
  // Custom attribute keys are served by the analytics API
  const canReadCustomAttributes = useHasPermission("read:dashboard");

  // Derive initial status filter from URL
  const initStatusFilter = (): StatusFilter => {
    const statuses = searchParams.getAll("status");
    if (statuses.includes("finalized")) return "finalized";
    if (statuses.includes("in_progress") && statuses.includes("takeover")) return "live";
    return "all";
  };
  const [statusFilter, setStatusFilter] = useState<StatusFilter>(initStatusFilter);
  const [dateRange, setDateRange] = usePersistedDateRange(lastDaysDateRange(7));

  // Calculate hostility parameters based on sentiment
  const getHostilityParams = (sentiment: string) => {
    return {
      hostility_positive_max: HOSTILITY_POSITIVE_MAX,
      hostility_neutral_max: HOSTILITY_NEUTRAL_MAX
    };
  };

  const hostilityParams = getHostilityParams(activeTab);

  // Build conversation_status from statusFilter
  const conversationStatus = useMemo(() => {
    if (statusFilter === "live") return ["in_progress", "takeover"];
    if (statusFilter === "finalized") return ["finalized"];
    return undefined;
  }, [statusFilter]);

  // Build score filters from quality filter state
  const scoreFilters = useMemo(() => {
    const filters: Record<string, number | undefined> = {};
    for (const metric of QUALITY_METRICS) {
      const level = qualityFilters[metric.key];
      const range = QUALITY_RANGES[level];
      if (range.min !== undefined) filters[`${metric.key}_min`] = range.min;
      if (range.max !== undefined) filters[`${metric.key}_max`] = range.max;
    }
    return Object.keys(filters).length > 0 ? filters : undefined;
  }, [qualityFilters]);

  const activeQualityCount = useMemo(
    () => Object.values(qualityFilters).filter((v) => v !== "all").length,
    [qualityFilters]
  );

  const activeCustomAttrCount = Object.keys(customAttrFilters).length;
  const activeReplyCount = activeReplyFilterCount(replyFilters);

  // Fetch available custom attribute keys when agent changes
  useEffect(() => {
    if (!canReadCustomAttributes) {
      setAvailableAttrKeys([]);
      return;
    }
    // Drop the answer if the agent or access changed while the request was running
    let isOutdated = false;
    const agentId = selectedAgentId !== "all" ? selectedAgentId : undefined;
    fetchCustomAttributeKeys(agentId).then((keys) => {
      if (!isOutdated) setAvailableAttrKeys(keys);
    });
    return () => {
      isOutdated = true;
    };
  }, [selectedAgentId, canReadCustomAttributes]);

  const {
    conversations: wsConversations,
    resyncHint,
    lastConversationUpdate,
  } = useWebSocketDashboardContext();

  const { data, total, loading, error, refetch } = useTranscriptData({
    limit: ITEMS_PER_PAGE,
    skip: (currentPage - 1) * ITEMS_PER_PAGE,
    sentiment: activeTab,
    hostility_positive_max: hostilityParams.hostility_positive_max,
    hostility_neutral_max: hostilityParams.hostility_neutral_max,
    conversation_status: conversationStatus,
    conversation_topics: supportType !== "all" ? [supportType] : undefined,
    conversation_subtopics: subtopicFilter !== "all" ? [subtopicFilter] : undefined,
    order_by: orderBy || undefined,
    sort_direction: orderBy ? sortDirection : undefined,
    agent_id: selectedAgentId !== "all" ? selectedAgentId : undefined,
    scoreFilters,
    replyFilters: replyFilterParams(replyFilters),
    ...toInclusiveDateParams(dateRange),
    exclude_empty: hideEmpty || undefined,
    custom_attributes: activeCustomAttrCount > 0 ? customAttrFilters : undefined,
    search: committedSearch.trim() || undefined,
  });

  const isMobile = useIsMobile();
  const apiTranscripts = Array.isArray(data) ? data : [];
  const apiTotal = typeof total === "number" ? total : apiTranscripts.length;

  // Latest websocket `update` per live conversation, overlaid on its row. The server sends one
  // for every message, so patching rows replaces a list refetch (and skeleton) per message.
  // A freshly fetched page already includes them, so it starts clean.
  const [rowUpdates, setRowUpdates] = useState<Record<string, ConversationDataPayload>>({});
  useEffect(() => {
    setRowUpdates({});
  }, [data]);

  const isLiveFeed =
    statusFilter === "live" && Array.isArray(wsConversations) && wsConversations.length > 0;

  // When statusFilter is "live", use WebSocket dashboard data for real-time updates
  const transcripts = useMemo(() => {
    const base = isLiveFeed ? wsConversations.map(enrichConversationItem) : apiTranscripts;

    if (Object.keys(locallyFinalized).length === 0 && Object.keys(rowUpdates).length === 0) return base;

    return base.map((transcript) => {
      if (!isLiveTranscript(transcript)) return transcript;
      const analysisSkipped = locallyFinalized[transcript.id];
      if (analysisSkipped !== undefined) return asLocallyFinalized(transcript, analysisSkipped);
      const update = rowUpdates[transcript.id];
      return update ? applyConversationUpdate(transcript, update) : transcript;
    });
  }, [isLiveFeed, wsConversations, apiTranscripts, locallyFinalized, rowUpdates]);

  // Read by the websocket effects below, which must fire per event rather than per render.
  const transcriptsRef = useRef(transcripts);
  transcriptsRef.current = transcripts;
  const refetchRef = useRef(refetch);
  refetchRef.current = refetch;
  const statusFilterRef = useRef(statusFilter);
  statusFilterRef.current = statusFilter;
  const committedSearchRef = useRef(committedSearch);
  committedSearchRef.current = committedSearch;
  // Conversations not on the page that already cost one background refetch.
  const lookedUpConversationIdsRef = useRef(new Set<string>());
  // A search query is costly, so live updates rerun it at most every 30 s and one at a time.
  const searchRefetchGateRef = useRef(createSearchRefetchGate());

  // The page fetches each newly committed search itself; live reruns wait from that point,
  // and a rerun still waiting for the previous search is dropped.
  useEffect(() => {
    const gate = searchRefetchGateRef.current;
    if (committedSearch.trim() !== "") gate.markStarted();
    return () => gate.cancelPending();
  }, [committedSearch]);

  useEffect(() => {
    const payload = lastConversationUpdate?.payload;
    const conversationId = payload?.conversation_id != null ? String(payload.conversation_id) : "";
    if (!payload || !conversationId) return;

    if (transcriptsRef.current.some((transcript) => transcript.id === conversationId)) {
      setRowUpdates((prev) => ({
        ...prev,
        [conversationId]: { ...prev[conversationId], ...payload },
      }));
      return;
    }

    // Not on this page: it may be a new conversation, so look once. Only once — a conversation
    // the filters exclude would otherwise refetch the list on each of its messages.
    if (statusFilterRef.current === "finalized") return;
    if (lookedUpConversationIdsRef.current.has(conversationId)) return;

    const refetchSilently = () => refetchRef.current({ silent: true });
    const isSearchActive = committedSearchRef.current.trim() !== "";
    if (isSearchActive) {
      searchRefetchGateRef.current.tryStart(refetchSilently);
    } else {
      void refetchSilently();
    }
    lookedUpConversationIdsRef.current.add(conversationId);
  }, [lastConversationUpdate]);

  const totalCount = isLiveFeed ? wsConversations.length : apiTotal;

  const updateUrlParams = (params: Record<string, string | number | string[] | null>) => {
    const newSearchParams = new URLSearchParams(location.search);

    Object.entries(params).forEach(([key, value]) => {
      if (value === null || value === undefined || value === "") {
        newSearchParams.delete(key);
      } else if (Array.isArray(value)) {
        newSearchParams.delete(key);
        value.forEach(v => {
          if (v) newSearchParams.append(key, v);
        });
      } else {
        newSearchParams.set(key, value.toString());
      }
    });

    navigate({ search: newSearchParams.toString() }, { replace: true });
  };

  const handleConversationModalOpenChange = useCallback(
    (open: boolean) => {
      setIsModalOpen(open);
      if (!open) {
        const next = new URLSearchParams(location.search);
        next.delete("conversation");
        navigate({ search: next.toString() }, { replace: true });
      }
    },
    [location.search, navigate]
  );

  const handleViewModeChange = (mode: ConversationsViewMode) => {
    setViewMode(mode);
    setSelectionDismissed(false);
    try {
      localStorage.setItem(CONVERSATIONS_VIEW_STORAGE_KEY, mode);
    } catch {
      // a blocked localStorage only costs the remembered preference
    }
    // The selection carries across views, but its dialog must not linger behind them.
    setIsModalOpen(false);
    updateUrlParams({ view: mode === "list" ? null : mode });
  };

  const handleStatusFilterChange = (value: string) => {
    if (value === statusFilter) return;
    const v = value as StatusFilter;
    setStatusFilter(v);
    setCurrentPage(1);
    if (v === "live") {
      updateUrlParams({ status: ["in_progress", "takeover"], page: 1 });
    } else if (v === "finalized") {
      updateUrlParams({ status: ["finalized"], page: 1 });
    } else {
      updateUrlParams({ status: null, page: 1 });
    }
  };

  const conversationDeepLinkId = useMemo(() => {
    const raw = new URLSearchParams(location.search).get("conversation");
    const id = raw?.trim();
    return id || null;
  }, [location.search]);

  // Deep link: /transcripts?conversation=<id> (e.g. from notifications)
  useEffect(() => {
    if (!conversationDeepLinkId) return;

    let cancelled = false;
    const id = conversationDeepLinkId;

    void (async () => {
      try {
        const backend = await apiRequest<BackendTranscript>(
          "get",
          `/conversations/${encodeURIComponent(id)}?include_feedback=true`
        );
        if (cancelled) return;
        const transformed = transformTranscript(backend);
        const live = isLiveTranscript(transformed);
        setSelectedTranscript(transformed);
        setIsLiveTranscriptSelected(live);
        if (viewModeRef.current === "list") setIsModalOpen(true);
      } catch {
        if (!cancelled) {
          toast({
            title: "Could not open conversation",
            description:
              "This conversation may not exist or you may not have access.",
            variant: "destructive",
          });
          const next = new URLSearchParams(window.location.search);
          next.delete("conversation");
          navigate(
            { pathname: location.pathname, search: next.toString() },
            { replace: true }
          );
        }
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [conversationDeepLinkId, location.pathname, navigate, toast]);

  const isCallTranscript = (transcript: Transcript) => {
    return Boolean(transcript?.recording_id) || Boolean(transcript?.metadata?.isCall);
  };

  useEffect(() => {
    const params = new URLSearchParams(location.search);

    // Update filter states based on URL
    setActiveTab(params.get("sentiment") || "all");
    setTopicFilter({
      topic: topicFromParam(params.get("type")),
      subtopic: params.get("subtype") || "all",
    });
    setSearchQuery(params.get("query") || "");
    setCurrentPage(
      Math.max(1, parseInt(params.get("page") || "1", 10) || 1)
    );
    setSelectedAgentId(params.get("agent_id") || "all");
    setReplyFilters(readReplyFilters(params));

    const statusValues = params.getAll("status");
    if (statusValues.includes("finalized")) {
      setStatusFilter("finalized");
    } else if (statusValues.includes("in_progress") && statusValues.includes("takeover")) {
      setStatusFilter("live");
    } else {
      setStatusFilter("all");
    }

    setViewMode(readConversationsViewMode(params));
  }, [location.search, setTopicFilter]);

  // Refetch when dashboard WebSocket suggests resync (e.g. finalize with missing ID). Keyed on
  // the hint alone: `refetch` changes with every filter, which already fetches on its own.
  useEffect(() => {
    if (resyncHint > 0) void refetchRef.current({ silent: true });
  }, [resyncHint]);

  // Fetch latest conversation data whenever a conversation detail becomes visible —
  // the dialog in list view, the detail columns in split view.
  useEffect(() => {
    if ((!isModalOpen && !isSplitView) || !selectedTranscript?.id) return;

    let cancelled = false;
    const conversationId = selectedTranscript.id;

    const refreshConversation = async () => {
      try {
        const backend = await conversationService.fetchConversationsTranscriptsAndData(conversationId);
        if (cancelled) return;
        setSelectedTranscript(transformTranscript(backend));
      } catch {
        if (!cancelled) {
          toast({
            title: "Could not refresh",
            description: "Failed to load latest conversation data.",
            variant: "destructive",
          });
        }
      }
    };

    refreshConversation();
    return () => {
      cancelled = true;
    };
  }, [isModalOpen, isSplitView, selectedTranscript?.id]);

  // Handle filter changes
  const handleSentimentChange = (value: string) => {
    setActiveTab(value);
    setCurrentPage(1);

    const hostilityParams = getHostilityParams(value);
    updateUrlParams({
      sentiment: value === "all" ? null : value,
      page: 1,
      hostility_positive_max: hostilityParams.hostility_positive_max,
      hostility_neutral_max: hostilityParams.hostility_neutral_max
    });
  };

  const handleSupportTypeChange = (value: string) => {
    if (value === supportType) return;
    changeTopic(value);
    setCurrentPage(1);
    updateUrlParams({ type: value === "all" ? null : value, subtype: null, page: 1 });
  };

  const handleSubTypeChange = (value: string) => {
    if (value === subtopicFilter) return;
    changeSubtopic(value);
    setCurrentPage(1);
    updateUrlParams({ subtype: value === "all" ? null : value, page: 1 });
  };

  const handleAgentChange = (value: string) => {
    setSelectedAgentId(value);
    setCurrentPage(1);
    updateUrlParams({ agent_id: value === "all" ? null : value, page: 1 });
  };

  const handleSearchChange = (value: string) => {
    setSearchQuery(value);
    // Clearing the input should immediately clear the active search.
    if (value.trim() === "") {
      setCommittedSearch("");
      setCurrentPage(1);
      updateUrlParams({ query: null, page: 1 });
    }
  };

  const handleSearchSubmit = (value: string) => {
    const trimmed = value.trim();
    // Guard against short queries; empty is allowed (clears the search).
    if (trimmed !== "" && trimmed.length < MIN_SEARCH_LENGTH) return;
    setCommittedSearch(trimmed);
    setCurrentPage(1);
    updateUrlParams({ query: trimmed || null, page: 1 });
  };

  const handlePageChange = (newPage: number) => {
    const nextPage = Math.max(1, newPage);
    setCurrentPage(nextPage);
    updateUrlParams({ page: nextPage === 1 ? null : nextPage });
  };

  const applySort = (by: string, dir: string) => {
    setOrderBy(by);
    setSortDirection(dir);
    setCurrentPage(1);
    updateUrlParams({ page: 1 });
  };

  const handleQualityFilter = (key: QualityFilterKey, level: QualityLevel) => {
    setQualityFilters((prev) => ({ ...prev, [key]: level }));
    setCurrentPage(1);
    updateUrlParams({ page: 1 });
  };

  const handleReplyFilters = (next: ReplyFilters) => {
    setReplyFilters(next);
    setCurrentPage(1);
    updateUrlParams({ ...replyFilterParams(next), page: 1 });
  };

  const handleDateRangeChange = (value: DateRange | undefined) => {
    setDateRange(value);
    setCurrentPage(1);
    updateUrlParams({ page: 1 });
  };

  const handleCustomAttrFilter = useCallback((key: string, value: string) => {
    setCustomAttrFilters((prev) => {
      if (value === "") {
        const next = { ...prev };
        delete next[key];
        return next;
      }
      return { ...prev, [key]: value };
    });
    setCurrentPage(1);
    updateUrlParams({ page: 1 });
  }, [updateUrlParams]);

  const clearTypesAndSort = () => {
    setStatusFilter("all");
    changeTopic("all");
    setOrderBy("");
    setSortDirection("desc");
    setCurrentPage(1);
    updateUrlParams({ status: null, type: null, subtype: null, page: 1 });
  };

  const clearQualityAndDetails = () => {
    setQualityFilters(NO_QUALITY_FILTERS);
    setCustomAttrFilters({});
    handleReplyFilters(NO_REPLY_FILTERS);
  };

  const getSortLabel = (): { label: string; dir: string } | null => {
    if (!orderBy) return null;
    const dir = sortDirection === "desc" ? "high to low" : "low to high";
    const sortMap: Record<string, string> = {
      thumbs_down_count: "Thumbs Down",
      thumbs_up_count: "Thumbs Up",
      customer_satisfaction: "Satisfaction",
      quality_of_service: "Quality",
      resolution_rate: "Resolution",
      efficiency: "Efficiency",
      slowest_reply: "Slowest reply",
      total_cost: "Total cost",
    };
    return sortMap[orderBy] ? { label: sortMap[orderBy], dir } : null;
  };

  const activeSort = getSortLabel();
  const shownSubtopic = isLiveFeed ? "all" : subtopicFilter;
  const typesSortCount = [
    statusFilter !== "all",
    supportType !== "all",
    shownSubtopic !== "all",
    activeSort !== null,
  ].filter(Boolean).length;
  const qualityDetailsCount = activeQualityCount + activeReplyCount + activeCustomAttrCount;
  const qualityBadge = selectionLabel(
    QUALITY_METRICS.filter((metric) => qualityFilters[metric.key] !== "all").map(
      (metric) => `${metric.shortLabel} ${qualityFilters[metric.key]}`,
    ),
  );
  const attrBadge = selectionLabel(
    Object.entries(customAttrFilters).map(([key, value]) => `${key}: ${value}`),
  );

  const hasNarrowingFilters = useMemo(
    () =>
      committedSearch.trim() !== "" ||
      activeTab !== "all" ||
      supportType !== "all" ||
      statusFilter !== "all" ||
      selectedAgentId !== "all" ||
      activeQualityCount > 0 ||
      activeCustomAttrCount > 0 ||
      activeReplyCount > 0 ||
      orderBy !== "",
    [
      committedSearch,
      activeTab,
      supportType,
      statusFilter,
      selectedAgentId,
      activeQualityCount,
      activeCustomAttrCount,
      activeReplyCount,
      orderBy,
    ]
  );

  const handleRefreshConversations = () => {
    refetch();
    toast({
      title: "Refreshing",
      description: "Conversations are being refreshed.",
    });
  };

  const filteredTranscripts = isLiveFeed
    ? transcripts.filter((transcript) => matchesTopic(transcript?.metadata))
    : transcripts;

  const pagination = getPaginationMeta(
    totalCount,
    ITEMS_PER_PAGE,
    currentPage
  );
  // API already returns the correct page via skip/limit — no client-side slicing needed
  const paginatedTranscripts = filteredTranscripts;
  const pageItemCount = paginatedTranscripts.length;
  const firstTranscriptId = paginatedTranscripts[0]?.id ?? null;

  // Split view always shows a conversation, so fall back to the first row of the page —
  // unless the user explicitly went back to the list on a narrow screen.
  useEffect(() => {
    if (selectionDismissed) return;
    if (!isSplitView || conversationDeepLinkId || !firstTranscriptId) return;
    updateUrlParams({ conversation: firstTranscriptId });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectionDismissed, isSplitView, conversationDeepLinkId, firstTranscriptId]);

  const handleSelectConversation = (transcript: Transcript) => {
    setSelectionDismissed(false);
    // Show the row's own data straight away — the deep-link effect replaces it with the
    // full record once it lands, and keeps whatever is already loaded for the same id.
    setSelectedTranscript((prev) => (prev?.id === transcript.id ? prev : transcript));
    setIsLiveTranscriptSelected(isLiveTranscript(transcript));

    // Re-selecting the conversation already in the URL leaves the params untouched, so the
    // deep-link effect never fires — open the dialog from the row we already have.
    if (conversationDeepLinkId === transcript.id) {
      if (!isSplitView) setIsModalOpen(true);
      return;
    }
    updateUrlParams({ conversation: transcript.id });
  };

  // Finalizing swaps the live surface for the finalized one in place. Awaited by the detail
  // pane, which keeps its "finalizing" overlay up until this resolves.
  const handleConversationFinalized = useCallback(async (transcriptId: string, result: FinalizeConversationResult) => {
    // Drop the live badge immediately — the row must not keep offering a finished
    // conversation as live while the refreshed data is on its way.
    setLocallyFinalized((prev) => ({ ...prev, [transcriptId]: result.analysisSkipped }));

    try {
      const backend =
        await conversationService.fetchConversationsTranscriptsAndData(transcriptId);
      const transformed = transformTranscript(backend);
      setSelectedTranscript(transformed);
      setIsLiveTranscriptSelected(isLiveTranscript(transformed));
    } catch {
      // The finalize itself succeeded, so fall back to the finalized surface regardless.
      setSelectedTranscript((prev) =>
        prev?.id === transcriptId ? asLocallyFinalized(prev, result.analysisSkipped) : prev
      );
      setIsLiveTranscriptSelected(false);
    }
  }, []);

  const handleClearSelection = () => {
    setSelectionDismissed(true);
    setSelectedTranscript(null);
    setIsLiveTranscriptSelected(false);
    updateUrlParams({ conversation: null });
  };

  const handleTakeOver = async (transcriptId: string): Promise<boolean> => {
    try {
      const success = await conversationService.takeoverConversation(transcriptId);
      if (success) {
        toast({
          title: "Success",
          description: "Successfully took over the conversation",
        });
        refetch();
        if (selectedTranscript && selectedTranscript.id === transcriptId) {
          setSelectedTranscript(prev => prev ? { ...prev, status: "takeover" } : null);
        }
      }
      return success;
    } catch (error) {
      toast({
        title: "Error",
        description: "Failed to take over conversation",
        variant: "destructive",
      });
      return false;
    }
  };

  const getQualityScores = (transcript: Transcript) => {
    const m = transcript.metrics;
    if (!m) return null;
    const scores = [
      { ...QUALITY_METRICS[0], value: m.customerSatisfaction },
      { ...QUALITY_METRICS[1], value: m.serviceQuality },
      { ...QUALITY_METRICS[2], value: m.resolutionRate },
      { ...QUALITY_METRICS[3], value: m.efficiency },
    ];
    // Only show if at least one score is > 0 (i.e. analysis exists)
    if (scores.every((s) => s.value === 0)) return null;
    return scores;
  };

  return (
    <>
          <div
            className={
              isSplitView
                ? "flex h-screen flex-col overflow-hidden p-4 sm:p-6 lg:p-8"
                : "flex-1 p-4 sm:p-6 lg:p-8"
            }
          >
            <div
              className={
                isSplitView
                  ? "mx-auto flex h-full w-full min-h-0 max-w-[1800px] flex-col gap-4"
                  : "max-w-7xl mx-auto space-y-4 w-full"
              }
            >
              <div className={isSplitView ? "shrink-0 space-y-4" : "space-y-4"}>
              {/* Top row: Title/Upload | Agent, Date Range, Search */}
              <div className="flex flex-col gap-4 sm:flex-row sm:items-start sm:justify-between sm:flex-wrap">
                <div className="min-w-0">
                  <div className="flex items-center gap-3">
                    <h1 className="text-2xl md:text-3xl font-bold mb-1 animate-fade-down">
                      Conversations
                    </h1>
                    <Button
                      onClick={() => setIsUploadDialogOpen(true)}
                      variant="outline"
                      size="sm"
                    >
                      <Upload className="w-4 h-4" />
                      Upload
                    </Button>
                  </div>
                  <p className="text-sm md:text-base text-muted-foreground animate-fade-up">
                    Review and analyze your conversation transcripts
                  </p>
                </div>
                <div className="flex flex-col sm:flex-row gap-2 sm:gap-4 w-full sm:w-auto">
                  <Select value={selectedAgentId} onValueChange={handleAgentChange}>
                    <SelectTrigger className="w-full sm:w-[180px] bg-card">
                      <SelectValue placeholder="All Agents" />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="all">All Agents</SelectItem>
                      {agents.map((agent) => (
                        <SelectItem key={agent.id} value={agent.id}>
                          {agent.name}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                  <DateRangePicker value={dateRange} onChange={handleDateRangeChange} />
                  <SearchInput
                    value={searchQuery}
                    onChange={handleSearchChange}
                    onSearch={handleSearchSubmit}
                    minLength={MIN_SEARCH_LENGTH}
                    placeholder="Search conversations..."
                    className="sm:w-[420px]"
                  />
                  <ConversationsViewSwitch
                    value={viewMode}
                    onChange={handleViewModeChange}
                    className="self-start sm:self-auto"
                  />
                </div>
              </div>

              {/* Filter bar */}
              <div className="flex w-full flex-wrap items-center gap-x-1.5 gap-y-2 rounded-3xl bg-card dark:bg-zinc-900 border border-border px-3 py-2 sm:py-1.5 shadow-sm">
                <Tabs
                  value={activeTab}
                  className="min-w-0"
                  onValueChange={handleSentimentChange}
                >
                  <TabsList className="flex-wrap justify-start gap-1">
                    <TabsTrigger value="all" className="flex items-center gap-1.5 text-xs">
                      <CheckCircle className="w-3.5 h-3.5" />
                      All
                    </TabsTrigger>
                    <TabsTrigger value="positive" className="flex items-center gap-1.5 text-xs">
                      <CheckCircle className="w-3.5 h-3.5 text-green-500" />
                      Positive
                    </TabsTrigger>
                    <TabsTrigger value="neutral" className="flex items-center gap-1.5 text-xs">
                      <MinusCircle className="w-3.5 h-3.5 text-yellow-500" />
                      Neutral
                    </TabsTrigger>
                    <TabsTrigger value="negative" className="flex items-center gap-1.5 text-xs">
                      <AlertCircle className="w-3.5 h-3.5 text-orange-400" />
                      Bad
                    </TabsTrigger>
                  </TabsList>
                </Tabs>

                <div className="ml-auto flex flex-wrap items-center justify-end gap-1.5 max-sm:w-full">
                  <DropdownMenu>
                    <DropdownMenuTrigger asChild>
                      <button
                        type="button"
                        aria-label={`Types & Sort${typesSortCount > 0 ? `, ${typesSortCount} active` : ""}`}
                        className={`${pillClass(typesSortCount > 0)} max-sm:flex-auto`}
                      >
                        <ArrowUpDown className="h-3.5 w-3.5 shrink-0" />
                        <span>Types & Sort</span>
                        {typesSortCount > 0 && (
                          <span className="flex h-4 min-w-[16px] items-center justify-center rounded-full bg-primary px-1 text-[10px] font-medium text-primary-foreground">
                            {typesSortCount}
                          </span>
                        )}
                        <ChevronDown className="h-3 w-3 shrink-0 opacity-50" />
                      </button>
                    </DropdownMenuTrigger>
                    <DropdownMenuContent
                      align={isMobile ? "start" : "end"}
                      className="min-w-[12rem]"
                    >
                      <DropdownMenuSub>
                        <DropdownMenuSubTrigger className="flex items-center gap-2">
                          <span className="shrink-0">Status</span>
                          {statusFilter !== "all" && (
                            <Badge variant="outline" className={ROW_BADGE}>
                              {STATUS_OPTIONS.find((option) => option.value === statusFilter)?.label}
                            </Badge>
                          )}
                        </DropdownMenuSubTrigger>
                        <FilterSubContent>
                          {STATUS_OPTIONS.map((option) => (
                            <DropdownMenuItem
                              key={option.value}
                              onClick={() => handleStatusFilterChange(option.value)}
                            >
                              {option.icon ? (
                                <span className="flex items-center gap-1.5">
                                  {option.icon}
                                  {option.label}
                                </span>
                              ) : (
                                option.label
                              )}
                              {statusFilter === option.value && <span className="ml-auto pl-2">✓</span>}
                            </DropdownMenuItem>
                          ))}
                        </FilterSubContent>
                      </DropdownMenuSub>
                      <DropdownMenuSub>
                        <DropdownMenuSubTrigger className="flex items-center gap-2">
                          <span className="shrink-0">Topic</span>
                          {supportType !== "all" && (
                            <Badge variant="outline" className={ROW_BADGE}>
                              {supportType}
                            </Badge>
                          )}
                        </DropdownMenuSubTrigger>
                        <FilterSubContent className="max-w-[16rem] max-md:max-w-[14rem]">
                          <div className="max-h-64 overflow-y-auto">
                            <DropdownMenuItem onClick={() => handleSupportTypeChange("all")}>
                              <span className="truncate">All Topics</span>
                              {supportType === "all" && <span className="ml-auto pl-2">✓</span>}
                            </DropdownMenuItem>
                            {topicChoices.map((option) => (
                              <DropdownMenuItem
                                key={option.name}
                                onClick={() => handleSupportTypeChange(option.name)}
                              >
                                <span className="truncate" title={option.name}>
                                  {option.name}
                                </span>
                                {supportType === option.name && <span className="ml-auto pl-2">✓</span>}
                              </DropdownMenuItem>
                            ))}
                          </div>
                          {subtopicChoices.length > 0 && (
                            <>
                              <DropdownMenuSeparator />
                              <DropdownMenuSub>
                                <DropdownMenuSubTrigger className="flex items-center gap-2" disabled={isLiveFeed}>
                                  <span className="shrink-0">Sub-topic</span>
                                  {shownSubtopic !== "all" && (
                                    <Badge variant="outline" className={ROW_BADGE}>
                                      {shownSubtopic}
                                    </Badge>
                                  )}
                                </DropdownMenuSubTrigger>
                                <FilterSubContent className="max-w-[16rem] max-md:max-w-[14rem]">
                                  <div className="max-h-64 overflow-y-auto">
                                    <DropdownMenuItem onClick={() => handleSubTypeChange("all")}>
                                      <span className="truncate">All Sub-topics</span>
                                      {shownSubtopic === "all" && <span className="ml-auto pl-2">✓</span>}
                                    </DropdownMenuItem>
                                    {subtopicChoices.map((subtopic) => (
                                      <DropdownMenuItem
                                        key={subtopic}
                                        onClick={() => handleSubTypeChange(subtopic)}
                                      >
                                        <span className="truncate" title={subtopic}>
                                          {subtopic}
                                        </span>
                                        {shownSubtopic === subtopic && <span className="ml-auto pl-2">✓</span>}
                                      </DropdownMenuItem>
                                    ))}
                                  </div>
                                </FilterSubContent>
                              </DropdownMenuSub>
                            </>
                          )}
                        </FilterSubContent>
                      </DropdownMenuSub>
                      <DropdownMenuSub>
                        <DropdownMenuSubTrigger className="flex items-center gap-2">
                          <span className="shrink-0">Sort by</span>
                          {activeSort && (
                            <Badge variant="outline" className={ROW_BADGE}>
                              {activeSort.label}, {activeSort.dir}
                            </Badge>
                          )}
                        </DropdownMenuSubTrigger>
                        <FilterSubContent className="min-w-[10rem]">
                          {activeSort && (
                            <DropdownMenuItem
                              onClick={() => {
                                setOrderBy("");
                                setSortDirection("desc");
                                setCurrentPage(1);
                                updateUrlParams({ page: 1 });
                              }}
                              className="text-muted-foreground"
                            >
                              Clear sort
                            </DropdownMenuItem>
                          )}
                          <DropdownMenuSub>
                            <DropdownMenuSubTrigger className="flex items-center gap-2">
                              <ThumbsDown className="h-4 w-4 text-red-600 dark:text-red-400" />
                              Thumbs Down
                            </DropdownMenuSubTrigger>
                            <FilterSubContent>
                              <DropdownMenuItem onClick={() => applySort("thumbs_down_count", "desc")}>
                                High to low
                              </DropdownMenuItem>
                              <DropdownMenuItem onClick={() => applySort("thumbs_down_count", "asc")}>
                                Low to high
                              </DropdownMenuItem>
                            </FilterSubContent>
                          </DropdownMenuSub>
                          <DropdownMenuSub>
                            <DropdownMenuSubTrigger className="flex items-center gap-2">
                              <ThumbsUp className="h-4 w-4 text-green-600 dark:text-green-400" />
                              Thumbs Up
                            </DropdownMenuSubTrigger>
                            <FilterSubContent>
                              <DropdownMenuItem onClick={() => applySort("thumbs_up_count", "desc")}>
                                High to low
                              </DropdownMenuItem>
                              <DropdownMenuItem onClick={() => applySort("thumbs_up_count", "asc")}>
                                Low to high
                              </DropdownMenuItem>
                            </FilterSubContent>
                          </DropdownMenuSub>
                          <DropdownMenuSub>
                            <DropdownMenuSubTrigger className="flex items-center gap-2">
                              <SmileIcon className="h-4 w-4" style={{ color: METRIC_COLORS.satisfaction }} />
                              Customer Satisfaction
                            </DropdownMenuSubTrigger>
                            <FilterSubContent>
                              <DropdownMenuItem onClick={() => applySort("customer_satisfaction", "desc")}>
                                High to low
                              </DropdownMenuItem>
                              <DropdownMenuItem onClick={() => applySort("customer_satisfaction", "asc")}>
                                Low to high
                              </DropdownMenuItem>
                            </FilterSubContent>
                          </DropdownMenuSub>
                          <DropdownMenuSub>
                            <DropdownMenuSubTrigger className="flex items-center gap-2">
                              <Award className="h-4 w-4" style={{ color: METRIC_COLORS.serviceQuality }} />
                              Quality of Service
                            </DropdownMenuSubTrigger>
                            <FilterSubContent>
                              <DropdownMenuItem onClick={() => applySort("quality_of_service", "desc")}>
                                High to low
                              </DropdownMenuItem>
                              <DropdownMenuItem onClick={() => applySort("quality_of_service", "asc")}>
                                Low to high
                              </DropdownMenuItem>
                            </FilterSubContent>
                          </DropdownMenuSub>
                          <DropdownMenuSub>
                            <DropdownMenuSubTrigger className="flex items-center gap-2">
                              <CheckCircle className="h-4 w-4" style={{ color: METRIC_COLORS.resolutionRate }} />
                              Resolution Rate
                            </DropdownMenuSubTrigger>
                            <FilterSubContent>
                              <DropdownMenuItem onClick={() => applySort("resolution_rate", "desc")}>
                                High to low
                              </DropdownMenuItem>
                              <DropdownMenuItem onClick={() => applySort("resolution_rate", "asc")}>
                                Low to high
                              </DropdownMenuItem>
                            </FilterSubContent>
                          </DropdownMenuSub>
                          <DropdownMenuSub>
                            <DropdownMenuSubTrigger className="flex items-center gap-2">
                              <Zap className="h-4 w-4" style={{ color: METRIC_COLORS.efficiency }} />
                              Efficiency
                            </DropdownMenuSubTrigger>
                            <FilterSubContent>
                              <DropdownMenuItem onClick={() => applySort("efficiency", "desc")}>
                                High to low
                              </DropdownMenuItem>
                              <DropdownMenuItem onClick={() => applySort("efficiency", "asc")}>
                                Low to high
                              </DropdownMenuItem>
                            </FilterSubContent>
                          </DropdownMenuSub>
                          {(
                            [
                              ["slowest_reply", "Slowest reply", <Timer key="icon" className="h-4 w-4 text-amber-600 dark:text-amber-400" />],
                              ["total_cost", "Total cost", <CircleDollarSign key="icon" className="h-4 w-4 text-muted-foreground" />],
                            ] as const
                          ).map(([field, label, icon]) => (
                            <DropdownMenuSub key={field}>
                              <DropdownMenuSubTrigger className="flex items-center gap-2">
                                {icon}
                                {label}
                              </DropdownMenuSubTrigger>
                              <FilterSubContent>
                                <DropdownMenuItem onClick={() => applySort(field, "desc")}>
                                  High to low
                                </DropdownMenuItem>
                                <DropdownMenuItem onClick={() => applySort(field, "asc")}>
                                  Low to high
                                </DropdownMenuItem>
                              </FilterSubContent>
                            </DropdownMenuSub>
                          ))}
                        </FilterSubContent>
                      </DropdownMenuSub>
                      <DropdownMenuSeparator />
                      <DropdownMenuItem
                        disabled={typesSortCount === 0}
                        onSelect={clearTypesAndSort}
                        className="text-muted-foreground"
                      >
                        Clear all
                      </DropdownMenuItem>
                    </DropdownMenuContent>
                  </DropdownMenu>

                  <DropdownMenu>
                    <DropdownMenuTrigger asChild>
                      <button
                        type="button"
                        aria-label={`Quality & Details${qualityDetailsCount > 0 ? `, ${qualityDetailsCount} active` : ""}`}
                        className={`${pillClass(qualityDetailsCount > 0)} max-sm:flex-auto`}
                      >
                        <SlidersHorizontal className="h-3.5 w-3.5 shrink-0" />
                        <span>Quality & Details</span>
                        {qualityDetailsCount > 0 && (
                          <span className="flex h-4 min-w-[16px] items-center justify-center rounded-full bg-primary px-1 text-[10px] font-medium text-primary-foreground">
                            {qualityDetailsCount}
                          </span>
                        )}
                        <ChevronDown className="h-3 w-3 shrink-0 opacity-50" />
                      </button>
                    </DropdownMenuTrigger>
                    <DropdownMenuContent
                      align={isMobile ? "start" : "end"}
                      className="min-w-[12rem]"
                    >
                      <DropdownMenuSub>
                        <DropdownMenuSubTrigger className="flex items-center gap-2">
                          <span className="shrink-0">Quality</span>
                          {qualityBadge && (
                            <Badge variant="outline" className={ROW_BADGE}>
                              {qualityBadge}
                            </Badge>
                          )}
                        </DropdownMenuSubTrigger>
                        <FilterSubContent className="min-w-[12rem]">
                          {activeQualityCount > 0 && (
                            <DropdownMenuItem
                              onClick={() => {
                                setQualityFilters(NO_QUALITY_FILTERS);
                                setCurrentPage(1);
                                updateUrlParams({ page: 1 });
                              }}
                              className="text-muted-foreground"
                            >
                              Clear quality filters
                            </DropdownMenuItem>
                          )}
                          {QUALITY_METRICS.map((metric) => (
                            <DropdownMenuSub key={metric.key}>
                              <DropdownMenuSubTrigger className="flex items-center gap-2">
                                {metric.icon}
                                {metric.label}
                                {qualityFilters[metric.key] !== "all" && (
                                  <Badge variant="outline" className="ml-auto text-[10px] px-1 py-0">
                                    {qualityFilters[metric.key]}
                                  </Badge>
                                )}
                              </DropdownMenuSubTrigger>
                              <FilterSubContent>
                                <DropdownMenuItem onClick={() => handleQualityFilter(metric.key, "all")}>
                                  All {qualityFilters[metric.key] === "all" && "\u2713"}
                                </DropdownMenuItem>
                                <DropdownMenuItem onClick={() => handleQualityFilter(metric.key, "low")}>
                                  Low (0-30%) {qualityFilters[metric.key] === "low" && "\u2713"}
                                </DropdownMenuItem>
                                <DropdownMenuItem onClick={() => handleQualityFilter(metric.key, "medium")}>
                                  Medium (40-60%) {qualityFilters[metric.key] === "medium" && "\u2713"}
                                </DropdownMenuItem>
                                <DropdownMenuItem onClick={() => handleQualityFilter(metric.key, "high")}>
                                  High (70-100%) {qualityFilters[metric.key] === "high" && "\u2713"}
                                </DropdownMenuItem>
                              </FilterSubContent>
                            </DropdownMenuSub>
                          ))}
                        </FilterSubContent>
                      </DropdownMenuSub>

                      <RepliesFilterChip
                        filters={replyFilters}
                        onChange={handleReplyFilters}
                        toolScope={{
                          agent_id: selectedAgentId !== "all" ? selectedAgentId : undefined,
                          ...toInclusiveDateParams(dateRange),
                        }}
                      />

                      {availableAttrKeys.length > 0 && (
                        <DropdownMenuSub>
                          <DropdownMenuSubTrigger className="flex items-center gap-2">
                            <span className="shrink-0">Attributes</span>
                            {attrBadge && (
                              <Badge variant="outline" className={ROW_BADGE}>
                                {attrBadge}
                              </Badge>
                            )}
                          </DropdownMenuSubTrigger>
                          <FilterSubContent className="min-w-[12rem]">
                            {activeCustomAttrCount > 0 && (
                              <DropdownMenuItem
                                onClick={() => {
                                  setCustomAttrFilters({});
                                  setCurrentPage(1);
                                  updateUrlParams({ page: 1 });
                                }}
                                className="text-muted-foreground"
                              >
                                Clear attribute filters
                              </DropdownMenuItem>
                            )}
                            {availableAttrKeys.map((attrKey) => (
                              <DropdownMenuSub key={attrKey}>
                                <DropdownMenuSubTrigger className="flex items-center gap-2">
                                  <Tag className="h-3.5 w-3.5 text-muted-foreground" />
                                  {attrKey}
                                  {customAttrFilters[attrKey] && (
                                    <Badge variant="outline" className="ml-auto text-[10px] px-1 py-0">
                                      {customAttrFilters[attrKey]}
                                    </Badge>
                                  )}
                                </DropdownMenuSubTrigger>
                                <FilterSubContent>
                                  <DropdownMenuItem onClick={() => handleCustomAttrFilter(attrKey, "")}>
                                    All {!customAttrFilters[attrKey] && "\u2713"}
                                  </DropdownMenuItem>
                                  {/* Values are entered as text - user types the value they want to filter by */}
                                  <div className="px-2 py-1.5">
                                    <input
                                      type="text"
                                      placeholder={`Filter by ${attrKey}...`}
                                      defaultValue={customAttrFilters[attrKey] || ""}
                                      className="w-full rounded border border-input px-2 py-1 text-xs focus:outline-none focus:ring-1 focus:ring-ring"
                                      onKeyDown={(e) => {
                                        if (e.key === "Enter") {
                                          handleCustomAttrFilter(attrKey, (e.target as HTMLInputElement).value);
                                        }
                                      }}
                                    />
                                  </div>
                                </FilterSubContent>
                              </DropdownMenuSub>
                            ))}
                          </FilterSubContent>
                        </DropdownMenuSub>
                      )}
                      <DropdownMenuSeparator />
                      <DropdownMenuItem
                        disabled={qualityDetailsCount === 0}
                        onSelect={clearQualityAndDetails}
                        className="text-muted-foreground"
                      >
                        Clear all
                      </DropdownMenuItem>
                    </DropdownMenuContent>
                  </DropdownMenu>

                  <button
                    type="button"
                    aria-pressed={hideEmpty}
                    onClick={() => {
                      setHideEmpty(!hideEmpty);
                      setCurrentPage(1);
                      updateUrlParams({ page: 1 });
                    }}
                    className={pillClass(hideEmpty)}
                  >
                    <EyeOff className="h-3.5 w-3.5 shrink-0" />
                    <span>Hide empty</span>
                  </button>
                  <Tooltip>
                    <TooltipTrigger asChild>
                      <Button
                        variant="outline"
                        size="icon"
                        className="h-8 w-8 shrink-0 rounded-full"
                        onClick={handleRefreshConversations}
                        disabled={loading}
                        aria-label="Refresh conversations"
                      >
                        <RefreshCw
                          className={`h-3.5 w-3.5 ${loading ? "animate-spin" : ""}`}
                          aria-hidden
                        />
                      </Button>
                    </TooltipTrigger>
                    <TooltipContent>
                      <p>Refresh conversations</p>
                    </TooltipContent>
                  </Tooltip>
                </div>
              </div>
              </div>

              {isSplitView ? (
                <ConversationsWorkspace
                  className="flex-1"
                  transcripts={paginatedTranscripts}
                  loading={loading}
                  error={error}
                  selectedTranscript={selectedTranscript}
                  selectedId={conversationDeepLinkId}
                  isLiveSelected={isLiveTranscriptSelected}
                  onSelect={handleSelectConversation}
                  onClearSelection={handleClearSelection}
                  agentName={
                    selectedAgentId !== "all"
                      ? agents.find((a) => a.id === selectedAgentId)?.name
                      : undefined
                  }
                  total={totalCount}
                  page={pagination.safePage}
                  pageSize={ITEMS_PER_PAGE}
                  onPageChange={handlePageChange}
                  hasNarrowingFilters={hasNarrowingFilters}
                  refetchConversations={refetch}
                  onTakeOver={handleTakeOver}
                  onConversationFinalized={handleConversationFinalized}
                  sortedBy={orderBy}
                />
              ) : (
                <>
              <Card className="divide-y divide-border bg-card dark:bg-zinc-900 shadow-sm rounded-lg overflow-hidden">
                {loading ? (
                  <PageListSkeleton variant="conversation" rows={6} bordered={false} />
                ) : error ? (
                  <p className="text-center text-red-500 p-6">
                    Error loading transcripts. Please try again.
                  </p>
                ) : paginatedTranscripts.length > 0 ? (
                  paginatedTranscripts.map((transcript) => {
                    const qualityScores = getQualityScores(transcript);
                    return (
                    <div
                      key={transcript.id}
                      onClick={() => handleSelectConversation(transcript)}
                      className="p-4 sm:p-6 cursor-pointer transition-colors hover:bg-muted/80"
                    >
                      <div className="flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between">
                      <div className="flex min-w-0 items-start gap-3 sm:gap-4">
                        <div className="mt-0.5 flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-primary/5">
                          {isCallTranscript(transcript) ? (
                            <PlayCircle className="w-5 h-5 text-primary" />
                          ) : (
                            <MessageSquare className="w-5 h-5 text-primary" />
                          )}
                        </div>
                        <div className="min-w-0">
                          <div className="flex items-center gap-2 flex-wrap">
                            <h3 className="font-semibold">
                              {isCallTranscript(transcript) ? "Call" : "Chat"} #
                              {(transcript?.metadata?.title ?? "----").slice(-4) || "Untitled"}
                              {/* A conversation that was never analyzed has no topic, only the "Unknown" default */}
                              {!isFinalizedWithoutAnalysis(transcript) && (
                                <>
                                  {" - "}
                                  {topicLabel(
                                    transcript?.metadata?.topic ?? "",
                                    transcript?.metadata?.subtopic,
                                  )}
                                </>
                              )}
                            </h3>
                            {isLiveTranscript(transcript) && (
                              <Badge variant="outline" className="bg-green-50 dark:bg-green-500/15 text-green-700 dark:text-green-400 border-green-200 dark:border-green-500/30 flex items-center gap-1 animate-pulse">
                                <Radio className="w-3 h-3" />
                                <span>Live</span>
                              </Badge>
                            )}
                          </div>
                          <div className="mt-1 flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
                            <span>Duration: {formatDuration(transcript?.metadata?.duration ?? 0)}</span>
                            {replySortValue(transcript, orderBy) && (
                              <>
                                <span className="hidden sm:inline h-3 w-px bg-muted" aria-hidden />
                                <span className="text-foreground tabular-nums">
                                  {replySortValue(transcript, orderBy)}
                                </span>
                              </>
                            )}
                            <span className="hidden sm:inline h-3 w-px bg-muted" aria-hidden />
                            <span>
                              {transcript?.timestamp
                                ? formatDateTime(transcript.timestamp)
                                : "N/A"}
                            </span>
                          </div>
                          {/* Quality score badges */}
                          {qualityScores && (
                            <div className="flex items-center gap-1.5 mt-2 flex-wrap">
                              {qualityScores.map((s) => (
                                <Tooltip key={s.key}>
                                  <TooltipTrigger asChild>
                                    <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full border border-border bg-muted text-[11px] font-medium text-muted-foreground">
                                      {s.icon}
                                      {formatScorePercentage(s.value)}
                                    </span>
                                  </TooltipTrigger>
                                  <TooltipContent side="bottom" className="text-xs">
                                    {s.label}: {formatScorePercentage(s.value)}
                                  </TooltipContent>
                                </Tooltip>
                              ))}
                            </div>
                          )}
                          {/* Custom attribute badges */}
                          {transcript.custom_attributes && Object.keys(transcript.custom_attributes).length > 0 && (
                            <div className="flex items-center gap-1.5 mt-1.5 flex-wrap">
                              {Object.entries(transcript.custom_attributes).map(([key, value]) => (
                                <span
                                  key={key}
                                  className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full border border-border bg-muted text-[11px] font-medium text-muted-foreground"
                                >
                                  <Tag className="h-3 w-3 text-muted-foreground" />
                                  {key}: {String(value)}
                                </span>
                              ))}
                            </div>
                          )}
                        </div>
                      </div>
                        <div className="mt-1 flex items-center justify-between gap-2 sm:mt-0 sm:shrink-0 sm:flex-col sm:items-end">
                          {/* Sentiment badge */}
                          <SentimentBadge
                            sentiment={transcript ? getEffectiveSentiment(transcript) : "Unknown"}
                          />
                          {/* Thumbs + supervisor feedback */}
                          <div className="flex items-center gap-2">
                            {transcript?.feedback && transcript.feedback.length > 0 && (() => {
                              const latestFeedback = transcript.feedback[transcript.feedback.length - 1];
                              const isGoodFeedback = latestFeedback.feedback === "good";
                              const message = latestFeedback.feedback_message?.trim() || "";
                              const tooltipText = message
                                ? `Supervisor feedback: ${message}`
                                : "Supervisor feedback.";
                              return (
                                <Tooltip>
                                  <TooltipTrigger asChild>
                                    <span className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-full border text-[11px] font-medium cursor-default ${isGoodFeedback ? "bg-emerald-50 dark:bg-emerald-500/15 text-emerald-700 dark:text-emerald-400 border-emerald-200 dark:border-emerald-500/30" : "bg-rose-50 dark:bg-rose-500/15 text-rose-600 dark:text-rose-400 border-rose-200 dark:border-rose-500/30"}`}>
                                      {isGoodFeedback ? (
                                        <ThumbsUp className="w-3 h-3 shrink-0" />
                                      ) : (
                                        <ThumbsDown className="w-3 h-3 shrink-0" />
                                      )}
                                      Reviewed
                                    </span>
                                  </TooltipTrigger>
                                  <TooltipContent>{tooltipText}</TooltipContent>
                                </Tooltip>
                              );
                            })()}
                            <div className="flex items-center gap-0.5 text-xs text-muted-foreground">
                              <ThumbsUp className={`w-3.5 h-3.5 shrink-0 ${(transcript?.thumbs_up_count ?? 0) > 0 ? "text-emerald-500" : "text-zinc-300"}`} />
                              <span className="tabular-nums min-w-[12px] text-center">{transcript?.thumbs_up_count ?? 0}</span>
                            </div>
                            <div className="flex items-center gap-0.5 text-xs text-muted-foreground">
                              <ThumbsDown className={`w-3.5 h-3.5 shrink-0 ${(transcript?.thumbs_down_count ?? 0) > 0 ? "text-rose-400" : "text-zinc-300"}`} />
                              <span className="tabular-nums min-w-[12px] text-center">{transcript?.thumbs_down_count ?? 0}</span>
                            </div>
                          </div>
                        </div>
                      </div>
                    </div>
                    );
                  })
                ) : (
                  <div className="flex flex-col items-center justify-center py-16 gap-4 text-center">
                    <div className="rounded-full bg-muted p-4">
                      <MessageSquare className="h-12 w-12 text-muted-foreground" />
                    </div>
                    <h3 className="font-medium text-lg">
                      {hasNarrowingFilters
                        ? "No conversations match your filters"
                        : "No transcripts yet"}
                    </h3>
                    <p className="text-sm text-muted-foreground max-w-sm px-4">
                      {hasNarrowingFilters
                        ? "Try adjusting your search or filters to see more results."
                        : "Nothing in this view yet. Try a wider date range or different filters if you expected conversations here."}
                    </p>
                  </div>
                )}
              </Card>

              <PaginationBar
                total={totalCount}
                pageSize={ITEMS_PER_PAGE}
                currentPage={pagination.safePage}
                pageItemCount={pageItemCount}
                onPageChange={handlePageChange}
              />
                </>
              )}
            </div>
          </div>
      <UploadMediaDialog
        isOpen={isUploadDialogOpen}
        onOpenChange={setIsUploadDialogOpen}
      />
      {isLiveTranscriptSelected ? (
        <ActiveConversationDialog
          transcript={selectedTranscript}
          isOpen={isModalOpen}
          onOpenChange={handleConversationModalOpenChange}
          refetchConversations={refetch}
          onTakeOver={handleTakeOver}
          onFinalized={handleConversationFinalized}
        />
      ) : (
        <TranscriptDialog
          transcript={selectedTranscript}
          isOpen={isModalOpen}
          onOpenChange={handleConversationModalOpenChange}
          agentName={
            selectedAgentId !== "all"
              ? agents.find((a) => a.id === selectedAgentId)?.name
              : undefined
          }
        />
      )}
    </>
  );
};

export default Transcripts;
