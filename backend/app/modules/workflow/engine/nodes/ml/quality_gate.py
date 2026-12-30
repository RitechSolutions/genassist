"""
The quality gate a scheduled pipeline run passes before it goes live (GEN-86, item 1.5).

With the ML redesign switch (``workflow.mlRedesign``) on, a scheduled retrain of
a model that has an Active version keeps its result as a candidate, and the gate
promotes that candidate automatically only when, on this run's validation rows,
it beats both by the minimum improvement (``ML_PROMOTION_MIN_*``):

- the live version, scored again on those same rows (its saved scores come from
  other rows, so they don't compare), and
- the baseline scored on those rows (GEN-81, item 1.17).

Rows either version was trained on are left out first: a model looks better on
them than it is.

With too few rows to tell, or no record of the live version's training rows,
nothing is promoted automatically.

A run whose inputs changed (features, target, model type or ratio baseline
column) is never promoted automatically, even when it scores better: a person
decides. A candidate that isn't promoted stays a candidate, and its run can
still be promoted by hand.

The score that decides is the one the baseline is compared on: accuracy for
classification (higher is better), RMSE for regression (lower is better).
"""

import math
from typing import Any, Dict, List, Optional, Sequence

import numpy as np
import pandas as pd

from app.modules.workflow.engine.nodes.ml import baselines

PROMOTED = "promoted"
KEPT_LIVE = "kept_live"
# Saved with the run's COMPLETED status until the task has promoted the
# candidate, so a run is never shown as promoted before it is.
PENDING = "pending"

# The live version must score at least this share of the validation rows for
# the comparison to count; rows it rejects (an unseen category) are left out.
MIN_SCORED_SHARE = 0.5

# The pipeline run's input key that turns the gate on for its Train Model node.
QUALITY_GATE_INPUT = "quality_gate"

_INPUT_LABELS = {
    "model_type": "model type",
    "features": "features",
    "target_variable": "target",
    "ratio_baseline_column": "ratio baseline column",
}


def deciding_metric(is_classification: bool) -> tuple[str, bool]:
    """The metric the gate compares on, and whether lower is better."""
    return ("accuracy", False) if is_classification else ("rmse", True)


def model_inputs(
    model_type: Any,
    features: Optional[Sequence[str]],
    target_variable: Optional[str],
    ratio_baseline_column: Optional[str],
) -> Dict[str, Any]:
    """What a version takes in, in the form changed_inputs compares."""
    return {
        "model_type": str(getattr(model_type, "value", model_type) or "").lower(),
        # The order features are listed in is not a change of inputs.
        "features": sorted(str(f) for f in features or []),
        "target_variable": target_variable or None,
        "ratio_baseline_column": ratio_baseline_column or None,
    }


def changed_inputs(live: Dict[str, Any], candidate: Dict[str, Any]) -> List[str]:
    """The inputs that differ between the live version and the candidate, as labels."""
    return [label for key, label in _INPUT_LABELS.items() if live.get(key) != candidate.get(key)]


def _beats(candidate: float, other: float, lower_is_better: bool) -> bool:
    return candidate < other if lower_is_better else candidate > other


def _by_enough(candidate: float, other: float, lower_is_better: bool, min_improvement: float) -> bool:
    """Whether it beats the other score by the minimum: a share of it for RMSE
    (0.05 is 5% lower), points for accuracy (0.02 is 2 points higher)."""
    if not _beats(candidate, other, lower_is_better):
        return False
    gain = (other - candidate) / other if lower_is_better else candidate - other
    # 0.82 - 0.80 is a hair under 0.02 in floating point.
    return gain >= min_improvement - 1e-9


def _improvement_needed(metric: str, min_improvement: float) -> str:
    if metric == "accuracy":
        return f"{min_improvement * 100:g} points higher accuracy"
    return f"{min_improvement * 100:g}% lower {metric}"


def _finite(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) else None


def _format(metric: str, value: Optional[float]) -> str:
    if value is None:
        return "none"
    return f"{value * 100:.1f}%" if metric == "accuracy" else f"{value:.4g}"


