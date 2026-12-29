import { useCallback, useEffect, useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Mail, Settings } from "lucide-react";
import toast from "react-hot-toast";
import SlackLogo from "@/assets/slack-logo.png";
import { Button } from "@/components/button";
import { Card } from "@/components/card";
import { ConnectionTestPanel } from "@/components/ConnectionTestPanel";
import { SectionTitle } from "@/components/Heading";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/select";
import { Skeleton } from "@/components/skeleton";
import { CRUDDialog } from "@/components/ui/crud-dialog";
import { FormField } from "@/components/ui/form-field";
import { Input } from "@/components/ui/input";
import {
  CONVERSATION_ALERTS_TYPE,
  disconnectConversationAlert,
  getAppSettingsFormSchemas,
  getConversationAlertSettings,
  saveConversationAlertSetting,
  testConversationAlertConnection,
  type AlertChannel,
  type ConversationAlertSetting,
} from "@/services/appSettings";
import {
  canSubmit,
  isSavedTarget,
  recipientError,
  rowStatus,
  testCovers,
  type AlertTest,
} from "@/views/Settings/helpers/chatAlerts";

const QUERY_KEY = ["conversation-alerts-settings"] as const;
const AGENT_GONE = "This agent was deleted. Choose another one.";

const CHANNELS = {
  slack: {
    name: "Slack",
    icon: <img src={SlackLogo} alt="" className="h-5 w-5 shrink-0" />,
    target: "slack_channel",
    field: "Slack channel",
    placeholder: "#support-alerts",
    hint: "Invite the Slack bot to this channel first.",
  },
  email: {
    name: "Email",
    icon: <Mail className="h-5 w-5 shrink-0 p-px text-muted-foreground" />,
    target: "email_recipients",
    field: "Recipients",
    placeholder: "lead@example.com, support@example.com",
    hint: "Separate addresses with commas.",
  },
} as const;
const CHANNEL_KEYS = Object.keys(CHANNELS) as AlertChannel[];

const STATUS = {
  attention: { label: "Needs attention", className: "font-medium text-amber-700 dark:text-amber-400" },
  checking: { label: "Checking...", className: "text-muted-foreground" },
  connected: { label: "Connected", className: "font-medium text-emerald-700 dark:text-emerald-400" },
};

type FormValues = { to: string; agent: string; limit: string };
type AlertDialog = { id: number; channel: AlertChannel; connected: boolean; open: boolean; test?: AlertTest };

const toFormValues = (channel: AlertChannel, row?: ConversationAlertSetting): FormValues => ({
  to: row?.values[CHANNELS[channel].target] ?? "",
  agent: row?.values.agent_id ?? "",
  limit: String(row?.values.hostility_limit ?? ""),
});

const askServer = async (channel: AlertChannel, to: string): Promise<AlertTest> => {
  const answer = await testConversationAlertConnection(channel, to).catch(() => null);
  if (!answer) return { to, state: "failed", message: "Test failed." };
  return { to, state: answer.success ? "ok" : "failed", message: answer.message };
};

const Hint = ({ children }: { children: string }) => (
  <p className="mt-1.5 text-xs text-muted-foreground">{children}</p>
);

