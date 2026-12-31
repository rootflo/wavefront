import { IApiResponse } from '@app/lib/axios';
import { AxiosInstance } from 'axios';
import {
  CreateNamespaceRequest,
  MoveItem,
  MoveResult,
  NamespaceItem,
  NamespaceListData,
  NamespaceListResponse,
  NamespaceResource,
  UpdateNamespaceRequest,
} from '@app/types/namespace';

const namespacePath = (name: string) => `/v1/:appId/floware/v1/namespaces/${encodeURIComponent(name)}`;

type Wrapped<T> = Promise<IApiResponse<{ message: string; data: T }>>;

export class NamespaceService {
  constructor(private http: AxiosInstance) {}

  async listNamespaces(): Promise<NamespaceListResponse> {
    const response: IApiResponse<NamespaceListData> = await this.http.get(`/v1/:appId/floware/v1/namespaces`);
    return response;
  }

  async createNamespace(data: CreateNamespaceRequest): Wrapped<NamespaceItem> {
    return this.http.post(`/v1/:appId/floware/v1/namespaces`, data);
  }

  async updateNamespace(name: string, data: UpdateNamespaceRequest): Wrapped<NamespaceItem> {
    return this.http.patch(namespacePath(name), data);
  }

  async deleteNamespace(name: string): Promise<IApiResponse<{ message: string }>> {
    return this.http.delete(namespacePath(name));
  }

  async listResources(name: string): Wrapped<{ resources: NamespaceResource[] }> {
    return this.http.get(`${namespacePath(name)}/resources`);
  }

  /** Moves things, each from its `namespace`, into `target`, or with `dryRun` only says what that would do. */
  async moveResources(target: string, items: MoveItem[], dryRun: boolean): Wrapped<MoveResult> {
    return this.http.post(`${namespacePath(target)}/resources`, { items, dry_run: dryRun });
  }

  /** The same for copies, which keep their ids. `withUses` also copies what they use and `target` does not have. */
  async copyResources(target: string, items: MoveItem[], withUses: boolean, dryRun: boolean): Wrapped<MoveResult> {
    return this.http.post(`${namespacePath(target)}/copy`, { items, with_uses: withUses, dry_run: dryRun });
  }
}
