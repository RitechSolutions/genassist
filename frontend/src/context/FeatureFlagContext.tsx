import React, { createContext, useContext, useState, useEffect, useRef, ReactNode } from 'react';
import { getFeatureFlagStates } from '@/services/featureFlags';
import { FeatureFlagState, ParsedFeatureFlag } from '@/interfaces/featureFlag.interface';
import { parseFeatureFlags, isFeatureEnabled as checkFeatureEnabled, getFeatureValue as getFeatureValueHelper } from '@/helpers/featureFlag';
import { isAuthenticated } from '@/services/auth';

interface FeatureFlagContextType {
  flags: FeatureFlagState[];
  loading: boolean;
  /** Latches true once the first fetch settles; never returns to false. */
  hydrated: boolean;
  error: string | null;
  isEnabled: (key: string) => boolean;
  getValue: (key: string) => string | null;
  getFeatureItems: (prefix: string) => ParsedFeatureFlag[];
  getFeatureItem: (key: string) => ParsedFeatureFlag | undefined;
  refreshFlags: () => Promise<void>;
}

const FeatureFlagContext = createContext<FeatureFlagContextType | undefined>(undefined);

interface FeatureFlagProviderProps {
  children: ReactNode;
}

export const FeatureFlagProvider: React.FC<FeatureFlagProviderProps> = ({ children }) => {
  const [flags, setFlags] = useState<FeatureFlagState[]>([]);
  const [loading, setLoading] = useState(true);
  const [hydrated, setHydrated] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const latestRequestRef = useRef(0);

  const fetchFlags = async () => {
    const requestId = ++latestRequestRef.current;
    const isLatestRequest = () => requestId === latestRequestRef.current;
    try {
      setLoading(true);
      const fetchedFlags = await getFeatureFlagStates();
      if (!isLatestRequest()) return;
      setFlags(fetchedFlags);
      setError(null);
    } catch (err) {
      if (!isLatestRequest()) return;
      // Never keep a previous user's states; screens read a missing flag as off
      setFlags([]);
      setError('Failed to load feature flags');
    } finally {
      if (isLatestRequest()) {
        setLoading(false);
        setHydrated(true);
      }
    }
  };

  // Every signed-in user may read the states, so this doesn't wait for /auth/me; sign-in calls refreshFlags
  useEffect(() => {
    if (!isAuthenticated()) {
      // no fetch runs for anonymous visitors, so flag state is already final
      setHydrated(true);
      return;
    }
    fetchFlags();
  }, []);

  const isEnabled = (key: string): boolean => {
    return checkFeatureEnabled(flags, key);
  };

  const getValue = (key: string): string | null => {
    return getFeatureValueHelper(flags, key);
  };

  const getFeatureItems = (prefix: string): ParsedFeatureFlag[] => {
    return parseFeatureFlags(flags, prefix);
  };

  const getFeatureItem = (key: string): ParsedFeatureFlag | undefined => {
    return getFeatureItems(key)[0];
  };

  const refreshFlags = async (): Promise<void> => {
    await fetchFlags();
  };

  const value = {
    flags,
    loading,
    hydrated,
    error,
    isEnabled,
    getValue,
    getFeatureItems,
    getFeatureItem,
    refreshFlags
  };

  return (
    <FeatureFlagContext.Provider value={value}>
      {children}
    </FeatureFlagContext.Provider>
  );
};

// eslint-disable-next-line react-refresh/only-export-components
export const useFeatureFlag = (): FeatureFlagContextType => {
  const context = useContext(FeatureFlagContext);
  if (context === undefined) {
    throw new Error('useFeatureFlag must be used within a FeatureFlagProvider');
  }
  return context;
}; 