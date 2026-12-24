/** What the parts of the model page show. */
import { beforeEach, describe, expect, it, vi } from "vitest";
import { evaluationOf, isModelGone, liveEvaluationQuery, promotionRule, shownVersion } from "@/views/MLModels/helpers/modelPage";
import { runVersion, runVersionStage } from "@/views/MLModels/helpers/pipelineRuns";
import { getMLModelEvaluations } from "@/services/mlModels";

vi.mock("@/services/mlModels", () => ({ getMLModelEvaluations: vi.fn() }));

type Stage = "active" | "candidate" | "retired";
const v = (version_number: number, stage: Stage, pipeline_run_id: string | null = null) => ({
  id: `id-${version_number}`,
  version_number,
  stage,
  pipeline_run_id,
});

describe("shownVersion", () => {
  const versions = [v(3, "candidate"), v(2, "active"), v(1, "retired")];

  it("is the live version until another is picked", () => {
    expect(shownVersion(versions, null)?.version_number).toBe(2);
    expect(shownVersion(versions, "id-1")?.version_number).toBe(1);
  });

  it("goes back to the live version when the picked one is gone", () => {
    expect(shownVersion(versions, "deleted")?.version_number).toBe(2);
  });

  it("is the newest when none is live, whatever their order, and none for no versions", () => {
    expect(shownVersion([v(1, "retired"), v(4, "candidate"), v(3, "candidate")], null)?.version_number).toBe(4);
    expect(shownVersion([], null)).toBeUndefined();
  });
});

describe("promotionRule", () => {
  const PERSON = "Runs go live only when someone promotes them";
  const ITSELF = "The next run that trains a model goes live by itself";
  const noFile = { pkl_file: null, pkl_file_id: null };

  it("keeps runs as candidates while a version is live, and names it", () => {
    const rule = promotionRule({ ...noFile, pkl_file_id: "f" }, [v(3, "candidate"), v(2, "active")]);
    expect(rule.title).toBe(PERSON);
    expect(rule.text).toContain("v2 stays live");
  });

  it("keeps runs as candidates while a first version waits to be promoted", () => {
    expect(promotionRule(noFile, [v(1, "candidate")]).title).toBe(PERSON);
  });

  it("lets the first trained model go live by itself", () => {
    expect(promotionRule(noFile, []).title).toBe(ITSELF);
    expect(promotionRule(noFile, [v(1, "retired")]).title).toBe(ITSELF);
  });

  it("doesn't wait for a candidate when the model already has a file of its own", () => {
    expect(promotionRule({ ...noFile, pkl_file: "ml_models/a.pkl" }, [v(1, "candidate")]).title).toBe(ITSELF);
  });
});

describe("runVersion", () => {
  it("is the version the run made, the live one first, or null", () => {
    const versions = [v(3, "candidate", "run-1"), v(2, "active", "run-1"), v(1, "retired", "run-0")];
    expect(runVersion({ id: "run-1" }, versions)?.version_number).toBe(2);
    expect(runVersion({ id: "run-0" }, versions)?.version_number).toBe(1);
    expect(runVersion({ id: "other" }, versions)).toBeNull();
    expect(runVersion({ id: "run-1" }, undefined)).toBeNull();
  });

  it("is the one with the run's file when the run made several, as Promote makes that one live", () => {
    const versions = [
      { ...v(6, "active", "run-1"), pkl_file_id: "file-6" },
      { ...v(5, "candidate", "run-1"), pkl_file_id: "file-5" },
    ];
    const run = { id: "run-1", execution_output: { output: { pkl_file_id: "file-5" } } };
    expect(runVersion(run, versions)?.version_number).toBe(5);
    expect(runVersionStage(run, versions)).toBe("candidate");
  });
});

describe("evaluationOf", () => {
  it("never gives one version another's scores", () => {
    const evaluation = { live_version_number: 3 };
    expect(evaluationOf(evaluation, v(3, "active"))).toBe(evaluation);
    expect(evaluationOf(evaluation, v(2, "active"))).toBeNull();
    expect(evaluationOf(null, v(2, "active"))).toBeNull();
    expect(evaluationOf(evaluation, undefined)).toBeNull();
  });
});

describe("isModelGone", () => {
  it("is true only when the server says the model doesn't exist", () => {
    expect(isModelGone({ response: { status: 400, data: { error_key: "ML_MODEL_NOT_FOUND" } } })).toBe(true);
    expect(isModelGone({ response: { status: 429, data: { error_key: "RATE_LIMIT" } } })).toBe(false);
    expect(isModelGone({ response: { status: 401 } })).toBe(false);
    expect(isModelGone(new Error("Network Error"))).toBe(false);
    expect(isModelGone(null)).toBe(false);
  });
});

describe("liveEvaluationQuery", () => {
  beforeEach(() => vi.mocked(getMLModelEvaluations).mockReset());

  it("reads this model's evaluation, or null when it has none", async () => {
    vi.mocked(getMLModelEvaluations).mockResolvedValue([{ model_id: "a" }, { model_id: "b" }] as never);
    expect(await liveEvaluationQuery("b", "v").queryFn()).toEqual({ model_id: "b" });
    expect(await liveEvaluationQuery("c", "v").queryFn()).toBeNull();
  });

  it("is read again when another version goes live", () => {
    expect(liveEvaluationQuery("a", "v1").queryKey).not.toEqual(liveEvaluationQuery("a", "v2").queryKey);
  });
});
