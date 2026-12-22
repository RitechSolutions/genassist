import { Badge } from "@/components/badge";
import type { BaselineComparison, BaselineGradeLabel } from "../helpers/baselineGrade";

/** A model's grade against its baseline, or why it has none. */
export function BaselineGradeBadge({
  comparison,
  hasBaseline = false,
}: {
  comparison: BaselineComparison | null | undefined;
  hasBaseline?: boolean;
}) {
  if (!comparison && hasBaseline) {
    return (
      <Badge variant="secondary" title="The model and its baseline have no score to compare (e.g. no RMSE or accuracy on one of them, or a baseline RMSE of 0).">
        Not comparable
      </Badge>
    );
  }
  if (!comparison) {
    return (
      <Badge variant="secondary" title="Trained before baselines were scored. Retrain to compare.">
        No baseline yet
      </Badge>
    );
  }
  const styles: Record<BaselineGradeLabel, string> = {
    "Much better than baseline": "border-transparent bg-green-600 text-white hover:bg-green-600/80",
    "Better than baseline": "border-transparent bg-blue-600 text-white hover:bg-blue-600/80",
    "About the same as baseline": "border-transparent bg-amber-500 text-white hover:bg-amber-500/80",
    "Worse than baseline": "border-transparent bg-destructive text-destructive-foreground hover:bg-destructive/80",
  };
  return (
    <Badge className={styles[comparison.grade]} title={`${comparison.text} (${comparison.baselineLabel})`}>
      {comparison.grade}
    </Badge>
  );
}
