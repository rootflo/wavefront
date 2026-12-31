import { NamespaceItem, NamespaceList } from '@app/types/namespace';

export const NAMESPACE_HEADER = 'X-Flo-Namespace';
/** The whole deployment, for calls that are about no one namespace. */
export const ALL_NAMESPACES = '*';
/** What named no namespace is in this one, so it can't be renamed or deleted. */
export const DEFAULT_NAMESPACE = 'default';

/** floware routes that always work on the whole deployment, whatever is picked. */
const DEPLOYMENT_PATHS = [
  /^v1\/(namespaces|users|groups|developer|authenticators)(\/|$)/,
  /^v1\/email-connections\/[^/]+\/set-primary$/,
];

/** The app and floware path of a URL that goes to floware through the console. */
const parseFlowareUrl = (url: string) => {
  const match = url.match(/\/v1\/([^/]+)\/floware\/([^?#]*)/);
  return match ? { appId: decodeURIComponent(match[1]), path: match[2] } : null;
};

/** The namespace to name in a request to `url`, or undefined to name none, which means all of them. */
export const namespaceForUrl = (
  url: string,
  pickedIn: (appId: string) => string | null | undefined
): string | undefined => {
  const floware = parseFlowareUrl(url);
  const picked = floware && pickedIn(floware.appId);
  if (!picked) return undefined;
  return DEPLOYMENT_PATHS.some((path) => path.test(floware.path)) ? ALL_NAMESPACES : picked;
};

/** The namespace with this name, or that had it before it was renamed. */
export const findNamespace = (namespaces: NamespaceItem[], name: string | null): NamespaceItem | undefined =>
  name === null ? undefined : namespaces.find((item) => item.name === name || item.old_names?.includes(name));

/** What the one called `name` is called now, if it can be used: only where namespaces are enforced. */
export const usableNamespace = (name: string | null, list: NamespaceList | undefined): string | null =>
  list?.enforcement === 'enforce' ? (findNamespace(list.namespaces, name)?.name ?? null) : null;

/** The list of the section that a page belongs to: the open item may not be in another namespace. */
export const sectionListPath = (pathname: string): string => {
  const [, apps, appId, section, page] = pathname.split('/');
  // The voice section has lists below it, and no pages of single items.
  const parts = section === 'voice-agents' && page ? [section, page] : [section];
  return ['', apps, appId, ...parts].join('/');
};

/** Names the namespace in the address of a page that is opened in a new tab; `*` for all of them. */
export const NAMESPACE_PARAM = 'namespace';

/** Names the namespace of the item a page is about: a copy in another namespace has the same id. */
export const ITEM_NAMESPACE_PARAM = 'in';

/** The headers of a request about an item of `namespace`. */
export const itemHeaders = (namespace?: string | null): Record<string, string> =>
  namespace ? { [NAMESPACE_HEADER]: namespace } : {};

/** `path` to the page of an item of `namespace`. */
export const itemPath = (path: string, namespace?: string | null): string =>
  namespace ? `${path}${path.includes('?') ? '&' : '?'}${ITEM_NAMESPACE_PARAM}=${encodeURIComponent(namespace)}` : path;

/** A row of a list that can hold the same id in several namespaces. */
export const rowKey = (row: { id: string; namespace?: string }): string => `${row.namespace ?? ''}/${row.id}`;

/**
 * One row per id, for a picker: the copy in `namespace`, or else the original, or else the first where rows don't
 * say which that is. `idOf` says what a row is picked by, where that is not its id.
 */
export const onePerId = <T extends { namespace?: string; is_original?: boolean }>(
  rows: T[],
  namespace: string | undefined,
  idOf: (row: T) => string = (row) => (row as T & { id: string }).id
): T[] => {
  const rank = (row: T) => (namespace !== undefined && row.namespace === namespace ? 2 : row.is_original ? 1 : 0);
  const chosen = new Map<string, T>();
  for (const row of rows) {
    const id = idOf(row);
    const held = chosen.get(id);
    if (!held || rank(row) > rank(held)) {
      chosen.set(id, row);
    }
  }
  return [...chosen.values()];
};

const PICKED_KEY = 'wavefront-namespaces';

const readAll = (): Record<string, string> => {
  try {
    const parsed: unknown = JSON.parse(localStorage.getItem(PICKED_KEY) ?? '{}');
    return parsed && typeof parsed === 'object' ? (parsed as Record<string, string>) : {};
  } catch {
    return {};
  }
};

/** What was picked last in this app, in any tab. */
export const readPickedNamespace = (appId: string): string | null => {
  const name = readAll()[appId];
  return typeof name === 'string' ? name : null;
};

export const savePickedNamespace = (appId: string, name: string | null) => {
  // Read again: another tab may have picked one for another app.
  const all = readAll();
  if (name) all[appId] = name;
  else delete all[appId];
  try {
    localStorage.setItem(PICKED_KEY, JSON.stringify(all));
  } catch {
    // Storage can be blocked; the choice then lasts as long as this tab.
  }
};