export function ChatAlertsSection() {
  const queryClient = useQueryClient();
  const { data, isLoading, isError, refetch } = useQuery({
    queryKey: QUERY_KEY,
    queryFn: async () => {
      const [settings, schemas] = await Promise.all([getConversationAlertSettings(), getAppSettingsFormSchemas()]);
      const agents =
        schemas[CONVERSATION_ALERTS_TYPE].fields?.find((field) => field.name === "agent_id")?.options ?? [];
      return { settings, agents };
    },
  });
  const failedToLoad = isError && !data;
  const agents = data?.agents ?? [];

  const [checks, setChecks] = useState<Partial<Record<AlertChannel, AlertTest>>>({});
  const [dialog, setDialog] = useState<AlertDialog>({ id: 0, channel: "slack", connected: false, open: false });
  const [disconnecting, setDisconnecting] = useState<Partial<Record<AlertChannel, boolean>>>({});

  const { channel, open, connected } = dialog;
  const { name, field, placeholder, hint, target } = CHANNELS[channel];
  const row = data?.settings[channel];
  const saved = toFormValues(channel, row);
  const test = dialog.test ?? (connected ? checks[channel] : undefined);
  const isDisconnecting = disconnecting[channel] === true;
  const agentGone = (agent: string) => agent !== "" && !agents.some((option) => option.value === agent);

  const checkRow = useCallback(async (key: AlertChannel, to: string) => {
    const running: AlertTest = { to, state: "running" };
    setChecks((all) => ({ ...all, [key]: running }));
    const answer = await askServer(key, to);
    setChecks((all) => (all[key] === running ? { ...all, [key]: answer } : all));
  }, []);

  const checkedOnLoad = useRef(false);
  useEffect(() => {
    if (!data || checkedOnLoad.current) return;
    checkedOnLoad.current = true;
    for (const key of CHANNEL_KEYS) {
      const loaded = data.settings[key];
      if (loaded?.is_active === 1) checkRow(key, toFormValues(key, loaded).to);
    }
  }, [data, checkRow]);

  const actions = useRef<Partial<Record<AlertChannel, HTMLButtonElement | null>>>({});
  const wasOpen = useRef(false);
  useEffect(() => {
    if (wasOpen.current && !open) actions.current[channel]?.focus();
    wasOpen.current = open;
  }, [open, channel]);

  const openDialog = (key: AlertChannel) =>
    setDialog((last) => ({
      id: last.id + 1,
      channel: key,
      connected: data?.settings[key]?.is_active === 1,
      open: true,
    }));

  const runTest = async (to: string) => {
    if (isSavedTarget({ channel, connected, savedTo: saved.to, to })) {
      setDialog((now) => ({ ...now, test: undefined }));
      await checkRow(channel, to);
      return;
    }
    const running: AlertTest = { to, state: "running" };
    setDialog((now) => ({ ...now, test: running }));
    const answer = await askServer(channel, to);
    setDialog((now) => (now.test === running ? { ...now, test: answer } : now));
  };

  const store = (setting: ConversationAlertSetting) =>
    queryClient.setQueryData<typeof data>(
      QUERY_KEY,
      (current) => current && { ...current, settings: { ...current.settings, [channel]: setting } },
    );

  const save = async ({ to, agent, limit }: FormValues) => {
    await queryClient.cancelQueries({ queryKey: QUERY_KEY });
    store(
      await saveConversationAlertSetting(channel, row?.id, {
        agent_id: agent,
        hostility_limit: limit.trim() === "" ? undefined : Number(limit),
        [target]: to.trim(),
      }),
    );
    if (testCovers(channel, test, to) && test.state === "ok") setChecks((all) => ({ ...all, [channel]: test }));
  };

  const disconnect = async () => {
    if (!row) return;
    setDisconnecting((all) => ({ ...all, [channel]: true }));
    try {
      await queryClient.cancelQueries({ queryKey: QUERY_KEY });
      store(await disconnectConversationAlert(row.id));
      setDialog((now) => (now.channel === channel ? { ...now, open: false } : now));
      toast.success(`${name} disconnected`);
    } catch {
      toast.error(`Failed to disconnect ${name}. Please try again.`);
    } finally {
      setDisconnecting((all) => ({ ...all, [channel]: false }));
    }
  };

  const renderAction = (key: AlertChannel) => {
    const label = CHANNELS[key].name;
    const button = {
      type: "button" as const,
      ref: (el: HTMLButtonElement | null) => {
        actions.current[key] = el;
      },
      onClick: () => openDialog(key),
    };
    if (isLoading) return <Skeleton className="h-9 w-24 rounded-full" />;
    const setting = data?.settings[key];
    if (setting?.is_active !== 1) {
      return (
        <Button {...button} size="sm" aria-label={`Connect ${label}`}>
          Connect
        </Button>
      );
    }
    const status = STATUS[rowStatus({ agentGone: agentGone(setting.values.agent_id), check: checks[key] })];
    return (
      <>
        <span className={`text-sm ${status.className}`}>{status.label}</span>
        <Button
          {...button}
          variant="ghost"
          size="icon"
          className="h-9 w-9 rounded-full text-muted-foreground"
          aria-label={`${label} settings`}
          title={`${label} settings`}
        >
          <Settings className="h-4 w-4" />
        </Button>
      </>
    );
  };

  return (
    <div className="space-y-4 pt-4">
      <div className="min-w-0">
        <SectionTitle className="text-lg sm:text-xl">Notify via third party</SectionTitle>
        <p className="text-sm text-muted-foreground">Get notified outside GenAssist when a chat turns hostile.</p>
      </div>
      {failedToLoad ? (
        <Card className="flex min-h-[3.75rem] flex-wrap items-center gap-3 bg-card px-4 py-2.5 shadow-sm dark:bg-zinc-900 sm:px-8">
          <p className="text-sm text-muted-foreground">We couldn't load these settings. Please try again.</p>
          <Button variant="outline" size="sm" type="button" className="rounded-full" onClick={() => refetch()}>
            Retry
          </Button>
        </Card>
      ) : (
        <div className="space-y-3">
          {CHANNEL_KEYS.map((key) => (
            <Card
              key={key}
              className="flex min-h-[3.75rem] items-center gap-3 bg-card px-4 py-2.5 shadow-sm dark:bg-zinc-900 sm:px-8"
            >
              {CHANNELS[key].icon}
              <h3 className="text-sm font-medium text-foreground">{CHANNELS[key].name}</h3>
              <div className="ml-auto flex shrink-0 items-center gap-1">{renderAction(key)}</div>
            </Card>
          ))}
        </div>
      )}
      <CRUDDialog<FormValues>
        open={open}
        onOpenChange={(next) => setDialog((now) => ({ ...now, open: next }))}
        mode={connected ? "edit" : "create"}
        resetKey={dialog.id}
        initialValues={saved}
        editValues={saved}
        title={{ create: `Connect ${name}`, edit: `${name} settings` }}
        description="One message for each chat that turns hostile, with a link to it."
        submitLabel={{ create: "Connect", edit: "Save" }}
        loadingLabel={{ create: "Connecting...", edit: "Saving..." }}
        successMessage={{ create: `${name} connected`, edit: `${name} settings saved` }}
        submitDisabled={({ values }) =>
          isDisconnecting || !canSubmit({ channel, connected, savedTo: saved.to, to: values.to, test })
        }
        validate={({ to, agent }) => ({
          to: channel === "email" ? recipientError(to) : to.trim() ? undefined : "Slack channel is required.",
          agent: !agent ? "Agent is required." : agentGone(agent) ? AGENT_GONE : undefined,
        })}
        onSubmit={save}
        footerStart={({ isSubmitting }) =>
          connected ? (
            <Button
              type="button"
              variant="ghost"
              disabled={isDisconnecting || isSubmitting}
              className="text-red-600 hover:text-red-600 dark:text-red-400 dark:hover:text-red-400"
              onClick={disconnect}
            >
              {isDisconnecting ? "Disconnecting..." : "Disconnect"}
            </Button>
          ) : null
        }
      >
        {({ values, setField, errors, isSubmitting }) => (
          <>
            <FormField id="alert-to" label={field} error={errors.to}>
              <Input
                id="alert-to"
                placeholder={placeholder}
                value={values.to}
                onChange={(e) => setField("to", e.target.value)}
              />
              <Hint>{hint}</Hint>
            </FormField>
            <div className="grid gap-5 sm:grid-cols-2">
              <FormField label="Agent" error={errors.agent ?? (agentGone(values.agent) ? AGENT_GONE : undefined)}>
                <Select value={values.agent} onValueChange={(agent) => agent && setField("agent", agent)}>
                  <SelectTrigger className="w-full" aria-label="Agent">
                    <SelectValue placeholder="Select an agent" />
                  </SelectTrigger>
                  <SelectContent>
                    {agentGone(values.agent) ? <SelectItem value={values.agent}>Unavailable agent</SelectItem> : null}
                    {agents
                      .filter((agent) => agent.label || agent.value === saved.agent)
                      .map((agent) => (
                        <SelectItem key={agent.value} value={agent.value}>
                          {agent.label || "Unavailable agent"}
                        </SelectItem>
                      ))}
                  </SelectContent>
                </Select>
                <Hint>Only chats with this agent.</Hint>
              </FormField>
              <FormField id="alert-limit" label="Hostility limit">
                <Input
                  id="alert-limit"
                  type="number"
                  min={1}
                  max={100}
                  placeholder="50"
                  value={values.limit}
                  onChange={(e) => setField("limit", e.target.value)}
                />
                <Hint>Notify from this score up, 1 to 100.</Hint>
              </FormField>
            </div>
            <ConnectionTestPanel
              isTesting={test?.state === "running" && testCovers(channel, test, values.to)}
              testStatus={
                test && test.state !== "running"
                  ? {
                      status: test.state === "ok" ? "Connected" : "Error",
                      last_tested_at: null,
                      message: test.message ?? null,
                    }
                  : null
              }
              hasChangedSinceTest={!testCovers(channel, test, values.to)}
              onTest={() => runTest(values.to.trim())}
              disabled={isSubmitting || isDisconnecting || (channel === "slack" && !values.to.trim())}
            />
          </>
        )}
      </CRUDDialog>
    </div>
  );
}
