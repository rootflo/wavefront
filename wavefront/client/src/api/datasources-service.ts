import { IApiResponse } from '@app/lib/axios';
import {
  AllDynamicQueriesResponse,
  DatasourceAuditLogsResponse,
  DatasourceRowsMutationResponse,
  DatasourceTableInsert,
  DatasourceTableUpdate,
  ExportDynamicQueryResponse,
  ListDatasourceAuditLogsParams,
  DatasourceData,
  DatasourceResourceRecordsData,
  DatasourceResourceRecordsResponse,
  DatasourceResourcesData,
  DatasourceResourcesResponse,
  DatasourceResponse,
  DeleteDatasourceResourceRowsData,
  DeleteDatasourceResourceRowsResponse,
  DeleteDynamicQueryResponse,
  ExecuteDynamicQueryResponse,
  GetDatasourceResourceParams,
  ListDatasourcesParams,
  ListDynamicQueriesParams,
  DatasourceListData,
  ReadDynamicQueryResponse,
  TestDatasourceData,
  TestDatasourceResponse,
  DynamicQueryResponse,
  DeleteDatasourceFileResponse,
  ListDatasourceFilesResponse,
  BrowseDatasourceFilesResponse,
  CreateDatasourceFolderResponse,
  BatchUploadDatasourceFilesResponse,
  UploadDatasourceFileResponse,
} from '@app/types/datasource';
import { AxiosInstance, AxiosResponse } from 'axios';
import { cleanListParams } from '@app/lib/pagination';
import { DynamicQueryRunOptions } from '@app/types/datasource';

const dynamicQueryRunParams = ({ filter, limit, offset }: DynamicQueryRunOptions) => ({
  ...(filter ? { $filter: filter } : {}),
  ...(limit !== undefined ? { limit } : {}),
  ...(offset !== undefined ? { offset } : {}),
});

export class DatasourcesService {
  constructor(private http: AxiosInstance) {}

  async createDatasource(
    name: string,
    type: string,
    config: Record<string, unknown>,
    description?: string
  ): Promise<DatasourceResponse> {
    const response: IApiResponse<DatasourceData> = await this.http.post(`/v1/:appId/floware/v1/datasources`, {
      name,
      type,
      config: JSON.stringify(config),
      description,
    });
    return response;
  }

  async getDatasource(datasourceId: string): Promise<DatasourceResponse> {
    const response: IApiResponse<DatasourceData> = await this.http.get(
      `/v1/:appId/floware/v1/datasources/${datasourceId}`
    );
    return response;
  }

  async updateDatasource(
    datasourceId: string,
    name: string,
    type: string,
    config: Record<string, unknown>,
    description?: string
  ): Promise<DatasourceResponse> {
    const response: IApiResponse<DatasourceData> = await this.http.patch(
      `/v1/:appId/floware/v1/datasources/${datasourceId}`,
      {
        name,
        type,
        config: JSON.stringify(config),
        description,
      }
    );
    return response;
  }

  async deleteDatasource(datasourceId: string): Promise<DatasourceResponse> {
    const response: IApiResponse<DatasourceData> = await this.http.delete(
      `/v1/:appId/floware/v1/datasources/${datasourceId}`
    );
    return response;
  }

  async testDatasource(datasourceId: string): Promise<TestDatasourceResponse> {
    const response: IApiResponse<TestDatasourceData> = await this.http.post(
      `/v1/:appId/floware/v1/datasources/${datasourceId}/test-connection`
    );
    return response;
  }

  /** One folder level (sub-folders + files directly in it), paged by the token the last page returned. */
  async browseFiles(
    datasourceId: string,
    params: { prefix?: string; page_size?: number; page_token?: string } = {}
  ): Promise<BrowseDatasourceFilesResponse> {
    return this.http.get(`/v1/:appId/floware/v1/datasources/${datasourceId}/files/browse`, {
      params,
    });
  }

