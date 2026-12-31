import { ALL_NAMESPACES, ITEM_NAMESPACE_PARAM, NAMESPACE_PARAM } from '@app/lib/namespace';
import { useNamespaceStore } from '@app/store';
import { useParams, useSearchParams } from 'react-router';

/** The namespace of the item this page was opened for, to pass to every read and write of it. */
export const useItemNamespace = (): string | undefined => useSearchParams()[0].get(ITEM_NAMESPACE_PARAM) || undefined;

/** The namespace this tab works in, inside an app's pages. */
export const useNamespace = () => {
  const { app = '' } = useParams<{ app: string }>();
  const current = useNamespaceStore((state) => state.apps[app]);
  const setAsking = useNamespaceStore((state) => state.setAsking);
  const enforced = current?.enforced ?? false;
  /** The one that was picked, or null: all of them, or namespaces are not enforced. */
  const picked = current?.picked ?? null;
  const showsAll = enforced && !picked;

  return {
    enforced,
    picked,
    /** True while lists hold the things of every namespace, and so have to say whose each one is. */
    showsAll,
    /** The address of a page for a new tab, which would otherwise start with what any tab picked last. */
    forNewTab: (path: string) =>
      enforced
        ? `${path}${path.includes('?') ? '&' : '?'}${NAMESPACE_PARAM}=${encodeURIComponent(picked ?? ALL_NAMESPACES)}`
        : path,
    /**
     * Wraps the start of creating something that has no namespace field of its own. With all namespaces
     * picked, floware could not know where it belongs, so this opens the switcher instead.
     */
    inNamespace: (create: () => void) => () => (showsAll ? setAsking(true) : create()),
  };
};
