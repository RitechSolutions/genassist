import type { FieldSchema } from "@/interfaces/dynamicFormSchemas.interface";

export type ConnectionValue = string | number | string[];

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
): Record<string, ConnectionValue> {
  return fields.reduce((acc, field) => {
    if (current[field.name] !== undefined) return acc;
    const value =
      field.name === "model" && savedModel ? savedModel : field.default;
    if (value !== undefined) acc[field.name] = value as ConnectionValue;
    return acc;
  }, {} as Record<string, ConnectionValue>);
}
