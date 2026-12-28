/**
 * Where a model is used: per version, what blocks a delete and what a promote affects.
 */
import { describe, it, expect } from "vitest";
import type { MLModelUsedBy, MLModelVersion } from "@/services/mlModels";
import {
  activeChangeImpact,
  hiddenLabel,
  inUse,
  isUsed,
  usageWorkflowLabel,
  versionUsedBy,
} from "@/views/MLModels/helpers/usedBy";
import { runVersionStage } from "@/views/MLModels/helpers/pipelineRuns";

const version = (id: string, stage: MLModelVersion["stage"]) => ({ id, stage }) as MLModelVersion;
const node = (name: string, version_id: string | null = null) => ({ id: name, name, version_id });
const usedBy: MLModelUsedBy = {
  workflows: [
    { workflow_id: "w1", name: "f1", version: "2", agent_name: "One", in_use: true, nodes: [node("a"), node("b", "v1")] },
    { workflow_id: "w2", name: "f2", version: "1", in_use: true, nodes: [node("c", "v2")] },
    { workflow_id: "w3", name: "f3", version: "1", in_use: false, nodes: [node("d")] },
  ],
  hidden: [
    { in_use: true, version_ids: [null] },
    { in_use: false, version_ids: ["v1"] },
  ],
  pipelines: [{ id: "p", workflow_name: "train", workflow_version: "1", scheduled: true }],
};
const names = (usage: MLModelUsedBy) => usage.workflows.map((w) => `${w.workflow_id}:${w.nodes.map((n) => n.name)}`);

describe("versionUsedBy", () => {
  it("gives the Active version the nodes that follow it and those pinned to it", () => {
    const active = versionUsedBy(usedBy, version("v2", "active"));
    expect(names(active)).toEqual(["w1:a", "w2:c", "w3:d"]);
    expect(active.hidden).toHaveLength(1);
  });

  it("gives another version only the nodes pinned to it", () => {
    const retired = versionUsedBy(usedBy, version("v1", "retired"));
    expect(names(retired)).toEqual(["w1:b"]);
    expect(retired.hidden).toEqual([{ in_use: false, version_ids: ["v1"] }]);
    expect(isUsed(versionUsedBy(usedBy, version("v9", "candidate")))).toBe(false);
  });
});

describe("activeChangeImpact", () => {
  it("separates the nodes that switch from those pinned to the version being retired", () => {
    const { switching, keeping } = activeChangeImpact(usedBy, "v2");
    expect(names(switching)).toEqual(["w1:a"]);
    expect(switching.hidden).toHaveLength(1);
    expect(names(keeping)).toEqual(["w2:c"]);
    expect(keeping.hidden).toHaveLength(0);
  });

  it("counts nobody as pinned when the model has no Active version", () => {
    expect(isUsed(activeChangeImpact(usedBy, undefined).keeping)).toBe(false);
  });
});

describe("what blocks a delete", () => {
  it("is a workflow in use, seen or not, and never a saved version or a training pipeline", () => {
    expect(names(inUse(usedBy))).toEqual(["w1:a,b", "w2:c"]);
    expect(isUsed(inUse({ workflows: [], hidden: [usedBy.hidden[0]], pipelines: [] }))).toBe(true);
    expect(isUsed(inUse({ workflows: [usedBy.workflows[2]], hidden: [], pipelines: usedBy.pipelines }))).toBe(false);
  });
});

describe("labels", () => {
  it("names the agent, or the workflow without one, and counts hidden workflows", () => {
    expect(usageWorkflowLabel(usedBy.workflows[0])).toBe("One (version 2)");
    expect(usageWorkflowLabel(usedBy.workflows[1])).toBe("f2 (version 1)");
    expect([hiddenLabel(0), hiddenLabel(1), hiddenLabel(2)]).toEqual([
      null,
      "1 workflow you don't have access to",
      "2 workflows you don't have access to",
    ]);
  });
});

describe("runVersionStage", () => {
  it("finds the version a run made, Active first, and null when it made none", () => {
    const versions = [
      { pipeline_run_id: "r1", stage: "retired" as const },
      { pipeline_run_id: "r1", stage: "active" as const },
      { pipeline_run_id: "r2", stage: "candidate" as const },
    ];
    expect(["r1", "r2", "r3"].map((id) => runVersionStage({ id }, versions))).toEqual(["active", "candidate", null]);
    expect(runVersionStage({ id: "r1" }, undefined)).toBeNull();
  });
});
