import React, { useState, useEffect } from "react";
import { Label } from "@/components/label";
import { RichInput } from "@/components/richInput";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/select";
import {
  MissingValueHandlingConfig,
  MissingValueHandlingItem,
  MissingValueStrategy,
} from "../../../types/nodes";
import { CSVAnalysisResult } from "@/services/mlModels";

// Removing a column or its incomplete rows moved to Data Preprocessing
// (Remove Column/Row). A saved node that uses one keeps it, and it still runs
// in Train Model, but it isn't offered for new choices.
export const MOVED_STRATEGIES: ReadonlySet<MissingValueStrategy> = new Set([
  "drop_column",
  "drop_rows",
]);

// With movedSettingsListed, the dialog lists the setting under "Moved to Data
// Preprocessing", where it is stopped; otherwise (the dialog before the
// redesign) it is changed here like any other strategy.
const MOVED_STRATEGY_NOTICE = {
  listed:
    "Moved to Data Preprocessing (Remove Column/Row). This saved setting still runs; see Moved to Data Preprocessing below.",
  here:
    "Moved to Data Preprocessing (Remove Column/Row). This saved setting still runs; choose another strategy to stop using it.",
};

interface MissingValueHandlerProps {
  config: MissingValueHandlingConfig | undefined;
  onChange: (config: MissingValueHandlingConfig) => void;
  analysisResult: CSVAnalysisResult | null;
  /** The dialog lists moved settings in its own section, so they're read-only here. */
  movedSettingsListed?: boolean;
}

