import { useEffect, useState } from "react";
import { AlertCircle, CheckCircle, HardDrive, Loader2 } from "lucide-react";
import { toast } from "react-hot-toast";
import { Alert, AlertDescription } from "@/components/alert";
import { Badge } from "@/components/badge";
import { Button } from "@/components/button";
import { DataSource } from "@/interfaces/dataSource.interface";
import {
  buildGoogleDriveOAuthUrl,
  createTempGoogleDriveDataSource,
  saveGoogleDriveConfiguration,
} from "@/services/dataSources";
import {
  acceptsSignIn,
  GOOGLE_DRIVE_SOURCE_TYPE,
  rememberGoogleSignIn,
  signedInAccount,
} from "../oauthSources";
import { GoogleConfigurationSelect } from "./GoogleConfigurationSelect";
import { useGoogleAppSettings } from "./useGoogleAppSettings";

interface GoogleDriveConnectionProps {
  dataSource?: DataSource;
  dataSourceName: string;
  onDataSourceCreated?: (id: string) => void;
}

const CONFIGURATION_UNAVAILABLE_MESSAGE =
  "The Google configuration of this data source is not available. It may be inactive or removed.";

const OTHER_TYPE_MESSAGE =
  "Create a new data source to connect Google Drive.";

function ConnectionBadge({ isConnected }: { isConnected: boolean }) {
  if (isConnected) {
    return (
      <Badge variant="success">
        <CheckCircle className="w-3 h-3 mr-1" />
        Connected
      </Badge>
    );
  }
  return (
    <Badge variant="outline">
      <AlertCircle className="w-3 h-3 mr-1" />
      Not Connected
    </Badge>
  );
}

export function GoogleDriveConnection({
  dataSource,
  dataSourceName,
  onDataSourceCreated,
}: GoogleDriveConnectionProps) {
  // A stored data source of another type keeps its own connection.
  const canConnectHere = acceptsSignIn(dataSource, GOOGLE_DRIVE_SOURCE_TYPE);
  const driveDataSource = canConnectHere ? dataSource : undefined;
  const savedAppSettingsId =
    (driveDataSource?.connection_data.app_settings_id as string) || "";
  const [appSettingsId, setAppSettingsId] = useState(savedAppSettingsId);
  const [isConnecting, setIsConnecting] = useState(false);
  const { settings, isLoading, reload } = useGoogleAppSettings();

  useEffect(() => {
    setAppSettingsId(savedAppSettingsId);
  }, [savedAppSettingsId]);

  const connectedEmail = signedInAccount(driveDataSource);
  const isConnected = connectedEmail !== undefined;
  // A finished sign-in belongs to one Google configuration, so it cannot be swapped afterwards.
  const isConfigurationFixed = isConnected;
  const selectedSetting = settings.find(
    (setting) => setting.id === appSettingsId,
  );
  const clientId = selectedSetting?.values?.gmail_client_id as
    | string
    | undefined;
  const isSavedConfigurationMissing =
    Boolean(savedAppSettingsId) &&
    !isLoading &&
    !settings.some((setting) => setting.id === savedAppSettingsId);

  const dataSourceIdForSignIn = async (): Promise<string> => {
    if (!driveDataSource?.id) {
      return createTempGoogleDriveDataSource(dataSourceName, appSettingsId);
    }
    const hasNewConfiguration = appSettingsId !== savedAppSettingsId;
    if (hasNewConfiguration) {
      await saveGoogleDriveConfiguration(
        driveDataSource.id,
        driveDataSource.connection_data,
        appSettingsId,
      );
    }
    return driveDataSource.id;
  };

  const startSignIn = async (googleClientId: string) => {
    const dataSourceId = await dataSourceIdForSignIn();
    onDataSourceCreated?.(dataSourceId);
    rememberGoogleSignIn(dataSourceId, GOOGLE_DRIVE_SOURCE_TYPE);
    window.location.href = buildGoogleDriveOAuthUrl(
      googleClientId,
      dataSourceId,
    );
  };

  const handleConnect = async () => {
    if (!canConnectHere) {
      toast.error(OTHER_TYPE_MESSAGE);
      return;
    }
    if (!dataSourceName.trim()) {
      toast.error("Data source name is required.");
      return;
    }
    if (!appSettingsId) {
      toast.error("Configuration variables are required.");
      return;
    }
    if (!selectedSetting) {
      toast.error(CONFIGURATION_UNAVAILABLE_MESSAGE);
      return;
    }
    if (!clientId) {
      toast.error("The selected configuration has no Google client ID.");
      return;
    }

    setIsConnecting(true);
    try {
      await startSignIn(clientId);
    } catch {
      toast.error("Could not start the Google Drive connection. Try again.");
      setIsConnecting(false);
    }
  };

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-2">
          <HardDrive className="w-5 h-5 text-blue-600 dark:text-blue-400" />
          <span className="font-medium">Google Drive Connection</span>
        </div>
        <ConnectionBadge isConnected={isConnected} />
      </div>

      <Alert>
        {isConnected ? (
          <CheckCircle className="h-4 w-4" />
        ) : (
          <AlertCircle className="h-4 w-4" />
        )}
        <AlertDescription>
          {isConnected ? (
            <>
              Connected to Google Drive account:{" "}
              <strong>{connectedEmail}</strong>
            </>
          ) : (
            "Please authorize Google Drive access before saving. GenAssist only gets access to files you pick and files it creates."
          )}
        </AlertDescription>
      </Alert>

      <GoogleConfigurationSelect
        settings={settings}
        selectedId={appSettingsId}
        disabled={isLoading || isConfigurationFixed}
        onSelect={setAppSettingsId}
        onSettingCreated={reload}
      />
      {isSavedConfigurationMissing && (
        <p className="text-sm text-red-500">
          {CONFIGURATION_UNAVAILABLE_MESSAGE}
        </p>
      )}

      <Button
        type="button"
        onClick={handleConnect}
        disabled={isConnecting}
        variant={isConnected ? "outline" : "default"}
        className="w-full"
      >
        {isConnecting && <Loader2 className="mr-2 h-4 w-4 animate-spin" />}
        <HardDrive className="mr-2 h-4 w-4" />
        {isConnected ? "Reauthorize Google Drive" : "Connect Google Drive"}
      </Button>
    </div>
  );
}
