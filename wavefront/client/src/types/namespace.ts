import { IApiResponse } from '@app/lib/axios';

export interface NamespaceItem {
  name: string;
  /** What it was called before, which still leads to it. Missing, like the next, from an older floware. */
  old_names?: string[];
  description?: string | null;
  created_at: string;
  updated_at: string;
}

export interface NamespaceList {
  namespaces: NamespaceItem[];
  /** Missing from an older floware, which does not know it. */
  enforcement?: 'off' | 'report' | 'enforce';
}

export interface NamespaceListData {
  message: string;
  data: NamespaceList & { count: number };
}

export type NamespaceListResponse = IApiResponse<NamespaceListData>;

export interface CreateNamespaceRequest {
  name: string;
  description?: string | null;
}

export type UpdateNamespaceRequest = Partial<CreateNamespaceRequest>;

/** The `data` of a 409 from delete: how many it holds of each kind. */
export interface NamespaceContentsData {
  contents: Record<string, number>;
}

export interface NamespaceResource {
  kind: string;
  id: string;
  name: string;
  movable: boolean;
  /** Missing from an older floware, which cannot copy. */
  copyable?: boolean;
}

/** What to move or copy: the same id can be in several namespaces. */
export interface MoveItem {
  kind: string;
  id: string;
  namespace: string;
}

interface MoveEntity {
  kind: string;
  id: string;
  name: string;
  namespace?: string;
}

/** Something that stands in the way of a move or copy, or that is good to know. */
export interface MoveFinding {
  problem: string;
  message: string;
  locations?: { document: string; path?: string }[];
  sources?: { source: string; reason: string }[];
  /** The cached copies that may still be old. */
  copies?: string[];
}

export interface MoveResult {
  dry_run: boolean;
  blockers: MoveFinding[];
  warnings: MoveFinding[];
  /** Those whose YAML gets the new name of something that is moved or copied. */
  rewritten: (MoveEntity & { versions: number[] })[];
  /** The one or the other. What is copied includes what they use, if that was asked for. */
  moved?: MoveEntity[];
  copied?: MoveEntity[];
}
