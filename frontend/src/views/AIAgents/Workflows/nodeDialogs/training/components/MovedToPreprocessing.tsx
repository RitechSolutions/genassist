import React from "react";
import { Button } from "@/components/button";
import { MissingValueHandlingItem } from "../../../types/nodes";
import { MOVED_STRATEGIES } from "./MissingValueHandler";

const STRATEGY_LABEL: Record<string, string> = {
  drop_column: "Drop column",
  drop_rows: "Drop rows with a missing value",
};

interface MovedToPreprocessingProps {
  missingValueHandling: MissingValueHandlingItem[];
  onStopUsing: (columnName: string) => void;
}

/**
 * Saved Train Model settings that now belong in Data Preprocessing (2.4). They
 * still run, read-only here, until stopped; new nodes can't choose them.
 */
export const MovedToPreprocessing: React.FC<MovedToPreprocessingProps> = ({
  missingValueHandling,
  onStopUsing,
}) => {
  const moved = missingValueHandling.filter((item) => MOVED_STRATEGIES.has(item.strategy));
  if (moved.length === 0) return null;
  return (
    <div className="space-y-2 rounded-md border border-dashed p-3">
      <div className="space-y-0.5">
        <div className="text-sm font-medium">Moved to Data Preprocessing</div>
        <p className="text-xs text-muted-foreground">
          These saved settings still run here. To change them, add a Remove
          Column/Row step in Data Preprocessing, then stop using them here.
        </p>
      </div>
      {moved.map((item) => (
        <div key={item.columnName} className="flex items-center justify-between gap-3 text-sm">
          <span className="min-w-0 truncate">
            <span className="font-medium">{item.columnName}</span>
            <span className="text-muted-foreground"> · {STRATEGY_LABEL[item.strategy] ?? item.strategy}</span>
          </span>
          <Button
            type="button"
            variant="outline"
            size="sm"
            className="h-7 shrink-0 text-xs"
            onClick={() => onStopUsing(item.columnName)}
          >
            Stop using
          </Button>
        </div>
      ))}
    </div>
  );
};
