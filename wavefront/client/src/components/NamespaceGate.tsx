import { useGetNamespaceList } from '@app/hooks';
import { NAMESPACE_PARAM } from '@app/lib/namespace';
import { useNamespaceStore } from '@app/store';
import React, { useEffect } from 'react';
import { useParams, useSearchParams } from 'react-router';

/**
 * Holds an app's pages back until it is known whether their requests have to name a namespace, and which.
 * If that can't be found out they load without one.
 */
const NamespaceGate = ({ children }: { children: React.ReactNode }) => {
  const { app = '' } = useParams<{ app: string }>();
  const asked = useSearchParams()[0].get(NAMESPACE_PARAM);
  const { data: list, isPending } = useGetNamespaceList(app);
  const settle = useNamespaceStore((state) => state.settle);
  const current = useNamespaceStore((state) => state.apps[app]);

  useEffect(() => {
    if (app && !isPending) settle(app, list, asked);
  }, [app, isPending, list, asked, settle]);

  if (!current) return <div aria-busy className="h-full" />;
  // Another namespace is another set of things: every page starts again.
  return <React.Fragment key={current.picked}>{children}</React.Fragment>;
};

export default NamespaceGate;
