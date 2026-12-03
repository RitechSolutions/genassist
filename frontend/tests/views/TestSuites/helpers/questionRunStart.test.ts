import { beforeEach, describe, expect, it, vi } from "vitest";

vi.mock("@/services/testSuites", () => ({
  getQuestionRunStatus: vi.fn(),
  writeQuestionsFromKnowledgeBase: vi.fn(),
}));

import type { QuestionRunStatus } from "@/interfaces/testSuite.interface";
import { getQuestionRunStatus, writeQuestionsFromKnowledgeBase } from "@/services/testSuites";
import { IDLE_RUN } from "@/views/TestSuites/helpers/questionRun";
import { runAfterLostAnswer, startQuestionRun } from "@/views/TestSuites/helpers/questionRunStart";

const readStatus = vi.mocked(getQuestionRunStatus);
const sendStart = vi.mocked(writeQuestionsFromKnowledgeBase);
const payload = { knowledge_base_id: "kb-mine", llm_provider_id: "model-1", sample_size: null };
const run = (fields: Partial<QuestionRunStatus>): QuestionRunStatus => ({ ...IDLE_RUN, ...fields });

beforeEach(() => vi.clearAllMocks());

describe("startQuestionRun", () => {
  it("asks for the run straight away, without reading the status first", async () => {
    const queued = run({ status: "queued", run_id: "r1", knowledge_base_id: "kb-mine", started: true });
    sendStart.mockResolvedValue(queued);

    expect(await startQuestionRun("s1", payload)).toEqual({ run: queued, wasAlreadyRunning: false });
    expect(sendStart).toHaveBeenCalledWith("s1", payload);
    expect(readStatus).not.toHaveBeenCalled();
  });

  it("says a run was already in progress when the server did not start this one, even from the same knowledge base", async () => {
    const theirs = run({ status: "running", run_id: "r9", knowledge_base_id: "kb-mine", started: false });
    sendStart.mockResolvedValue(theirs);

    expect(await startQuestionRun("s1", payload)).toEqual({ run: theirs, wasAlreadyRunning: true });
  });

  it("passes on a start request that fails, so the dialog can say why", async () => {
    sendStart.mockRejectedValue(new Error("Network Error"));

    await expect(startQuestionRun("s1", payload)).rejects.toThrow("Network Error");
  });

  it("fails when the server gives no answer to the start", async () => {
    sendStart.mockResolvedValue(null);

    await expect(startQuestionRun("s1", payload)).rejects.toThrow("The run did not start.");
  });
});

describe("runAfterLostAnswer", () => {
  const lost = Object.assign(new Error("Network Error"), { code: "ERR_NETWORK" });

  it("finds the run the server started when the start answer never arrived", async () => {
    const running = run({ status: "queued", run_id: "r1", knowledge_base_id: "kb-mine" });
    readStatus.mockResolvedValue(running);

    expect(await runAfterLostAnswer("s1", lost)).toEqual(running);
  });

  it("finds nothing when no run is in progress, so the start error stays", async () => {
    readStatus.mockResolvedValue(IDLE_RUN);

    expect(await runAfterLostAnswer("s1", lost)).toBeNull();
  });

  it("does not ask again when the server did answer, for example with a refusal", async () => {
    const refused = Object.assign(new Error("Conflict"), { response: { status: 409 } });

    expect(await runAfterLostAnswer("s1", refused)).toBeNull();
    expect(readStatus).not.toHaveBeenCalled();
  });

  it("finds nothing when the status cannot be read either", async () => {
    readStatus.mockRejectedValue(new Error("Network Error"));

    expect(await runAfterLostAnswer("s1", lost)).toBeNull();
  });
});
