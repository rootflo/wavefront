import floConsoleService from '@app/api';
import {
  CreateNamespaceRequest,
  MoveItem,
  MoveResult,
  NamespaceItem,
  NamespaceList,
  NamespaceResource,
  UpdateNamespaceRequest,
} from '@app/types/namespace';
import { useQueryInit } from '@app/lib/react-query';
import { useNotifyStore } from '@app/store';
import { useQuery, useQueryClient, UseQueryResult } from '@tanstack/react-query';
import { isAxiosError } from 'axios';
import { useResourceMutation } from './use-resource-mutation';
import { getNamespaceResourcesKey, getNamespacesKey } from '../query-keys';

/** All queries about an app: whatever is on a page may name a namespace, or something in one. */
const everythingIn = (appId: string | undefined) => ({
  predicate: ({ queryKey }: { queryKey: readonly unknown[] }) => queryKey[1] === appId,
});

// Reads

const listNamespaces = async (): Promise<NamespaceList> => {
  const response = await floConsoleService.namespaceService.listNamespaces();
  if (response.data?.meta?.status === 'success' && response.data.data?.data) {
    return response.data.data.data;
  }
  return { namespaces: [] };
};

/** The namespaces, and whether they are enforced. */
export const useGetNamespaceList = (appId: string | undefined): UseQueryResult<NamespaceList, Error> =>
  useQueryInit(getNamespacesKey(appId || ''), listNamespaces, !!appId);

/** The same query as {@link useGetNamespaceList}, for those who only need the names. */
export const useGetNamespaces = (appId: string | undefined): UseQueryResult<NamespaceItem[], Error> =>
  useQuery({
    queryKey: getNamespacesKey(appId || ''),
    queryFn: listNamespaces,
    select: (list) => list.namespaces,
    enabled: !!appId,
    retry: false,
    refetchOnWindowFocus: false,
  });

export const useGetNamespaceResources = (
  appId: string | undefined,
  name: string
): UseQueryResult<NamespaceResource[], Error> =>
  useQueryInit(
    getNamespaceResourcesKey(appId || '', name),
    async () => (await floConsoleService.namespaceService.listResources(name)).data.data?.data.resources ?? [],
    !!appId
  );

// Writes

export const useCreateNamespace = (appId: string | undefined) =>
  useResourceMutation({
    mutationFn: (data: CreateNamespaceRequest) => floConsoleService.namespaceService.createNamespace(data),
    successMessage: 'Namespace created successfully',
    errorMessage: 'Failed to create namespace',
    invalidate: () => [appId && getNamespacesKey(appId)],
  });

export const useUpdateNamespace = (appId: string | undefined) => {
  const queryClient = useQueryClient();
  return useResourceMutation({
    mutationFn: async ({ name, data }: { name: string; data: UpdateNamespaceRequest }) => {
      const response = await floConsoleService.namespaceService.updateNamespace(name, data);
      if (data.name) void queryClient.invalidateQueries(everythingIn(appId));
      return response;
    },
    successMessage: 'Namespace updated successfully',
    errorMessage: 'Failed to update namespace',
    invalidate: () => [appId && getNamespacesKey(appId)],
  });
};

export const useDeleteNamespace = (appId: string | undefined) =>
  useResourceMutation({
    mutationFn: (name: string) => floConsoleService.namespaceService.deleteNamespace(name),
    successMessage: 'Namespace deleted successfully',
    // A 409 (still in use) is shown by the page with what it holds.
    errorMessage: false,
    invalidate: () => [appId && getNamespacesKey(appId)],
  });

interface MoveRequest {
  target: string;
  items: MoveItem[];
  dryRun: boolean;
  /** To copy them instead, and whether with what they use. */
  copy?: { withUses: boolean };
}

/** Resolves to what the move or copy did or would do, also when something stands in its way. */
export const useMoveResources = (appId: string | undefined) => {
  const queryClient = useQueryClient();
  return useResourceMutation({
    mutationFn: async ({ target, items, dryRun, copy }: MoveRequest): Promise<MoveResult> => {
      try {
        const service = floConsoleService.namespaceService;
        const response = await (copy
          ? service.copyResources(target, items, copy.withUses, dryRun)
          : service.moveResources(target, items, dryRun));
        const result = response.data.data?.data;
        if (!result) throw new Error('The server did not say what this does');
        if (!dryRun) void queryClient.invalidateQueries(everythingIn(appId));
        return result;
      } catch (error) {
        const refused = isAxiosError(error) && error.response?.status === 409 && error.response.data?.data;
        if (refused) {
          // The answer says why, so the error every failed request shows is not needed.
          useNotifyStore.getState().reset();
          return refused as MoveResult;
        }
        throw error;
      }
    },
    errorMessage: 'Failed to move or copy',
  });
};
