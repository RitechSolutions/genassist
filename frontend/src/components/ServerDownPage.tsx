import React, { useState } from "react";
import { ChevronDown, Loader2, RefreshCw, RotateCw, ServerOff, WifiOff } from "lucide-react";
import { Button } from "@/components/button";
import { GenAssistLogo } from "@/components/GenAssistLogo";
import { useConnectionRecovery } from "@/hooks/useConnectionRecovery";
import { cn } from "@/helpers/utils";

const COPY = {
  offline: {
    title: "You're offline",
    description:
      "Your device isn't connected to the internet. We'll reconnect automatically as soon as your connection is back.",
    tips: [
      "Check your Wi-Fi or cable connection.",
      "If you use a VPN, make sure it's connected.",
      "Turn airplane mode off.",
    ],
  },
  server: {
    title: "Can't reach the server",
    description:
      "GenAssist isn't responding right now. This is usually temporary, for example while the server restarts or updates. We'll keep trying to reconnect.",
    tips: [
      "Wait a moment. The server may be restarting or updating.",
      "Check that your VPN or firewall allows access to the server.",
      "If the problem continues, contact your administrator.",
    ],
  },
} as const;

/** Full-page state shown in place of the app while the server is unreachable. */
const ServerDownPage: React.FC = () => {
  const { problem, checking, secondsUntilRetry, retryNow } = useConnectionRecovery();
  const [showDetails, setShowDetails] = useState(false);
  const copy = COPY[problem];
  const Icon = problem === "offline" ? WifiOff : ServerOff;

  let statusText: string;
  if (checking) statusText = "Checking connection…";
  else if (problem === "offline") statusText = "Waiting for your network…";
  else if (secondsUntilRetry !== null)
    statusText = `Reconnecting in ${secondsUntilRetry}s`;
  else statusText = "Reconnecting…";

  return (
    <div className="relative min-h-screen w-full overflow-hidden bg-background flex flex-col">
      {/* Subtle dotted backdrop */}
      <div
        aria-hidden
        className="pointer-events-none absolute inset-0 opacity-60 [background-image:radial-gradient(hsl(var(--border))_1px,transparent_1px)] [background-size:20px_20px] [mask-image:radial-gradient(ellipse_at_center,black_30%,transparent_75%)]"
      />

      <header className="relative px-6 py-5">
        <GenAssistLogo className="h-5 w-auto dark:text-zinc-100" aria-label="GenAssist" />
      </header>

      <main className="relative flex-1 flex items-center justify-center px-4 pb-16">
        <section
          aria-labelledby="server-down-title"
          className="w-full max-w-xl rounded-2xl border border-border bg-card/90 backdrop-blur-sm shadow-lg px-6 py-8 sm:px-8 text-center"
        >
          <div className="mx-auto mb-6 h-20 w-20">
            <span
              className={cn(
                "flex h-20 w-20 items-center justify-center rounded-full",
                problem === "offline"
                  ? "bg-amber-500/10 text-amber-600 dark:text-amber-400"
                  : "bg-destructive/10 text-destructive"
              )}
            >
              <Icon className="h-9 w-9" strokeWidth={1.75} />
            </span>
          </div>

          {/* Only the problem is announced; the countdown below must stay out of any live region. */}
          <div role="alert">
            <h1 id="server-down-title" className="text-2xl font-semibold tracking-tight">
              {copy.title}
            </h1>
            <p className="mt-2 text-sm leading-relaxed text-muted-foreground">{copy.description}</p>
          </div>

          {/* Reconnect status */}
          <div
            className="mt-6 inline-flex items-center gap-2 rounded-full border border-border bg-muted/60 px-3 py-1.5 text-xs font-medium text-muted-foreground"
          >
            {checking ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <span
                className={cn(
                  "inline-flex h-2 w-2 rounded-full",
                  problem === "offline" ? "bg-amber-500" : "bg-destructive"
                )}
              />
            )}
            {statusText}
          </div>

          <div className="mt-6 flex flex-col-reverse gap-2 sm:flex-row sm:justify-center">
            {/* Offline, a reload would swap the app for the browser's own error page. */}
            {problem !== "offline" && (
              <Button variant="outline" onClick={() => window.location.reload()}>
                <RotateCw />
                Reload page
              </Button>
            )}
            <Button onClick={() => void retryNow()} disabled={checking}>
              <RefreshCw className={cn(checking && "animate-spin")} />
              {checking ? "Checking…" : "Retry now"}
            </Button>
          </div>

          {/* Troubleshooting */}
          <div className="mt-6 border-t border-border pt-4 text-left">
            <button
              type="button"
              onClick={() => setShowDetails((v) => !v)}
              aria-expanded={showDetails}
              aria-controls="server-down-details"
              className="flex w-full items-center justify-between rounded-md text-sm font-medium text-muted-foreground hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            >
              What can I do?
              <ChevronDown
                className={cn("h-4 w-4 transition-transform", showDetails && "rotate-180")}
              />
            </button>
            {showDetails && (
              <div id="server-down-details" className="mt-3 text-sm text-muted-foreground">
                <ul className="list-disc space-y-1 pl-5">
                  {copy.tips.map((tip) => (
                    <li key={tip}>{tip}</li>
                  ))}
                </ul>
              </div>
            )}
          </div>
        </section>
      </main>
    </div>
  );
};

export default ServerDownPage;
