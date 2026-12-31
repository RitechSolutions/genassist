import { GOOGLE_DRIVE_SOURCE_TYPE } from "./oauthSources";

/** The source types the data source dialog offers; Google Drive only with its switch on. */
export function offeredSourceTypes(
  types: string[],
  googleDrive: boolean,
): string[] {
  return types.filter(
    (type) => googleDrive || type !== GOOGLE_DRIVE_SOURCE_TYPE,
  );
}
