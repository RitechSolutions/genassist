import type {
  QuestionRunStatus,
  WriteQuestionsPayload,
} from "@/interfaces/testSuite.interface";
import { getQuestionRunStatus, writeQuestionsFromKnowledgeBase } from "@/services/testSuites";
import { isRunInProgress } from "./questionRun";

export interface StartAnswer {
  run: QuestionRunStatus;
  /** True when another run already held the dataset, so the one asked for was not started. */
  wasAlreadyRunning: boolean;
}

/** Asks for a run; the server answers with the run in progress instead when one already holds the dataset. */
export const startQuestionRun = async (
  suiteId: string,
  payload: WriteQuestionsPayload,
): Promise<StartAnswer> => {
  const answer = await writeQuestionsFromKnowledgeBase(suiteId, payload);
  if (!answer) throw new Error("The run did not start.");
  const isAnotherRun = answer.started !== true;
  return { run: answer, wasAlreadyRunning: isAnotherRun };
};

/** After a start that got no answer at all, the run the server may have started anyway; null when none is in progress. */
export const runAfterLostAnswer = async (suiteId: string, error: unknown): Promise<QuestionRunStatus | null> => {
  const hasAnswer = Boolean((error as { response?: unknown } | null)?.response);
  if (hasAnswer) return null;
  try {
    const run = await getQuestionRunStatus(suiteId);
    return run && isRunInProgress(run) ? run : null;
  } catch {
    return null;
  }
};
