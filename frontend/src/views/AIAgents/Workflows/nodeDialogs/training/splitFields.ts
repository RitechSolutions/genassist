import type { TrainModelNodeData } from "../../types/nodes";

type SplitFields = Pick<TrainModelNodeData, "splitMethod" | "dateColumn">;

/**
 * The split method and date column to save on a Train Model node.
 *
 * A split method the node never stored and that is only the implied default
 * isn't written back, so opening such a node doesn't count as a change. The
 * exception is a random split with a date column (GEN-170): training reads a
 * date column without a split method as a time split, so "random" is stored.
 *
 * A typed column name is trimmed, unless it is the saved one or the data has a
 * column with that exact name.
 */
export function splitFieldsToSave(
  values: SplitFields,
  saved: SplitFields,
  columnNames: string[] = []
): SplitFields {
  const isTimeBased = values.splitMethod === "time_based";
  const name = values.dateColumn ?? "";
  const isKnown = name === saved.dateColumn || columnNames.includes(name);
  const dateColumn = (isKnown ? name : name.trim()) || undefined;
  const impliedMethod = saved.dateColumn ? "time_based" : "random";
  const isImplied =
    !saved.splitMethod && values.splitMethod === impliedMethod && (isTimeBased || !dateColumn);
  return {
    splitMethod: isImplied ? saved.splitMethod : values.splitMethod,
    dateColumn: isTimeBased ? values.dateColumn : dateColumn,
  };
}