def decide(
    *,
    is_classification: bool,
    candidate_metrics: Optional[Dict[str, Any]],
    baseline_metrics: Optional[Dict[str, Any]],
    has_live_version: bool,
    inputs_changed: Sequence[str] = (),
    live_metrics: Optional[Dict[str, Any]] = None,
    live_error: Optional[str] = None,
    rows: Optional[int] = None,
    candidate_live_metrics: Optional[Dict[str, Any]] = None,
    skipped_rows: int = 0,
    unseen_rows: Optional[int] = None,
    different_rows: Optional[int] = None,
    different_scored_rows: Optional[int] = None,
    min_rows: int = 0,
    min_improvement: float = 0.0,
) -> Dict[str, Any]:
    """Whether the candidate goes live, and why, as saved on the run.

    Anything the gate can't check (no validation rows, no baseline, a live
    version that couldn't be scored) keeps the live version: the gate only
    promotes what it has shown to be better.

    The scores are on the validation rows neither version was trained on
    (``unseen_rows``, of which ``different_rows`` aren't repeats; every row when
    not given). Against the live version, only those it could score count
    (``candidate_live_metrics``, when it rejected ``skipped_rows`` of them and
    ``different_scored_rows`` of the rest aren't repeats).
    """
    metric, lower_is_better = deciding_metric(is_classification)
    candidate = _finite((candidate_metrics or {}).get(metric))
    baseline = _finite((baseline_metrics or {}).get(metric))
    live = _finite((live_metrics or {}).get(metric))
    candidate_vs_live = (
        _finite(candidate_live_metrics.get(metric)) if candidate_live_metrics is not None else candidate
    )
    comparable = rows if unseen_rows is None else unseen_rows
    compared = None if comparable is None else comparable - skipped_rows
    result: Dict[str, Any] = {
        "metric": metric,
        "lower_is_better": lower_is_better,
        "candidate": candidate,
        "live": live,
        "baseline": baseline,
        "rows": rows,
        "unseen_rows": unseen_rows,
        "skipped_rows": skipped_rows,
        "min_rows": min_rows,
        "min_improvement": min_improvement,
        "changed_inputs": list(inputs_changed),
    }

    def kept(reason: str) -> Dict[str, Any]:
        return {"decision": KEPT_LIVE, "reason": reason, **result}

    if inputs_changed:
        return kept(
            f"Its inputs changed ({', '.join(inputs_changed)}), so it is not promoted "
            "automatically. Review it and promote the run if it should go live."
        )
    if rows == 0:
        return kept(
            "It has no validation rows. A cross-validation score is made differently from the live "
            "version's, so the two are not compared. Set a Validation Split to have runs checked."
        )
    if rows is not None and rows < min_rows:
        return kept(f"It has only {rows} validation rows; at least {min_rows} are needed to compare it.")
    if has_live_version and different_rows is not None and different_rows < min_rows:
        return kept(
            f"Only {different_rows} different rows of its {rows} validation rows were not used to train "
            f"either version; at least {min_rows} are needed to compare them."
        )
    if has_live_version and live_error and unseen_rows is None:
        return kept(f"It could not be compared with the live version: {live_error}.")
    if candidate is None:
        return kept(f"It has no validation {metric}, so it could not be checked.")
    if baseline is None:
        return kept("No baseline could be scored on its validation rows, so it could not be checked.")
    if has_live_version and skipped_rows and comparable and compared < comparable * MIN_SCORED_SHARE:
        return kept(
            f"The live version could score only {compared} of its {comparable} validation rows, "
            "so they could not be compared."
        )
    different_compared = compared if different_scored_rows is None else different_scored_rows
    if has_live_version and skipped_rows and comparable and different_compared < min_rows:
        return kept(
            f"The live version could score only {different_compared} different rows of its {comparable} "
            f"validation rows; at least {min_rows} are needed to compare them."
        )
    if has_live_version and (live is None or candidate_vs_live is None):
        reason = "The live version could not be scored on the same validation rows"
        return kept(f"{reason}: {live_error}." if live_error else f"{reason}.")

    beats_baseline = _beats(candidate, baseline, lower_is_better)
    beats_live = not has_live_version or _beats(candidate_vs_live, live, lower_is_better)
    scores = f"{metric} {_format(metric, candidate)}"
    if has_live_version:
        scores += f" vs live {_format(metric, live)}"
        if skipped_rows:
            scores += (
                f" (on the {compared} rows the live version could score, where it got "
                f"{_format(metric, candidate_vs_live)})"
            )
    scores += f" and baseline {_format(metric, baseline)}"
    if rows and unseen_rows is not None and unseen_rows < rows:
        scores += f", on the {unseen_rows} of {rows} validation rows neither version was trained on"
    enough_baseline = _by_enough(candidate, baseline, lower_is_better, min_improvement)
    enough_live = not has_live_version or _by_enough(candidate_vs_live, live, lower_is_better, min_improvement)
    if enough_baseline and enough_live:
        return {"decision": PROMOTED, "reason": f"It beat the live version and the baseline ({scores}).", **result}
    losers = [name for name, beat in (("the live version", beats_live), ("the baseline", beats_baseline)) if not beat]
    if losers:
        return kept(f"It did not beat {' or '.join(losers)} ({scores}).")
    close = [name for name, enough in (("the live version", enough_live), ("the baseline", enough_baseline)) if not enough]
    return kept(
        f"It beat {' and '.join(close)} by less than the minimum of "
        f"{_improvement_needed(metric, min_improvement)} ({scores})."
    )