  /** Upload several files in one request; `path` is each file's key relative to the base path. */
  async uploadFilesBatch(
    datasourceId: string,
    items: { file: File; path: string }[]
  ): Promise<BatchUploadDatasourceFilesResponse> {
    const formData = new FormData();
    items.forEach(({ file, path }) => {
      formData.append('files', file);
      formData.append('paths', path);
    });
    return this.http.post(`/v1/:appId/floware/v1/datasources/${datasourceId}/files/batch`, formData, {
      headers: { 'Content-Type': 'multipart/form-data' },
    });
  }

  /** Create an empty folder at `path`, relative to the datasource base path. */
  async createFolder(datasourceId: string, path: string): Promise<CreateDatasourceFolderResponse> {
    return this.http.post(`/v1/:appId/floware/v1/datasources/${datasourceId}/files/folders`, { path });
  }

  async listFiles(
    datasourceId: string,
    params: { prefix?: string; page_size?: number; page_number?: number } = {}
  ): Promise<ListDatasourceFilesResponse> {
    return this.http.get(`/v1/:appId/floware/v1/datasources/${datasourceId}/files/list`, {
      params,
    });
  }

  async uploadFile(datasourceId: string, file: File, path?: string): Promise<UploadDatasourceFileResponse> {
    const formData = new FormData();
    formData.append('file', file);
    if (path) {
      formData.append('path', path);
    }
    return this.http.post(`/v1/:appId/floware/v1/datasources/${datasourceId}/files`, formData, {
      headers: {
        'Content-Type': 'multipart/form-data',
      },
    });
  }

  /** `path` is the datasource://<datasource_id>/<key> path an upload returned, or a key relative to the datasource's base path. */
  async downloadFile(datasourceId: string, path: string): Promise<AxiosResponse<Blob>> {
    return this.http.get(`/v1/:appId/floware/v1/datasources/${datasourceId}/files`, {
      params: { path },
      responseType: 'blob',
    });
  }

  async deleteFile(datasourceId: string, path: string): Promise<DeleteDatasourceFileResponse> {
    return this.http.delete(`/v1/:appId/floware/v1/datasources/${datasourceId}/files`, {
      params: { path },
    });
  }

  async getAllDatasources(params?: ListDatasourcesParams): Promise<IApiResponse<DatasourceListData>> {
    const cleanParams = cleanListParams(params);
    return this.http.get(`/v1/:appId/floware/v1/datasources`, {
      params: cleanParams,
    });
  }

  async getDatasourceResources(datasourceId: string): Promise<DatasourceResourcesResponse> {
    const response: IApiResponse<DatasourceResourcesData> = await this.http.get(
      `/v1/:appId/floware/v1/datasources/${datasourceId}/resources`
    );
    return response;
  }

  async getDatasourceResourceData(
    datasourceId: string,
    resourceId: string,
    params: GetDatasourceResourceParams = {}
  ): Promise<DatasourceResourceRecordsResponse> {
    const response: IApiResponse<DatasourceResourceRecordsData> = await this.http.get(
      `/v1/:appId/floware/v1/datasources/${datasourceId}/resources/${encodeURIComponent(resourceId)}`,
      {
        params: {
          limit: params.limit ?? 10,
          offset: params.offset ?? 0,
          ...(params.$select ? { $select: params.$select } : {}),
          ...(params.$filter ? { $filter: params.$filter } : {}),
          ...(params.$orderby ? { $orderby: params.$orderby } : {}),
          ...(params.$groupby ? { $groupby: params.$groupby } : {}),
          ...(params.$expand ? { $expand: params.$expand } : {}),
          ...(params.$join ? { $join: params.$join } : {}),
        },
      }
    );
    return response;
  }

  async deleteDatasourceResourceRows(
    datasourceId: string,
    resourceId: string,
    filter: string
  ): Promise<DeleteDatasourceResourceRowsResponse> {
    const response: IApiResponse<DeleteDatasourceResourceRowsData> = await this.http.delete(
      `/v1/:appId/floware/v1/datasources/${datasourceId}/resources/${encodeURIComponent(resourceId)}`,
      {
        data: { filter },
      }
    );
    return response;
  }

  async insertDatasourceResourceRows(
    datasourceId: string,
    resourceId: string,
    rows: Record<string, unknown>[]
  ): Promise<DatasourceRowsMutationResponse> {
    return this.http.post(
      `/v1/:appId/floware/v1/datasources/${datasourceId}/resources/${encodeURIComponent(resourceId)}`,
      { data: rows }
    );
  }

