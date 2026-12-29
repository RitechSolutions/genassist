import type { AlertChannel } from "@/services/appSettings";

export interface AlertTest {
  to: string;
  state: "running" | "ok" | "failed";
  message?: string;
}

export const recipientError = (to: string): string | undefined => {
  const emails = to.split(/[,;]/).map((email) => email.trim()).filter(Boolean);
  if (!emails.length) return "Add at least one email address.";
  const invalid = emails.find((email) => !/^[^\s@]+@[^\s@]+$/.test(email));
  return invalid && `"${invalid}" is not a valid email address.`;
};

/** An email test checks the mail server, so it holds for any recipients. */
export const testCovers = (channel: AlertChannel, test: AlertTest | undefined, to: string): test is AlertTest =>
  test !== undefined && (channel === "email" || test.to === to.trim());

interface SubmitState {
  channel: AlertChannel;
  connected: boolean;
  savedTo: string;
  to: string;
  test: AlertTest | undefined;
}

export const isSavedTarget = ({ channel, connected, savedTo, to }: Omit<SubmitState, "test">) =>
  connected && (channel === "email" || to.trim() === savedTo);

export const canSubmit = ({ test, ...target }: SubmitState) =>
  isSavedTarget(target) || (testCovers(target.channel, test, target.to) && test.state === "ok");

export const rowStatus = ({ agentGone, check }: { agentGone: boolean; check: AlertTest | undefined }) => {
  if (agentGone || check?.state === "failed") return "attention";
  return check?.state === "running" ? "checking" : "connected";
};
