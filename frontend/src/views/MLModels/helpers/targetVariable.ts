/**
 * The target to save for the one shown in the form. A name the file or the model
 * already has is sent exactly as it is, spaces included, since the server compares
 * it with the file's; only a name typed here is trimmed.
 */
export const targetToSave = (shown: string, fileTarget?: string | null, storedTarget?: string | null): string => {
  if (fileTarget) return fileTarget;
  return shown === storedTarget ? shown : shown.trim();
};
