import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Save, Send } from "lucide-react";
import toast from "react-hot-toast";
import { Button } from "@/components/button";
import { Card } from "@/components/card";
import { Label } from "@/components/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/select";
import { Switch } from "@/components/switch";
import { Input } from "@/components/ui/input";
import {
  CONVERSATION_ALERTS_TYPE,
  getAppSettingsFormSchemas,
  getConversationAlertsSettings,
  saveConversationAlertsSettings,
} from "@/services/appSettings";

const QUERY_KEY = ["conversation-alerts-settings"] as const;

const Hint = ({ children }: { children: string }) => (
  <p className="text-xs text-muted-foreground">{children}</p>
);

export function HostileChatAlertsCard() {
  const queryClient = useQueryClient();
  const { data, isLoading, isError, refetch } = useQuery({
    queryKey: QUERY_KEY,
    queryFn: async () => {
      const [settings, schemas] = await Promise.all([
        getConversationAlertsSettings(),
        getAppSettingsFormSchemas(),
      ]);
      const agents =
        schemas[CONVERSATION_ALERTS_TYPE].fields?.find((field) => field.name === "agent_id")?.options ?? [];
      return { settings, agents };
    },
  });

  const [isOn, setIsOn] = useState(false);
  const [agentId, setAgentId] = useState("");
  const [limit, setLimit] = useState("");
  const [slackChannel, setSlackChannel] = useState("");
  const [emailRecipients, setEmailRecipients] = useState("");

  const saved = data?.settings;
  useEffect(() => {
    setIsOn(saved?.is_active === 1);
    setAgentId(saved?.values.agent_id ?? "");
    setLimit(saved?.values.hostility_limit === undefined ? "" : String(saved.values.hostility_limit));
    setSlackChannel(saved?.values.slack_channel ?? "");
    setEmailRecipients(saved?.values.email_recipients ?? "");
  }, [saved]);

  const save = useMutation({
    mutationKey: QUERY_KEY,
    mutationFn: saveConversationAlertsSettings,
    onMutate: () => queryClient.cancelQueries({ queryKey: QUERY_KEY }),
    onSuccess: (settings) => {
      queryClient.setQueryData<typeof data>(QUERY_KEY, (current) => current && { ...current, settings });
      toast.success("Hostile chat alerts saved");
    },
    onError: () => {
      toast.error("Failed to save hostile chat alerts");
    },
  });

  const agents = data?.agents ?? [];
  const agentListed = agents.some((agent) => agent.value === agentId);

  const handleSave = () => {
    // The button disables a tick after the first click, too late for a double-click.
    if (queryClient.isMutating({ mutationKey: QUERY_KEY })) return;
    const hostilityLimit = limit.trim() === "" ? undefined : Number(limit);
    if (isOn && !agentId) {
      toast.error("Agent is required.");
      return;
    }
    if (
      hostilityLimit !== undefined &&
      !(Number.isInteger(hostilityLimit) && hostilityLimit >= 1 && hostilityLimit <= 100)
    ) {
      toast.error("Hostility limit must be a whole number from 1 to 100.");
      return;
    }
    const emails = emailRecipients.split(/[,;]/).map((email) => email.trim()).filter(Boolean);
    if (isOn && !slackChannel.trim() && emails.length === 0) {
      toast.error("Add a Slack channel or an email recipient.");
      return;
    }
    const invalidEmail = emails.find((email) => !/^[^\s@]+@[^\s@]+$/.test(email));
    if (isOn && invalidEmail) {
      toast.error(`"${invalidEmail}" is not a valid email address.`);
      return;
    }
    save.mutate({
      id: saved?.id,
      is_active: isOn ? 1 : 0,
      values: {
        agent_id: agentId,
        hostility_limit: hostilityLimit,
        slack_channel: slackChannel.trim(),
        email_recipients: emailRecipients.trim(),
      },
    });
  };

  return (
    <Card className="p-4 sm:p-6 shadow-sm bg-card dark:bg-zinc-900">
      <div className="flex flex-col gap-4 sm:flex-row sm:items-center">
        <div className="flex items-center gap-3 min-w-0">
          <Send className="w-5 h-5 text-primary shrink-0" />
          <div className="min-w-0">
            <h3 className="text-base font-semibold text-foreground">Hostile chat alerts</h3>
            <p className="text-sm text-muted-foreground">
              Send a Slack message or an email when a chat turns hostile. Applies to the whole workspace.
            </p>
          </div>
        </div>
        {data ? (
          <div className="flex shrink-0 items-center justify-between gap-4 sm:ml-auto">
            <Switch
              checked={isOn}
              onCheckedChange={setIsOn}
              disabled={save.isPending}
              aria-label="Toggle hostile chat alerts"
            />
            <Button
              variant="outline"
              type="button"
              className="rounded-full"
              loading={save.isPending}
              icon={<Save className="w-4 h-4" />}
              onClick={handleSave}
            >
              Save
            </Button>
          </div>
        ) : null}
      </div>

      {isLoading ? <p className="mt-6 text-sm text-muted-foreground">Loading...</p> : null}

      {isError && !data ? (
        <div className="mt-6 flex flex-wrap items-center gap-3">
          <p className="text-sm text-muted-foreground">
            We couldn't load hostile chat alerts. Please try again.
          </p>
          <Button variant="outline" type="button" className="rounded-full" onClick={() => refetch()}>
            Retry
          </Button>
        </div>
      ) : null}

      {data ? (
        <div className="mt-6 grid gap-6 sm:grid-cols-2">
          <div className="space-y-2">
            <Label>
              Agent<span className="text-red-500 ml-1">*</span>
            </Label>
            <Select value={agentId} onValueChange={setAgentId} disabled={save.isPending}>
              <SelectTrigger className="w-full" aria-label="Agent">
                <SelectValue placeholder="Select an agent" />
              </SelectTrigger>
              <SelectContent>
                {agentId && !agentListed ? <SelectItem value={agentId}>Unavailable agent</SelectItem> : null}
                {agents.map((agent) => (
                  <SelectItem key={agent.value} value={agent.value}>
                    {agent.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <Hint>
              {agentId && !agentListed
                ? "This agent is not in your list. It may be deleted or outside your groups."
                : "Only chats with this agent send alerts."}
            </Hint>
          </div>
          <div className="space-y-2">
            <Label htmlFor="hostile-alerts-limit">Hostility limit</Label>
            <Input
              id="hostile-alerts-limit"
              type="number"
              min={1}
              max={100}
              step={1}
              placeholder="50"
              value={limit}
              onChange={(event) => setLimit(event.target.value)}
              disabled={save.isPending}
            />
            <Hint>Alert when the hostility score reaches this value, from 1 to 100.</Hint>
          </div>
          <div className="space-y-2">
            <Label htmlFor="hostile-alerts-slack">Slack channel</Label>
            <Input
              id="hostile-alerts-slack"
              placeholder="#support-alerts"
              value={slackChannel}
              onChange={(event) => setSlackChannel(event.target.value)}
              disabled={save.isPending}
            />
            <Hint>Uses the Slack bot from Configuration Vars. Invite it to the channel.</Hint>
          </div>
          <div className="space-y-2">
            <Label htmlFor="hostile-alerts-email">Email recipients</Label>
            <Input
              id="hostile-alerts-email"
              placeholder="lead@example.com, support@example.com"
              value={emailRecipients}
              onChange={(event) => setEmailRecipients(event.target.value)}
              disabled={save.isPending}
            />
            <Hint>Separate addresses with commas. Email sending must be switched on.</Hint>
          </div>
        </div>
      ) : null}
    </Card>
  );
}
