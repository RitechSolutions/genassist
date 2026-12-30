import React from "react";
import { Label } from "@/components/label";
import { RichInput } from "@/components/richInput";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/select";
import type { DataCheckAction, DataChecksConfig } from "../../../types/nodes";
import { ACTION_LABELS, DATA_CHECKS, checkAction, limitError } from "../dataChecks";

const AUTOMATIC = "__automatic__";

interface DataChecksFieldsProps {
  value: DataChecksConfig;
  onChange: (value: DataChecksConfig) => void;
  /** The file's columns, when it was analyzed. */
  columns?: string[];
  /** The column used when none is chosen here (the time-based split's). */
  splitDateColumn?: string;
}

/** What each check on a pipeline run's training data does: stop the run, warn, or nothing. */
export const DataChecksFields: React.FC<DataChecksFieldsProps> = ({ value, onChange, columns, splitDateColumn }) => (
  <div className="space-y-4">
    <p className="text-xs text-muted-foreground">
      Before a pipeline run trains, its data is compared with the last completed run of the same pipeline. A run that is
      stopped makes no version, and the live version stays live. The first run has nothing to compare with.
    </p>
    {DATA_CHECKS.map(({ name, label, hint, limit }) => {
      const action = checkAction(value, name);
      const error = action === "off" ? null : limitError(value, name);
      return (
        <div key={name} className="space-y-1">
          <div className="flex flex-wrap items-end gap-3">
            <div className="min-w-[180px] flex-1 space-y-1">
              <Label htmlFor={`check-${name}`}>{label}</Label>
              <Select
                value={action}
                onValueChange={(next) =>
                  onChange({ ...value, [name]: { ...value[name], action: next as DataCheckAction } })
                }
              >
                <SelectTrigger id={`check-${name}`} className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {(Object.keys(ACTION_LABELS) as DataCheckAction[]).map((option) => (
                    <SelectItem key={option} value={option}>
                      {ACTION_LABELS[option]}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            {limit && action !== "off" && (
              <div className="w-[130px] space-y-1">
                <Label htmlFor={`check-${name}-limit`}>{limit.label}</Label>
                <RichInput
                  id={`check-${name}-limit`}
                  type="number"
                  min="0"
                  max={limit.max}
                  step={limit.step}
                  value={value[name]?.limit ?? ""}
                  placeholder={String(limit.value)}
                  aria-invalid={!!error}
                  onChange={(e) =>
                    onChange({
                      ...value,
                      [name]: { ...value[name], limit: e.target.value === "" ? undefined : Number(e.target.value) },
                    })
                  }
                />
              </div>
            )}
          </div>
          {error ? (
            <p role="alert" className="text-xs text-destructive">{`${label}: ${error}`}</p>
          ) : (
            <p className="text-xs text-muted-foreground">{hint}</p>
          )}
          {name === "newDates" && action !== "off" && (
            <div className="space-y-1 pt-1">
              <Label htmlFor="check-date-column">Date Column to Check</Label>
              {columns ? (
                <Select
                  value={value.dateColumn || AUTOMATIC}
                  onValueChange={(next) => onChange({ ...value, dateColumn: next === AUTOMATIC ? undefined : next })}
                >
                  <SelectTrigger id="check-date-column" className="w-full">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value={AUTOMATIC}>
                      {splitDateColumn ? `Same as the split (${splitDateColumn})` : "Automatic"}
                    </SelectItem>
                    {[...new Set([...columns, ...(value.dateColumn ? [value.dateColumn] : [])])].map((column) => (
                      <SelectItem key={column} value={column}>
                        {column}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              ) : (
                <RichInput
                  id="check-date-column"
                  value={value.dateColumn ?? ""}
                  placeholder={splitDateColumn || "Automatic"}
                  onChange={(e) => onChange({ ...value, dateColumn: e.target.value || undefined })}
                />
              )}
              <p className="text-xs text-muted-foreground">
                Automatic uses the time-based split's date column, or the one Date-Time Features read. With neither, dates
                aren't checked.
              </p>
            </div>
          )}
        </div>
      );
    })}
  </div>
);
