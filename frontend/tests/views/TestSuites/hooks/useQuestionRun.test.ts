import { describe, expect, it, vi } from "vitest";
import { QueryClient } from "@tanstack/react-query";

vi.mock("@/services/testSuites", () => ({ getQuestionRunStatus: vi.fn() }));

import type { QuestionRunStatus } from "@/interfaces/testSuite.interface";
import { type FollowedRun, IDLE_RUN, afterStatusAnswer } from "@/views/TestSuites/helpers/questionRun";
import { showAnsweredRun } from "@/views/TestSuites/hooks/useQuestionRun";

const run = (fields: Partial<QuestionRunStatus>): QuestionRunStatus => ({ ...IDLE_RUN, ...fields });

describe("showAnsweredRun", () => {
  it("keeps the run just started when an older status check answers after it", async () => {
    const client = new QueryClient();
    const key = ["question-run", "s1"];
    let answerCheck: (value: FollowedRun) => void = () => {};
    const inFlight = client
      .fetchQuery({ queryKey: key, queryFn: () => new Promise<FollowedRun>((resolve) => (answerCheck = resolve)) })
      .catch(() => undefined);
    const started = run({ status: "queued", run_id: "r1", started: true });

    await showAnsweredRun(client, key, started);
    answerCheck(afterStatusAnswer(IDLE_RUN));
    await inFlight;

    expect(client.getQueryData(key)).toEqual(afterStatusAnswer(started));
  });

  it("shows the run when no status check is in flight", async () => {
    const client = new QueryClient();
    const started = run({ status: "queued", run_id: "r2", started: true });

    await showAnsweredRun(client, ["question-run", "s2"], started);

    expect(client.getQueryData(["question-run", "s2"])).toEqual(afterStatusAnswer(started));
  });
});
