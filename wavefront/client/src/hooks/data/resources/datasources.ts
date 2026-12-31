import floConsoleService from '@app/api';
import { Datasource, DynamicQuery, ReadDynamicQueryData } from '@app/types/datasource';
import { useQueryInit } from '@app/lib/react-query';
import { UseQueryResult } from '@tanstack/react-query';
import { useResourceMutation } from './use-resource-mutation';
import {
  getAllDatasourcesKey,
  getDatasourceKey,
  getAllDynamicQueriesKey,
  readDynamicQueryKey,
  getDatasourceResourcesKey,
} from '../query-keys';

// Reads

const getAllDatasourcesQueryFn = async () => {
  const {
    data: { data = { datasources: [] } },
  } = await floConsoleService.datasourcesService.getAllDatasources();
  return data.datasources;
};

const getDatasourceQueryFn = async (datasourceId: string, namespace?: string): Promise<Datasource | null> => {
  const response = await floConsoleService.in(namespace).datasourcesService.getDatasource(datasourceId);
  if (response.data?.data) {
    const responseData = response.data.data as {
      name?: string;
      type?: string;
      namespace?: string;
      config?: string | Record<string, unknown>;
      description?: string;
      created_at?: string;
      updated_at?: string;
    };
    return {
      id: datasourceId,
      name: responseData.name || 'Unknown',
      type: responseData.type || 'unknown',
      namespace: responseData.namespace,
      config: typeof responseData.config === 'string' ? JSON.parse(responseData.config) : responseData.config || {},
      description: responseData.description || '',
      created_at: responseData.created_at,
      updated_at: responseData.updated_at,
    };
  }
  return null;
};

const DYNAMIC_QUERIES_PAGE_SIZE = 200;

// Every page: search, bulk download and the upload duplicate check need the whole list.
const getAllDynamicQueriesQueryFn = async (datasourceId: string, namespace?: string): Promise<DynamicQuery[]> => {
  const queries: DynamicQuery[] = [];
  for (let offset = 0; ; ) {
    const response = await floConsoleService
      .in(namespace)
      .datasourcesService.getAllDynamicQueries(datasourceId, DYNAMIC_QUERIES_PAGE_SIZE, offset);
    const yamls = response.data?.data?.yamls ?? [];
    queries.push(...yamls);
    offset += yamls.length;
    if (!response.data?.data?.has_more || yamls.length === 0) return queries;
  }
};

const readDynamicQueryQueryFn = async (
  datasourceId: string,
  queryId: string,
  namespace?: string
): Promise<ReadDynamicQueryData | null> => {
  const response = await floConsoleService.in(namespace).datasourcesService.readDynamicQuery(datasourceId, queryId);
  if (response.data?.data) {
    return response.data.data;
  }
  return null;
};

const getDatasourceResourcesQueryFn = async (datasourceId: string, namespace?: string): Promise<string[]> => {
  const response = await floConsoleService.in(namespace).datasourcesService.getDatasourceResources(datasourceId);
  if (response.data?.data?.resources) {
    return response.data.data.resources;
  }
  return [];
};

export const useGetAllDatasources = (appId: string | undefined): UseQueryResult<Datasource[], Error> => {
  return useQueryInit(getAllDatasourcesKey(appId || ''), getAllDatasourcesQueryFn, !!appId);
};

export const useGetDatasource = (
  appId: string | undefined,
  datasourceId: string | undefined,
  namespace?: string
): UseQueryResult<Datasource | null, Error> => {
  return useQueryInit(
    getDatasourceKey(appId || '', datasourceId || '', namespace),
    () => getDatasourceQueryFn(datasourceId!, namespace),
    !!appId && !!datasourceId
  );
};

export const useGetAllDynamicQueries = (
  appId: string | undefined,
  datasourceId: string | undefined,
  namespace?: string
): UseQueryResult<DynamicQuery[], Error> => {
  return useQueryInit(
    getAllDynamicQueriesKey(appId || '', datasourceId || '', namespace),
    () => getAllDynamicQueriesQueryFn(datasourceId!, namespace),
    !!appId && !!datasourceId
  );
};

