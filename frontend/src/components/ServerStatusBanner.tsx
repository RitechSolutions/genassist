import React from "react";
import { Loader2, RefreshCw, ServerOff, WifiOff } from "lucide-react";
import { useConnectionRecovery } from "@/hooks/useConnectionRecovery";
import { cn } from "@/helpers/utils";

/** Slim bar shown above pages that stay usable-ish while the server is unreachable (e.g. login). */
const ServerStatusBanner: React.FC = () => {
  const { isDown, problem, checking, secondsUntilRetry, retryNow } = useConnectionRecovery();
  if (!isDown) return null;

  const offline = problem === "offline";
  const Icon = offline ? WifiOff : ServerOff;
  const message = offline ? "You're offline." : "Can't reach the server.";
  let hint: string;
  if (checking) hint = "Checking…";
  else if (offline) hint = "We'll reconnect when your network is back.";
  else if (secondsUntilRetry !== null) hint = `Reconnecting in ${secondsUntilRetry}s`;
  else hint = "Reconnecting…";

  return (
    <div
      className={cn(
        "sticky top-0 z-50 border-b text-sm",
        offline
          ? "border-amber-200 bg-amber-50 text-amber-900 dark:border-amber-500/30 dark:bg-amber-500/15 dark:text-amber-200"
          : "border-red-200 bg-red-50 text-red-900 dark:border-red-500/30 dark:bg-red-500/15 dark:text-red-200"
      )}
    >
      <div className="mx-auto flex max-w-7xl items-center gap-3 px-4 py-2">
        <Icon className="h-4 w-4 shrink-0" aria-hidden />
        <p className="min-w-0 flex-1 truncate">
          {/* Only the problem is announced; the countdown must stay out of any live region. */}
          <span role="alert" className="font-medium">
            {message}
          </span>{" "}
          <span className="opacity-80">{hint}</span>
        </p>
        <button
          type="button"
          onClick={() => void retryNow()}
          disabled={checking}
          className="inline-flex shrink-0 items-center gap-1.5 rounded-full px-3 py-1 text-xs font-medium hover:bg-black/5 dark:hover:bg-white/10 disabled:opacity-60 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-current"
        >
          {checking ? (
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
          ) : (
            <RefreshCw className="h-3.5 w-3.5" />
          )}
          Retry now
        </button>
      </div>
    </div>
  );
};

export default ServerStatusBanner;