  async updateDatasourceResourceRows(
    datasourceId: string,
    resourceId: string,
    filter: string,
    data: Record<string, unknown>
  ): Promise<DatasourceRowsMutationResponse> {
    return this.http.patch(
      `/v1/:appId/floware/v1/datasources/${datasourceId}/resources/${encodeURIComponent(resourceId)}`,
      { filter, data }
    );
  }

  /** All tables in one transaction; Postgres only, other types answer 501. */
  async insertDatasourceRowsMulti(
    datasourceId: string,
    inserts: DatasourceTableInsert[]
  ): Promise<DatasourceRowsMutationResponse> {
    return this.http.post(`/v1/:appId/floware/v1/datasources/${datasourceId}/resources/insert`, { inserts });
  }

  /** All tables in one transaction; Postgres only, other types answer 501. */
  async updateDatasourceRowsMulti(
    datasourceId: string,
    updates: DatasourceTableUpdate[],
    requireAllMatched = true
  ): Promise<DatasourceRowsMutationResponse> {
    return this.http.patch(`/v1/:appId/floware/v1/datasources/${datasourceId}/resources/update`, {
      updates,
      require_all_matched: requireAllMatched,
    });
  }

  async listDatasourceAuditLogs({
    filter_params,
    ...params
  }: ListDatasourceAuditLogsParams = {}): Promise<DatasourceAuditLogsResponse> {
    // The backend reads a row's columns as `param.<column>=<value>`.
    const rowParams = Object.fromEntries(
      Object.entries(filter_params ?? {}).map(([column, value]) => [`param.${column}`, value])
    );
    return this.http.get(`/v1/:appId/floware/v1/datasource-audit-logs`, { params: { ...params, ...rowParams } });
  }

  async createDynamicQuery(dataSourceId: string, dynamicQuery: string): Promise<DynamicQueryResponse> {
    const response = await this.http.put(`/v1/:appId/floware/v1/${dataSourceId}/dynamic-queries`, {
      dynamic_query: dynamicQuery,
    });
    return response;
  }

  async getAllDynamicQueries(
    dataSourceId: string,
    params?: ListDynamicQueriesParams
  ): Promise<AllDynamicQueriesResponse> {
    const cleanParams = cleanListParams(params);
    const response = await this.http.get(`/v1/:appId/floware/v1/${dataSourceId}/dynamic-queries`, {
      params: cleanParams,
    });
    return response;
  }

  async readDynamicQuery(dataSourceId: string, queryId: string): Promise<ReadDynamicQueryResponse> {
    const response = await this.http.get(`/v1/:appId/floware/v1/${dataSourceId}/dynamic-queries/${queryId}`);
    return response;
  }

  async deleteDynamicQuery(dataSourceId: string, queryId: string): Promise<DeleteDynamicQueryResponse> {
    const response = await this.http.delete(`/v1/:appId/floware/v1/${dataSourceId}/dynamic-queries/${queryId}`);
    return response;
  }

  async executeDynamicQuery(
    dataSourceId: string,
    queryId: string,
    params: Record<string, string>,
    options: DynamicQueryRunOptions = {}
  ): Promise<ExecuteDynamicQueryResponse> {
    const response = await this.http.post(
      `/v1/:appId/floware/v1/${dataSourceId}/dynamic-queries/${queryId}/execute`,
      { params: params },
      { params: dynamicQueryRunParams(options) }
    );
    return response;
  }

  /** Runs the query and stores the result as a CSV, answering with a short-lived download link. */
  async exportDynamicQuery(
    dataSourceId: string,
    queryId: string,
    params: Record<string, string>,
    options: DynamicQueryRunOptions = {}
  ): Promise<ExportDynamicQueryResponse> {
    return this.http.post(
      `/v1/:appId/floware/v1/${dataSourceId}/dynamic-queries/${queryId}/export`,
      { params },
      { params: { ...dynamicQueryRunParams({ limit: 1000, ...options }), force_fetch: 1 } }
    );
  }
}
