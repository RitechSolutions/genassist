import React, { createContext, useContext, useEffect, useMemo, useRef, useState } from 'react';
import { toast } from 'react-hot-toast';
import { probeApiHealth } from '@/config/api';
import {
  getServerStatus,
  isRelapse,
  setServerDown,
  subscribeServerStatus,
  type ServerStatus,
} from '@/config/serverStatus';

type Ctx = { status: ServerStatus; isOffline: boolean };

const C = createContext<Ctx | undefined>(undefined);

export const ServerStatusProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const [status, setStatus] = useState<ServerStatus>(() => getServerStatus());
  const [isOffline, setIsOffline] = useState<boolean>(typeof navigator !== 'undefined' ? !navigator.onLine : false);

  const offlineRef = useRef(isOffline);

  useEffect(() => {
    const unsub = subscribeServerStatus(setStatus);
    const onOnline = () => {
      if (!offlineRef.current) return;
      offlineRef.current = false;
      // A network doesn't mean the server is reachable (e.g. the VPN is still down),
      // so it counts as down until a health check succeeds.
      setServerDown();
      setIsOffline(false);
      void probeApiHealth();
    };
    const onOffline = () => {
      offlineRef.current = true;
      setIsOffline(true);
    };
    window.addEventListener('online', onOnline);
    window.addEventListener('offline', onOffline);
    return () => { unsub(); window.removeEventListener('online', onOnline); window.removeEventListener('offline', onOffline); };
  }, []);

  // Tell the user when the connection comes back after an outage, but don't repeat it
  // while the connection keeps dropping.
  const isDown = isOffline || status.down;
  const wasDown = useRef(isDown);
  useEffect(() => {
    if (wasDown.current && !isDown && !isRelapse()) {
      toast.success('Back online', { id: 'connection-restored' });
    }
    wasDown.current = isDown;
  }, [isDown]);

  const value = useMemo(() => ({ status, isOffline }), [status, isOffline]);

  return <C.Provider value={value}>{children}</C.Provider>;
};

export const useServerStatus = (): Ctx => {
  const ctx = useContext(C);
  if (!ctx) throw new Error('useServerStatus must be used inside ServerStatusProvider');
  return ctx;
};

