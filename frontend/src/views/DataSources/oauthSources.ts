import { DataSource } from "@/interfaces/dataSource.interface";

export const GMAIL_SOURCE_TYPE = "gmail";
export const GOOGLE_DRIVE_SOURCE_TYPE = "google_drive";

// Data source types that connect through a provider sign-in instead of a form.
const OAUTH_SOURCE_LABELS: Record<string, string> = {
  [GMAIL_SOURCE_TYPE]: "Gmail",
  o365: "Office 365",
  [GOOGLE_DRIVE_SOURCE_TYPE]: "Google Drive",
};

export const isOAuthSource = (sourceType?: string): boolean =>
  Object.keys(OAUTH_SOURCE_LABELS).includes(sourceType ?? "");

export const oauthSourceLabel = (sourceType?: string): string =>
  OAUTH_SOURCE_LABELS[sourceType ?? ""] ?? OAUTH_SOURCE_LABELS[GMAIL_SOURCE_TYPE];

/** The account a data source is signed in with, if its sign-in has finished. */
export const signedInAccount = (
  dataSource?: Pick<DataSource, "connection_data">,
): string | undefined => {
  const email = dataSource?.connection_data?.user_email;
  return typeof email === "string" && email !== "" ? email : undefined;
};

/** Whether a sign-in of this type can be saved into the data source: a new one, or one already of that type. */
export const acceptsSignIn = (
  dataSource: DataSource | undefined,
  sourceType: string,
): boolean =>
  !dataSource?.id || dataSource.source_type.toLowerCase() === sourceType;

/** Whether the half-created data source in the form is the one this sign-in panel created. */
export const isOwnPendingSource = (
  formDataSourceId: string | undefined,
  createdByPanelId: string | undefined,
): boolean =>
  formDataSourceId !== undefined && formDataSourceId === createdByPanelId;

/** Whether the data source has a finished provider sign-in for the selected type. */
export const isSignInComplete = (
  dataSource: DataSource,
  selectedType: string,
): boolean => {
  const storedType = dataSource.source_type.toLowerCase();
  if (storedType !== selectedType) return false;
  if (storedType === GOOGLE_DRIVE_SOURCE_TYPE) {
    return signedInAccount(dataSource) !== undefined;
  }
  return dataSource.oauth_status === "connected";
};

const signInMarkerKey = (dataSourceId: string) =>
  `google-sign-in:${dataSourceId}`;

/** Notes which kind of Google connection is signing in, so the return page can name it. */
export const rememberGoogleSignIn = (
  dataSourceId: string,
  sourceType: string,
): void => {
  sessionStorage.setItem(signInMarkerKey(dataSourceId), sourceType);
};

/** The kind of Google connection that is returning from sign-in; Gmail when none was noted. */
export const googleSignInSourceType = (dataSourceId: string | null): string => {
  if (!dataSourceId) return GMAIL_SOURCE_TYPE;
  const notedType = sessionStorage.getItem(signInMarkerKey(dataSourceId));
  return notedType ?? GMAIL_SOURCE_TYPE;
};
