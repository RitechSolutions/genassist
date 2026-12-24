export type FeatureDefault = string | number | boolean;

// 007 and 1,5 stay text; a number needs the plain form.
const NUMBER = /^[+-]?((0|[1-9]\d*)(\.\d*)?|\.\d+)([eE][+-]?\d+)?$/;

const NOT_A_VALUE = /^(null|none|nil|undefined|nan|[+-]?inf(inity)?)$/i;

/** Why a default can't be saved as typed: the Inference node refuses an empty value. */
export const defaultFieldError = (raw: string): string | undefined =>
  NOT_A_VALUE.test(raw.trim())
    ? `Leave the field empty for no default, or write "${raw.trim()}" in quotes to save it as text.`
    : undefined;

/**
 * The value typed in a feature's default field: a number, true/false or text.
 * Quotes keep a number or true/false as text. Undefined when the field is empty.
 */
export const readDefaultField = (raw: string): FeatureDefault | undefined => {
  const text = raw.trim();
  if (!text) return undefined;
  if (/^(true|false)$/i.test(text)) return text.toLowerCase() === "true";
  if (NUMBER.test(text) && Number.isFinite(Number(text))) return Number(text);
  if (text.length > 1 && text.startsWith('"') && text.endsWith('"')) {
    try {
      const quoted: unknown = JSON.parse(text);
      if (typeof quoted === "string") return quoted;
    } catch {
      // Not a quoted value after all, so it is the text itself.
    }
  }
  return text;
};

/** How a stored default is shown in its field, so readDefaultField reads the same value back. */
export const defaultFieldText = (value: FeatureDefault): string => {
  if (typeof value !== "string") return String(value);
  return readDefaultField(value) === value && !defaultFieldError(value) ? value : JSON.stringify(value);
};

/** The field text of every stored default, by feature name. */
export const defaultFieldTexts = (
  defaults: Record<string, FeatureDefault> | null | undefined
): Record<string, string> =>
  Object.fromEntries(Object.entries(defaults ?? {}).map(([name, value]) => [name, defaultFieldText(value)]));

/** The text in a feature's field. A feature can be named like something every object has ("constructor"). */
export const enteredText = (texts: Record<string, string>, feature: string): string =>
  Object.prototype.hasOwnProperty.call(texts, feature) ? texts[feature] : "";

/** The defaults to save: one per feature whose field is filled in. */
export const readDefaultFields = (
  features: string[],
  texts: Record<string, string>
): Record<string, FeatureDefault> => {
  const defaults: [string, FeatureDefault][] = [];
  for (const name of features) {
    const value = readDefaultField(enteredText(texts, name));
    if (value !== undefined) defaults.push([name, value]);
  }
  return Object.fromEntries(defaults);
};
