import React, { createContext, useContext, useEffect, useMemo, useRef, useState } from 'react';
import { toast } from 'react-hot-toast';
import { getServerStatus, subscribeServerStatus, type ServerStatus } from '@/config/serverStatus';

type Ctx = { status: ServerStatus; isOffline: boolean };

const C = createContext<Ctx | undefined>(undefined);

export const ServerStatusProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const [status, setStatus] = useState<ServerStatus>(() => getServerStatus());
  const [isOffline, setIsOffline] = useState<boolean>(typeof navigator !== 'undefined' ? !navigator.onLine : false);

  useEffect(() => {
    const unsub = subscribeServerStatus(setStatus);
    const onOnline = () => setIsOffline(false);
    const onOffline = () => setIsOffline(true);
    window.addEventListener('online', onOnline);
    window.addEventListener('offline', onOffline);
    return () => { unsub(); window.removeEventListener('online', onOnline); window.removeEventListener('offline', onOffline); };
  }, []);

  // Tell the user when the connection comes back after an outage.
  const isDown = isOffline || status.down;
  const wasDown = useRef(isDown);
  useEffect(() => {
    if (wasDown.current && !isDown) {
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

