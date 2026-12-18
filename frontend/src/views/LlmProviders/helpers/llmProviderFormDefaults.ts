import type { FieldSchema } from "@/interfaces/dynamicFormSchemas.interface";
import type { LLMProvider } from "@/interfaces/llmProvider.interface";

export type ConnectionValue = string | number | string[];
export type ConnectionData = Record<string, ConnectionValue>;

/** A request to fill a type's form defaults once its schema is loaded. */
export interface PendingFill {
  type: string;
  /** The provider's saved llm_model, while it keeps its own type. */
  savedModel?: string;
}

/**
 * The fill to run when the dialog shows `type`. The provider's saved model only
 * counts for its own type: switching to another type gets that type's defaults.
 */
export function pendingFillFor(
  type: string,
  provider?: Pick<LLMProvider, "llm_model_provider" | "llm_model"> | null
): PendingFill {
  return provider?.llm_model_provider === type && provider.llm_model
    ? { type, savedModel: provider.llm_model }
    : { type };
}

/**
 * Whether the saved model can go in the `model` field. A select only takes one
 * of its options: vLLM fine-tuned saves a display name in llm_model while its
 * options are api_url:::path values, so the name would save a model with no
 * base URL. A model a provider already uses is among the options (the model
 * catalog overlay adds it back), so OpenAI, Anthropic and the rest still match.
 */
function fitsField(field: FieldSchema, model: string): boolean {
  if (field.type !== "select") return true;
  return (field.options ?? []).some((option) => option.value === model);
}

/** Whether a field has no value yet, so its default may fill it. */
function isUnset(field: FieldSchema, value: unknown): boolean {
  // A select can't hold "": no option has that value, so "" means nothing was
  // picked (an empty select reports "", e.g. right after a Type switch).
  return value === undefined || (field.type === "select" && value === "");
}

/**
 * The defaults to add to a provider's connection data: one per field that has
 * a default and was never set. A saved 0, false or a field the user cleared
 * (null) is left alone, so it survives reopening the dialog.
 *
 * `savedModel` is the provider's `llm_model` when editing. It fills the `model`
 * field in place of the form default: seeded and migrated providers keep their
 * model only in `llm_model`, and the form default (gpt-3.5-turbo for OpenAI)
 * would otherwise be shown and then saved over it.
 */
export function connectionDefaults(
  fields: FieldSchema[],
  current: Record<string, unknown>,
  savedModel?: string | null
): ConnectionData {
  return fields.reduce((acc, field) => {
    if (!isUnset(field, current[field.name])) return acc;
    const value =
      field.name === "model" && savedModel && fitsField(field, savedModel)
        ? savedModel
        : field.default;
    if (value !== undefined) acc[field.name] = value as ConnectionValue;
    return acc;
  }, {} as ConnectionData);
}

/**
 * Runs a pending fill on the dialog's connection data. Returns the data to show
 * (the same object when nothing was missing) and, when the `model` field was
 * filled, the model the dialog saves as llm_model.
 */
export function fillConnectionData(
  current: ConnectionData,
  fields: FieldSchema[],
  savedModel?: string
): { connectionData: ConnectionData; model?: string } {
  const defaults = connectionDefaults(fields, current, savedModel);
  if (Object.keys(defaults).length === 0) return { connectionData: current };
  return {
    connectionData: { ...current, ...defaults },
    model: defaults.model !== undefined ? String(defaults.model) : undefined,
  };
}
