import {
  NAMESPACE_HEADER,
  namespaceForUrl,
  readPickedNamespace,
  savePickedNamespace,
  usableNamespace,
} from '@app/lib/namespace';
import { NamespaceList } from '@app/types/namespace';
import { create } from 'zustand';

interface AppNamespaces {
  enforced: boolean;
  /** The namespace this tab works in; null for all of them. */
  picked: string | null;
}

type State = {
  /** By app, once its namespaces have been asked for. */
  apps: Record<string, AppNamespaces>;
  /** The switcher is open because something needs a namespace. */
  asking: boolean;
};

type Action = {
  /**
   * Takes over what the server says; without a list, namespaces are left out of everything.
   * A new tab starts with `asked`, or else with what was picked last.
   */
  settle: (appId: string, list: NamespaceList | undefined, asked?: string | null) => void;
  pick: (appId: string, name: string | null) => void;
  setAsking: (asking: boolean) => void;
};

export const useNamespaceStore = create<State & Action>((set, get) => ({
  apps: {},
  asking: false,
  settle: (appId, list, asked) => {
    const current = get().apps[appId];
    // Once this tab has one, another tab's choice does not change it.
    const wanted = current ? current.picked : (asked ?? readPickedNamespace(appId));
    const picked = usableNamespace(wanted, list);
    const enforced = list?.enforcement === 'enforce';
    if (list && wanted && !picked && readPickedNamespace(appId) === wanted) savePickedNamespace(appId, null);
    if (current?.picked === picked && current.enforced === enforced) return;
    set(({ apps }) => ({ apps: { ...apps, [appId]: { enforced, picked } } }));
  },
  pick: (appId, name) => {
    savePickedNamespace(appId, name);
    set(({ apps }) => ({ apps: { ...apps, [appId]: { enforced: true, picked: name } }, asking: false }));
  },
  setAsking: (asking) => set({ asking }),
}));

/** The header that names the picked namespace, for a request to `url`; empty when there is none to send. */
export const namespaceHeaders = (url: string): Record<string, string> => {
  const name = namespaceForUrl(url, (appId) => useNamespaceStore.getState().apps[appId]?.picked);
  return name ? { [NAMESPACE_HEADER]: name } : {};
};