export const useReadDynamicQuery = (
  appId: string | undefined,
  datasourceId: string | undefined,
  queryId: string | undefined,
  namespace?: string
): UseQueryResult<ReadDynamicQueryData | null, Error> => {
  return useQueryInit(
    readDynamicQueryKey(appId || '', datasourceId || '', queryId || '', namespace),
    () => readDynamicQueryQueryFn(datasourceId!, queryId!, namespace),
    !!appId && !!datasourceId && !!queryId
  );
};

/** A SQL datasource's tables. Shared by the Info, Data and Operations tabs, so it's fetched once for all. */
export const useGetDatasourceResources = (
  appId: string | undefined,
  datasourceId: string | undefined,
  enabled = true,
  namespace?: string
): UseQueryResult<string[], Error> => {
  return useQueryInit(
    getDatasourceResourcesKey(appId || '', datasourceId || '', namespace),
    () => getDatasourceResourcesQueryFn(datasourceId!, namespace),
    enabled && !!appId && !!datasourceId
  );
};

// Writes

type DatasourceFields = { name: string; type: string; config: Record<string, unknown>; description?: string };

export const useCreateDatasource = (appId: string | undefined) =>
  useResourceMutation({
    mutationFn: ({ name, type, config, description }: DatasourceFields) =>
      floConsoleService.datasourcesService.createDatasource(name, type, config, description),
    successMessage: 'Datasource created successfully',
    errorMessage: 'Failed to create datasource',
    invalidate: () => [appId && getAllDatasourcesKey(appId)],
  });

export const useUpdateDatasource = (appId: string | undefined) =>
  useResourceMutation({
    mutationFn: ({
      datasourceId,
      name,
      type,
      config,
      description,
      namespace,
    }: DatasourceFields & { datasourceId: string; namespace?: string }) =>
      floConsoleService
        .in(namespace)
        .datasourcesService.updateDatasource(datasourceId, name, type, config, description),
    successMessage: 'Datasource updated successfully',
    errorMessage: 'Failed to update datasource',
    invalidate: ({ datasourceId }) =>
      appId ? [getAllDatasourcesKey(appId), getDatasourceKey(appId, datasourceId)] : [],
  });

export const useDeleteDatasource = (appId: string | undefined) =>
  useResourceMutation({
    mutationFn: ({ datasourceId, namespace }: { datasourceId: string; namespace?: string }) =>
      floConsoleService.in(namespace).datasourcesService.deleteDatasource(datasourceId),
    successMessage: 'Datasource deleted successfully',
    errorMessage: 'Failed to delete datasource',
    invalidate: () => [appId && getAllDatasourcesKey(appId)],
  });

/** The dynamic query API reports success as meta.code 1 rather than through the HTTP status. */
const SUCCESS_CODE = 1;

/** Creates a dynamic query, or replaces one with the same id (the API has a single save endpoint). */
export const useSaveDynamicQuery = (appId: string | undefined, datasourceId: string | undefined, namespace?: string) =>
  useResourceMutation({
    mutationFn: async ({ content, isUpdate }: { content: string; isUpdate?: boolean; queryId?: string }) => {
      const service = floConsoleService.in(namespace).datasourcesService;
      const response = await service.createDynamicQuery(datasourceId!, content);
      if (response.data.meta?.code !== SUCCESS_CODE) {
        throw new Error(`Error while ${isUpdate ? 'updating' : 'creating'} dynamic query`);
      }
      return response;
    },
    successMessage: (_, { isUpdate }) => `Dynamic query ${isUpdate ? 'updated' : 'created'} successfully`,
    errorMessage: 'Error while saving dynamic query',
    invalidate: ({ queryId }) =>
      appId && datasourceId
        ? [getAllDynamicQueriesKey(appId, datasourceId), queryId && readDynamicQueryKey(appId, datasourceId, queryId)]
        : [],
  });

export const useDeleteDynamicQuery = (
  appId: string | undefined,
  datasourceId: string | undefined,
  namespace?: string
) =>
  useResourceMutation({
    mutationFn: async (queryId: string) => {
      const service = floConsoleService.in(namespace).datasourcesService;
      const response = await service.deleteDynamicQuery(datasourceId!, queryId);
      if (response?.data.meta?.code !== SUCCESS_CODE) throw new Error('Error while deleting dynamic query');
      return response;
    },
    successMessage: 'Dynamic query deleted successfully',
    errorMessage: 'Error while deleting dynamic query',
    invalidate: () => [appId && datasourceId && getAllDynamicQueriesKey(appId, datasourceId)],
  });