export const MissingValueHandler: React.FC<MissingValueHandlerProps> = ({
  config,
  onChange,
  analysisResult,
  movedSettingsListed = false,
}) => {
  const [columns, setColumns] = useState<MissingValueHandlingItem[]>(
    config?.columns || []
  );

  // Get columns with missing values from analysis result
  const getColumnsWithMissingValues = (): MissingValueHandlingItem[] => {
    if (!analysisResult) return [];

    const columnsWithMissing = analysisResult.columns_info
      .filter((col) => {
        // Only include columns that have missing values
        return col.missing_count > 0;
      })
      .map((col) => {
        const totalRows = analysisResult.row_count;
        const missingPercentage = totalRows > 0 
          ? (col.missing_count / totalRows) * 100 
          : 0;

        return {
          columnName: col.name,
          missingCount: col.missing_count,
          missingPercentage: missingPercentage,
          strategy: "no_action" as MissingValueStrategy, // Default strategy
        };
      })
      .sort((a, b) => b.missingPercentage - a.missingPercentage); // Sort by percentage descending

    return columnsWithMissing;
  };

  useEffect(() => {
    if (config) {
      setColumns(config.columns);
    }
  }, [config]);

  // Initialize columns from analysis result when no config exists
  useEffect(() => {
    if (analysisResult) {
      const columnsWithMissing = getColumnsWithMissingValues();
      
      if (columns.length === 0 && columnsWithMissing.length > 0) {
        // Initialize from analysis result
        setColumns(columnsWithMissing);
        onChange({
          enabled: true,
          columns: columnsWithMissing,
        });
      } else if (columns.length > 0) {
        // Sync with analysis result - update missing counts and percentages
        const existingColumnsMap = new Map(
          columns.map((col) => [col.columnName, col])
        );

        // Merge: keep existing columns (even if they no longer have missing values from analysis)
        // but update missing counts/percentages for columns that exist in analysis
        const analysisColumnsMap = new Map(
          columnsWithMissing.map((col) => [col.columnName, col])
        );

        // Start with existing columns to preserve user's configuration
        const syncedColumns: MissingValueHandlingItem[] = columns.map((col) => {
          const analysisCol = analysisColumnsMap.get(col.columnName);
          if (analysisCol) {
            // Update missing count/percentage from analysis
            return {
              ...col,
              missingCount: analysisCol.missingCount,
              missingPercentage: analysisCol.missingPercentage,
            };
          }
          // Keep existing column even if not in current analysis (preserve user config)
          return col;
        });

        // Add any new columns from analysis that aren't in existing config
        columnsWithMissing.forEach((col) => {
          if (!existingColumnsMap.has(col.columnName)) {
            syncedColumns.push(col);
          }
        });

        // Sort by missing percentage (highest first)
        syncedColumns.sort((a, b) => b.missingPercentage - a.missingPercentage);

        // Only update if there are actual changes
        const needsUpdate =
          syncedColumns.length !== columns.length ||
          syncedColumns.some(
            (col, idx) =>
              !columns[idx] ||
              col.columnName !== columns[idx]?.columnName ||
              col.missingCount !== columns[idx]?.missingCount ||
              col.missingPercentage !== columns[idx]?.missingPercentage ||
              col.strategy !== columns[idx]?.strategy ||
              col.imputeValue !== columns[idx]?.imputeValue
          );

        if (needsUpdate) {
          setColumns(syncedColumns);
            onChange({
              enabled: true,
              columns: syncedColumns,
            });
        }
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [analysisResult]);

  const handleStrategyChange = (
    columnName: string,
    strategy: MissingValueStrategy
  ) => {
    const newColumns = columns.map((col) =>
      col.columnName === columnName
        ? { 
            ...col, 
            strategy, 
            imputeValue: strategy === "impute_constant" 
              ? (col.imputeValue ?? "0") // Default to "0" if not set
              : undefined 
          }
        : col
    );
    setColumns(newColumns);
    onChange({
      enabled: true,
      columns: newColumns,
    });
  };

  const handleImputeValueChange = (columnName: string, value: string) => {
    const newColumns = columns.map((col) =>
      col.columnName === columnName
        ? {
            ...col,
            imputeValue: value,
          }
        : col
    );
    setColumns(newColumns);
    onChange({
      enabled: true,
      columns: newColumns,
    });
  };

  const columnsWithMissing = getColumnsWithMissingValues();

  return (
    <div className="space-y-4">
      <div className="space-y-0.5">
        <Label>Handle Missing Values</Label>
        <p className="text-xs text-muted-foreground">
          Configure how to handle missing values in columns
        </p>
      </div>

      {(
        <div className="space-y-2">
          {!analysisResult ? (
            <p className="text-sm text-muted-foreground italic py-2">
              Please analyze the CSV file first to see columns with missing values.
            </p>
          ) : columnsWithMissing.length === 0 ? (
            <p className="text-sm text-muted-foreground italic py-2">
              No columns with missing values found.
            </p>
          ) : (
            <div className="space-y-3">
              <Label className="text-sm">Columns with Missing Values</Label>
              <div className="space-y-2 max-h-96 overflow-y-auto">
                {columns.map((column) => (
                  <div
                    key={column.columnName}
                    className="flex items-center justify-between p-3 border rounded hover:bg-muted gap-4"
                  >
                    <div className="flex-1 min-w-0">
                      <div className="flex items-center gap-2">
                        <Label className="font-medium text-sm">
                          {column.columnName}
                        </Label>
                        <span className="text-xs text-muted-foreground">
                          ({column.missingCount} missing,{" "}
                          {column.missingPercentage.toFixed(1)}%)
                        </span>
                      </div>
                      {MOVED_STRATEGIES.has(column.strategy) && (
                        <p className="mt-1 text-xs text-amber-700 dark:text-amber-400">
                          {movedSettingsListed ? MOVED_STRATEGY_NOTICE.listed : MOVED_STRATEGY_NOTICE.here}
                        </p>
                      )}
                    </div>
                    <div className="flex items-center gap-2 flex-shrink-0">
                      <Select
                        value={column.strategy}
                        // A moved setting is read-only where the dialog lists it
                        // under "Moved to Data Preprocessing" (stopped there).
                        disabled={movedSettingsListed && MOVED_STRATEGIES.has(column.strategy)}
                        onValueChange={(value) =>
                          handleStrategyChange(
                            column.columnName,
                            value as MissingValueStrategy
                          )
                        }
                      >
                        <SelectTrigger className="w-[180px]">
                          <SelectValue placeholder="Select strategy" />
                        </SelectTrigger>
                        <SelectContent>
                          <SelectItem value="no_action">
                            No Action
                          </SelectItem>
                          {column.strategy === "drop_column" && (
                            <SelectItem value="drop_column">
                              Drop Column (moved)
                            </SelectItem>
                          )}
                          {column.strategy === "drop_rows" && (
                            <SelectItem value="drop_rows">
                              Drop Rows (moved)
                            </SelectItem>
                          )}
                          <SelectItem value="impute_constant">
                            Impute as Constant
                          </SelectItem>
                          <SelectItem value="impute_mean">
                            Impute as Mean
                          </SelectItem>
                          <SelectItem value="impute_median">
                            Impute as Median
                          </SelectItem>
                          <SelectItem value="impute_mode">
                            Impute as Mode
                          </SelectItem>
                        </SelectContent>
                      </Select>
                      {column.strategy === "impute_constant" && (
                        <RichInput
                          type="text"
                          placeholder="0"
                          value={column.imputeValue?.toString() || "0"}
                          onChange={(e) =>
                            handleImputeValueChange(
                              column.columnName,
                              e.target.value || "0"
                            )
                          }
                          className="w-[120px]"
                        />
                      )}
                    </div>
                  </div>
                ))}
              </div>
              <p className="text-xs text-muted-foreground">
                {columns.length} column{columns.length !== 1 ? "s" : ""} with
                missing values. Sorted by percentage (highest first).
              </p>
            </div>
          )}
        </div>
      )}
    </div>
  );
};

