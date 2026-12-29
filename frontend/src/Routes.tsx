import { createBrowserRouter, Navigate } from "react-router-dom";
import { Outlet, RouterProvider } from "react-router-dom";
import { useCallback, useEffect, useMemo, useState } from "react";
import ProtectedRoute from "@/layout/ProtectedRoute";
import { AppLoader } from "@/components/AppLoader";
import AppLayout from "@/layout/AppLayout";
import { Register } from "@/views/Register";
import { ChangePassword, Login, LoginSsoCallback } from "@/views/Login";
import Index from "@/views/Index";
import Transcripts from "./views/Transcripts";
import Operators from "./views/Operators";
import Analytics from "@/views/Analytics";
import AgentPerformancePage from "@/views/Analytics/pages/AgentPerformancePage";
import NodeAnalyticsPage from "@/views/Analytics/pages/NodeAnalyticsPage";
import LlmUsagePage from "@/views/Analytics/pages/LlmUsagePage";
import ReportedFeedback from "@/views/ReportedFeedback/Index";
import Notifications from "@/views/Notifications";
import Settings from "./views/Settings";
import NotFound from "@/views/NotFound";
import Roles from "@/views/Roles/pages/Roles";
import UserGroups from "@/views/UserGroups/Index";
import Users from "./views/Users/Index";
import GdprConversations from "./views/GdprConversations/Index";
import UserTypes from "./views/UserTypes/pages/UserTypes";
import ApiKeys from "./views/ApiKeys/pages/ApiKeys";
import AppSettings from "./views/AppSettings/Index";
import AIAgents from "./views/AIAgents/Index";
import DataSources from "./views/DataSources/pages/DataSources";
import AuditLogs from "@/views/AuditLogs";
import Unauthorized from "@/views/Unauthorized";
import LlmAnalyst from "@/views/LlmAnalyst/Index";
import LLMProviders from "@/views/LlmProviders/Index";
import FallbackChains from "@/views/FallbackChains/Index";
import AudioProviders from "@/views/AudioProviders/Index";
import FineTune from "@/views/FineTune/Index";
import FineTuneJobDetail from "@/views/FineTune/pages/FineTuneJobDetail";
import LocalFineTune from "@/views/LocalFineTune/Index";
import LocalFineTuneJobDetail from "@/views/LocalFineTune/pages/LocalFineTuneJobDetail";
import BedrockFineTune from "@/views/BedrockFineTune/Index";
import BedrockFineTuneJobDetail from "@/views/BedrockFineTune/pages/BedrockFineTuneJobDetail";
import Tools from "@/views/Tools/Index";
import CreateTool from "@/views/Tools/pages/CreateTool";
import KnowledgeBase from "@/views/KnowledgeBase/Index";
import KnowledgeBaseForm from "@/views/KnowledgeBase/pages/KnowledgeBaseForm";
import MLModels from "@/views/MLModels/Index";
import MLModelDetail from "@/views/MLModels/components/MLModelDetail";
import { FeatureFlags as FeatureFlagsPage } from "./views/Settings/pages/FeatureFlags";
import { Translations } from "./views/Settings/pages/Translations";
import { Languages } from "./views/Settings/pages/Languages";
import { FileManagerFiles } from "./views/Settings/pages/FileManagerFiles";
import { NotificationsSettings } from "./views/Settings/pages/Notifications";
import { Maintenance } from "./views/Settings/pages/Maintenance";
import { FeatureFlags as FeatureFlagKeys } from "@/config/featureFlags";
import FeatureFlagRoute from "@/layout/FeatureFlagRoute";
import { GlobalChat } from "./components/GlobalChat";
import ServerDownPage from "@/components/ServerDownPage";
import { useServerStatus } from "@/context/ServerStatusContext";
import { GmailOAuthCallback } from "./views/DataSources/components/GmailOAuthCallback";
import { Office365OAuthCallback  } from "./views/DataSources/components/Office365OAuthCallback";
import WebhookListPage from "@/views/Webhooks/pages/Webhooks";
import HelpCenterIndex from "@/views/HelpCenter/Index";
import NewTicketPage from "@/views/HelpCenter/pages/NewTicket";
import TicketDetailPage from "@/views/HelpCenter/pages/TicketDetail";
import MCPServersPage from "@/views/MCPServers/pages/MCPServers";
import TemplatesPage from "@/views/Templates/pages/Templates";
import TemplateDetailPage from "@/views/Templates/pages/TemplateDetail";
import TestSuitesIndex from "@/views/TestSuites/Index";
import DatasetsPage from "@/views/TestSuites/pages/DatasetsPage";
import EvaluationsPage from "@/views/TestSuites/pages/EvaluationsPage";
import DatasetDetailPage from "@/views/TestSuites/pages/DatasetDetailPage";
import EvaluationDetailPage from "@/views/TestSuites/pages/EvaluationDetailPage";
import EvaluationEditorPage from "@/views/TestSuites/pages/EvaluationEditorPage";
import WorkflowEvaluationsPage from "@/views/TestSuites/pages/WorkflowEvaluationsPage";
import MLModelEvaluationsPage from "@/views/TestSuites/pages/MLModelEvaluationsPage";
import Privacy from "@/views/Privacy";
import ServerStatusBanner from "@/components/ServerStatusBanner";
import Onboarding from "@/views/Onboarding/pages/Onboarding";
import { getRegistrationStatus } from "@/services/registration";
import { RoutesContext } from "@/context/RoutesContext";
import { WebSocketDashboardProvider } from "@/context/WebSocketDashboardContext";