def _plain(value: Any) -> Any:
    """A numpy scalar as the Python value Inference takes."""
    return value.item() if isinstance(value, np.generic) else value


def validation_inputs(df: pd.DataFrame, row_ids: np.ndarray, columns: Sequence[str]) -> Dict[str, List[Any]]:
    """The raw values of the validation rows, by column, as Inference takes them.

    A missing value is sent as None, so Inference handles it as it would for
    the live version in use (its own fills or defaults, or a rejected row).
    """
    columns = list(dict.fromkeys(columns))
    rows = df.loc[row_ids, columns]
    return {
        column: [None if pd.isna(value) else _plain(value) for value in rows[column].tolist()]
        for column in columns
    }


def label_key(value: Any) -> str:
    """A class label in a form that compares across types: 1, 1.0 and "1" agree."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    return str(number) if math.isfinite(number) else str(value)


def score_on_live_rows(
    live_predictions: Sequence[Any],
    y_true: Sequence[Any],
    candidate_predictions: Optional[Sequence[Any]],
    is_classification: bool,
) -> Dict[str, Any]:
    """Score the live version, and the candidate, on the rows the live version
    could score (a None prediction is a row it rejected).

    For classification, y_true and both predictions are labels (Inference
    returns labels), compared with label_key. Returns the live version's
    metrics, the candidate's on those same rows (None without its
    predictions), how many rows were scored and skipped, and which ("rows").
    """
    keep = [i for i, prediction in enumerate(live_predictions) if prediction is not None]
    skipped = len(live_predictions) - len(keep)
    if not keep:
        return {"live": None, "candidate": None, "scored": 0, "skipped": skipped, "rows": keep}
    all_truth = list(y_true)
    truth = [all_truth[i] for i in keep]
    live = [live_predictions[i] for i in keep]
    candidate = None
    if candidate_predictions is not None:
        all_candidate = list(candidate_predictions)
        candidate = [all_candidate[i] for i in keep]

    def score(predictions):
        if is_classification:
            return baselines.score_predictions(
                [label_key(v) for v in truth], [label_key(v) for v in predictions], True
            )
        return baselines.score_predictions(
            np.asarray(truth, dtype=float), np.asarray(predictions, dtype=float), False
        )

    return {
        "live": score(live),
        "candidate": score(candidate) if candidate is not None else None,
        "scored": len(keep),
        "skipped": skipped,
        "rows": keep,
    }
