import { useCallback, useEffect, useState } from "react";
import { AppSetting } from "@/interfaces/app-setting.interface";
import { getAllAppSettings } from "@/services/appSettings";

// The Google client ID and secret are saved under the "Gmail" configuration type.
const GOOGLE_APP_SETTING_TYPE = "gmail";

const isActiveGoogleSetting = (setting: AppSetting): boolean =>
  setting.type.toLowerCase() === GOOGLE_APP_SETTING_TYPE &&
  setting.is_active === 1;

export function useGoogleAppSettings() {
  const [settings, setSettings] = useState<AppSetting[]>([]);
  const [isLoading, setIsLoading] = useState(true);

  const reload = useCallback(async () => {
    setIsLoading(true);
    try {
      const allSettings = await getAllAppSettings();
      setSettings(allSettings.filter(isActiveGoogleSetting));
    } catch {
      setSettings([]);
    } finally {
      setIsLoading(false);
    }
  }, []);

  useEffect(() => {
    reload();
  }, [reload]);

  return { settings, isLoading, reload };
}