const getAccessToken = () =>
  typeof window !== "undefined" ? localStorage.getItem("access_token") || "" : "";

const ProtectedLayout = () => {
  const { status, isOffline } = useServerStatus();
  const isDown = isOffline || status.down;

  return (
    <ProtectedRoute>
      <WebSocketDashboardProvider token={getAccessToken()}>
        {isDown ? (
          <ServerDownPage />
        ) : (
          <>
            <Outlet />
            <GlobalChat />
          </>
        )}
      </WebSocketDashboardProvider>
    </ProtectedRoute>
  );
};

export type RegistrationStatus = "loading" | "new" | "existing";

export const RoutesProvider = () => {
  const [registrationStatus, setRegistrationStatus] = useState<RegistrationStatus>("loading");
  const [skipOnboarding, setSkipOnboarding] = useState(false);

  const checkRegistration = useCallback(async () => {
    try {
      const response = await getRegistrationStatus();
      const isNew = Boolean(response?.is_new);
      setRegistrationStatus(isNew ? "new" : "existing");
    } catch (error) {
      setRegistrationStatus("existing");
    }
  }, [setRegistrationStatus]);

  useEffect(() => {
    const skipFlag = localStorage.getItem("skip_onboarding") === "true";
    if (skipFlag) {
      setSkipOnboarding(true);
      setRegistrationStatus("existing");
      return;
    }

    // check the registration status
    checkRegistration();
  }, [checkRegistration]);

  // Lets onboarding be skipped via a "skip-onboarding" window event.
  useEffect(() => {
    const handleSkip = () => setRegistrationStatus("existing");
    window.addEventListener("skip-onboarding", handleSkip);
    return () => window.removeEventListener("skip-onboarding", handleSkip);
  }, []);

  const mainRouter = useMemo(
    () =>
      createBrowserRouter([
        {
          path: "/",
          element: <ProtectedLayout />,
          children: [
            { path: "", element: <Navigate to="/dashboard" replace /> },
            {
              element: <AppLayout />,
              children: [
            { path: "dashboard", element: <Index /> },
            {
              path: "transcripts",
              element: (
                <ProtectedRoute requiredPermissions={["read:conversation"]}>
                  <Transcripts />
                </ProtectedRoute>
              ),
            },
            {
              path: "operators",
              element: (
                <ProtectedRoute requiredPermissions={["read:operator"]}>
                  <Operators />
                </ProtectedRoute>
              ),
            },
            {
              path: "analytics/ai-insights",
              element: (
                <ProtectedRoute requiredPermissions={["read:llm_analyst"]}>
                  <Analytics />
                </ProtectedRoute>
              ),
            },
            {
              path: "analytics/agent-performance",
              element: (
                <ProtectedRoute requiredPermissions={["read:dashboard"]}>
                  <AgentPerformancePage />
                </ProtectedRoute>
              ),
            },
            {
              path: "analytics/node-analytics",
              element: (
                <ProtectedRoute requiredPermissions={["read:dashboard"]}>
                  <NodeAnalyticsPage />
                </ProtectedRoute>
              ),
            },
            {
              path: "analytics/llm-usage",
              element: (
                <FeatureFlagRoute flagKey={FeatureFlagKeys.ANALYTICS.SHOW_COST_PER_CONVERSATION}>
                  <ProtectedRoute requiredPermissions={["read:dashboard"]}>
                    <LlmUsagePage />
                  </ProtectedRoute>
                </FeatureFlagRoute>
              ),
            },
            {
              path: "reported-feedback",
              element: (
                <ProtectedRoute requiredPermissions={["read:conversation"]}>
                  <ReportedFeedback />
                </ProtectedRoute>
              ),
            },
            {
              path: "templates",
              element: (
                <FeatureFlagRoute flagKey={FeatureFlagKeys.FEATURE.TEMPLATE_MARKETPLACE}>
                  <ProtectedRoute requiredPermissions={["read:template"]}>
                    <TemplatesPage />
                  </ProtectedRoute>
                </FeatureFlagRoute>
              ),
            },
            {
              path: "templates/:templateId",
              element: (
                <FeatureFlagRoute flagKey={FeatureFlagKeys.FEATURE.TEMPLATE_MARKETPLACE}>
                  <ProtectedRoute requiredPermissions={["read:template"]}>
                    <TemplateDetailPage />
                  </ProtectedRoute>
                </FeatureFlagRoute>
              ),
            },
            {
              path: "templates/:templateId/review",
              element: (
                <FeatureFlagRoute flagKey={FeatureFlagKeys.FEATURE.TEMPLATE_MARKETPLACE}>
                  <ProtectedRoute requiredPermissions={["approve:template"]}>
                    <TemplateDetailPage review />
                  </ProtectedRoute>
                </FeatureFlagRoute>
              ),
            },
            {
              path: "notifications",
              element: (
                <ProtectedRoute requiredPermissions={["read:dashboard"]}>
                  <Notifications />
                </ProtectedRoute>
              ),
            },
            {
              path: "settings",
              element: <Settings />,
            },
            {
              path: "settings/feature-flags",
              element: (
                <ProtectedRoute requiredPermissions={["read:feature_flag"]}>
                  <FeatureFlagsPage />
                </ProtectedRoute>
              ),
            },
            {
              path: "settings/translations",
              element: (
                <ProtectedRoute requiredPermissions={["read:app_settings"]}>
                  <Translations />
                </ProtectedRoute>
              ),
            },
            {
              path: "settings/languages",
              element: (
                <ProtectedRoute requiredPermissions={["read:app_settings"]}>
                  <Languages />
                </ProtectedRoute>
              ),
            },
            {
              path: "settings/file-manager",
              element: (
                <ProtectedRoute requiredPermissions={["read:file"]}>
                  <FileManagerFiles />
                </ProtectedRoute>
              ),
            },
            {
              path: "settings/notifications",
              element: <NotificationsSettings />,
            },
            {
              path: "settings/maintenance",
              element: (
                <ProtectedRoute requiredPermissions={["write:app_settings"]}>
                  <Maintenance />
                </ProtectedRoute>
              ),
            },
            {
              path: "users",
              element: (
                <ProtectedRoute requiredPermissions={["read:user"]}>
                  <Users />
                </ProtectedRoute>
              ),
            },
            {
              path: "roles",
              element: (
                <ProtectedRoute requiredPermissions={["read:role"]}>
                  <Roles />
                </ProtectedRoute>
              ),
            },
            {
              path: "user-groups",
              element: (
                <ProtectedRoute requiredPermissions={["read:user_group"]}>
                  <UserGroups />
                </ProtectedRoute>
              ),
            },
            {
              path: "admin/gdpr-conversations",
              element: (
                <ProtectedRoute requiredPermissions={["delete:conversation:gdpr"]}>
                  <GdprConversations />
                </ProtectedRoute>
              ),
            },
            {
              path: "llm-analyst",
              element: (
                <ProtectedRoute requiredPermissions={["read:llm_analyst"]}>
                  <LlmAnalyst />
                </ProtectedRoute>
              ),
            },
            {
              path: "llm-providers",
              element: (
                <ProtectedRoute requiredPermissions={["read:llm_provider"]}>
                  <LLMProviders />
                </ProtectedRoute>
              ),
            },
            {
              path: "fallback-chains",
              element: (
                <FeatureFlagRoute flagKey={FeatureFlagKeys.LLM_SETTINGS.SHOW_FALLBACK_CHAINS}>
                  <ProtectedRoute requiredPermissions={["read:llm_provider"]}>
                    <FallbackChains />
                  </ProtectedRoute>
                </FeatureFlagRoute>
              ),
            },
            {
              path: "audio-providers",
              element: (
                <FeatureFlagRoute flagKey={FeatureFlagKeys.LLM_SETTINGS.SHOW_AUDIO_PROVIDERS}>
                  <ProtectedRoute requiredPermissions={["read:llm_provider"]}>
                    <AudioProviders />
                  </ProtectedRoute>
                </FeatureFlagRoute>
              ),
            },
            {
              path: "fine-tune",
              element: (
                <ProtectedRoute requiredPermissions={["*", "read:openai_job"]}>
                  <FineTune />
                </ProtectedRoute>
              ),
            },
            {
              path: "fine-tune/:id",
              element: (
                <ProtectedRoute requiredPermissions={["*", "read:openai_job"]}>
                  <FineTuneJobDetail />
                </ProtectedRoute>
              ),
            },
            {
              path: "bedrock-fine-tune",
              element: (
                <FeatureFlagRoute flagKey={FeatureFlagKeys.LLM_SETTINGS.SHOW_BEDROCK_FINE_TUNE}>
                  <ProtectedRoute requiredPermissions={["*", "read:bedrock_job"]}>
                    <BedrockFineTune />
                  </ProtectedRoute>
                </FeatureFlagRoute>
              ),
            },
            {
              path: "bedrock-fine-tune/:id",
              element: (
                <FeatureFlagRoute flagKey={FeatureFlagKeys.LLM_SETTINGS.SHOW_BEDROCK_FINE_TUNE}>
                  <ProtectedRoute requiredPermissions={["*", "read:bedrock_job"]}>
                    <BedrockFineTuneJobDetail />
                  </ProtectedRoute>
                </FeatureFlagRoute>
              ),
            },
            {
              path: "local-fine-tune",
              element: (
                <FeatureFlagRoute flagKey={FeatureFlagKeys.LLM_SETTINGS.SHOW_LOCAL_FINE_TUNE}>
                  <ProtectedRoute requiredPermissions={["*", "read:local_fine_tuning"]}>
                    <LocalFineTune />
                  </ProtectedRoute>
                </FeatureFlagRoute>
              ),
            },
            {
              path: "local-fine-tune/:id",
              element: (
                <FeatureFlagRoute flagKey={FeatureFlagKeys.LLM_SETTINGS.SHOW_LOCAL_FINE_TUNE}>
                  <ProtectedRoute requiredPermissions={["*", "read:local_fine_tuning"]}>
                    <LocalFineTuneJobDetail />
                  </ProtectedRoute>
                </FeatureFlagRoute>
              ),
            },
            {
              path: "user-types",
              element: (
                <ProtectedRoute requiredPermissions={["read:user_type"]}>
                  <UserTypes />
                </ProtectedRoute>
              ),
            },
            {
              path: "api-keys",
              element: (
                <ProtectedRoute requiredPermissions={["read:api_key"]}>
                  <ApiKeys />
                </ProtectedRoute>
              ),
            },
            {
              path: "ai-agents",
              element: (
                <ProtectedRoute
                  requiredPermissions={["read:workflow", "read:llm_analyst"]}
                >
                  <AIAgents />
                </ProtectedRoute>
              ),
            },
            {
              path: "ai-agents/*",
              element: (
                <ProtectedRoute
                  requiredPermissions={["read:workflow", "read:llm_analyst"]}
                >
                  <AIAgents />
                </ProtectedRoute>
              ),
            },
            {
              path: "tools",
              element: (
                <ProtectedRoute requiredPermissions={["*", "update:app_settings"]}>
                  <Tools />
                </ProtectedRoute>
              ),
            },
            {
              path: "tools/create",
              element: (
                <ProtectedRoute requiredPermissions={["*", "update:app_settings"]}>
                  <CreateTool />
                </ProtectedRoute>
              ),
            },
            {
              path: "tools/edit/:id",
              element: (
                <ProtectedRoute requiredPermissions={["*", "update:app_settings"]}>
                  <CreateTool />
                </ProtectedRoute>
              ),
            },
            {
              path: "data-sources",
              element: (
                <ProtectedRoute requiredPermissions={["read:data_source"]}>
                  <DataSources />
                </ProtectedRoute>
              ),
            },
            {
              path: "audit-logs",
              element: (
                <ProtectedRoute requiredPermissions={["read:audit_log"]}>
                  <AuditLogs />
                </ProtectedRoute>
              ),
            },
            {
              path: "knowledge-base",
              element: (
                <ProtectedRoute requiredPermissions={["*", "update:knowledge_base"]}>
                  <KnowledgeBase />
                </ProtectedRoute>
              ),
            },
            {
              path: "knowledge-base/new",
              element: (
                <ProtectedRoute requiredPermissions={["*", "update:knowledge_base"]}>
                  <KnowledgeBaseForm />
                </ProtectedRoute>
              ),
            },
            {
              path: "knowledge-base/edit/:id",
              element: (
                <ProtectedRoute requiredPermissions={["*", "update:knowledge_base"]}>
                  <KnowledgeBaseForm />
                </ProtectedRoute>
              ),
            },
            {
              path: "ml-models",
              element: (
                <ProtectedRoute requiredPermissions={["*", "update:ml_model"]}>
                  <MLModels />
                </ProtectedRoute>
              ),
            },
            {
              path: "ml-models/:id",
              element: (
                <ProtectedRoute requiredPermissions={["*", "update:ml_model"]}>
                  <MLModelDetail />
                </ProtectedRoute>
              ),
            },
            {
              path: "tests",
              element: (
                <ProtectedRoute requiredPermissions={["test:workflow"]}>
                  <TestSuitesIndex />
                </ProtectedRoute>
              ),
            },
            {
              path: "tests/datasets",
              element: (
                <ProtectedRoute requiredPermissions={["test:workflow"]}>
                  <DatasetsPage />
                </ProtectedRoute>
              ),
            },
            {
              path: "tests/datasets/:datasetId",
              element: (
                <ProtectedRoute requiredPermissions={["test:workflow"]}>
                  <DatasetDetailPage />
                </ProtectedRoute>
              ),
            },
            {
              path: "tests/evaluations",
              element: (
                <ProtectedRoute requiredPermissions={["test:workflow"]}>
                  <EvaluationsPage />
                </ProtectedRoute>
              ),
            },
            {
              path: "tests/evaluations/workflows/:workflowId",
              element: (
                <ProtectedRoute requiredPermissions={["test:workflow"]}>
                  <WorkflowEvaluationsPage />
                </ProtectedRoute>
              ),
            },
            {
              path: "tests/evaluations/new",
              element: (
                <ProtectedRoute requiredPermissions={["test:workflow"]}>
                  <EvaluationEditorPage />
                </ProtectedRoute>
              ),
            },
            {
              path: "tests/evaluations/:evaluationId/edit",
              element: (
                <ProtectedRoute requiredPermissions={["test:workflow"]}>
                  <EvaluationEditorPage />
                </ProtectedRoute>
              ),
            },
            {
              path: "tests/evaluations/:evaluationId",
              element: (
                <ProtectedRoute requiredPermissions={["test:workflow"]}>
                  <EvaluationDetailPage />
                </ProtectedRoute>
              ),
            },
            {
              path: "tests/ml-model-evaluations",
              element: (
                <ProtectedRoute requiredPermissions={["*", "read:ml_model"]}>
                  <MLModelEvaluationsPage />
                </ProtectedRoute>
              ),
            },
            {
              path: "app-settings",
              element: (
                <ProtectedRoute requiredPermissions={["read:app_settings"]}>
                  <AppSettings />
                </ProtectedRoute>
              ),
            },
            {
              path: "webhooks",
              element: (
                <ProtectedRoute requiredPermissions={["read:webhook"]}>
                  <WebhookListPage />
                </ProtectedRoute>
              ),
            },
            {
              path: "help-center",
              element: <HelpCenterIndex />,
            },
            {
              path: "help-center/new",
              element: <NewTicketPage />,
            },
            {
              path: "help-center/:ticketId",
              element: <TicketDetailPage />,
            },
            {
              path: "mcp-servers",
              element: (
                <ProtectedRoute requiredPermissions={["read:mcp_server"]}>
                  <MCPServersPage />
                </ProtectedRoute>
              ),
            },
              ],
            },

            { path: "change-password", element: <ChangePassword /> },
            {
              path: "gauth/callback",
              element: <GmailOAuthCallback />,
            },
          ],
        },
        { path: "login", element: (<><ServerStatusBanner /><Login /></>) },
        { path: "login/sso-callback", element: (<><ServerStatusBanner /><LoginSsoCallback /></>) },
        { path: "register", element: <Register /> },
        { path: "privacy", element: <Privacy /> },
        {
              path: "onboarding",
              element: <Onboarding />,
            },
        { path: "unauthorized", element: <Unauthorized /> },
        { path: "office365/oauth/callback", element: <Office365OAuthCallback />},
        { path: "*", element: <NotFound /> }
      ]),
    [],
  );

  const organizationRouter = useMemo(
    () =>
      createBrowserRouter([
        { path: "onboarding", element: <Onboarding /> },
        { path: "*", element: <Navigate to="/onboarding" replace /> },
      ]),
    [],
  );

  if (registrationStatus === "loading") {
    return <AppLoader />;
  }

  const router = registrationStatus === "new" ? organizationRouter : mainRouter;

  return <RoutesContext.Provider value={{ registrationStatus, skipOnboarding }}>
    <RouterProvider router={router} useTransitions={false} />
  </RoutesContext.Provider>;
};
