import { useMemo } from "react";
import { useFeatureFlagVisible } from "@/components/featureFlag";
import { FeatureFlags } from "@/config/featureFlags";
import type { ReferenceKind } from "../utils/workflowReferences";
import { useAudioProvidersEnabled } from "./useAudioProviderConfig";

// Kinds whose feature is off, so they have no list to check ids against
export const useHiddenReferenceKinds = (): ReferenceKind[] => {
  const fallbackChainsEnabled = useFeatureFlagVisible(FeatureFlags.LLM_SETTINGS.SHOW_FALLBACK_CHAINS);
  const audioProvidersEnabled = useAudioProvidersEnabled();
  return useMemo(() => {
    const kinds: ReferenceKind[] = [];
    if (!fallbackChainsEnabled) kinds.push("fallbackChain");
    if (!audioProvidersEnabled) kinds.push("audioProvider");
    return kinds;
  }, [fallbackChainsEnabled, audioProvidersEnabled]);
};
