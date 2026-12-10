/**
 * Programmable Voice flows — server state. Every key starts with the scope's
 * root (`['pv', <user id>, <customer>]`), and every request carries the
 * scope's customer, so the admin customer-view path reads the previewed
 * customer's flows and never another's.
 */
import { useCallback, useMemo } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  createFlow,
  deleteFlow,
  duplicateFlow,
  getFlow,
  listFlowTemplates,
  listFlowVersions,
  listFlows,
  newIdempotencyKey,
} from '../../../api/pv';
import type { PvFlow } from '../../../types/pvFlow';
import { isNotFound } from '../errors';
import { usePvScope } from '../scope';

export function useFlowKeys() {
  const { queryRoot } = usePvScope();
  return useMemo(
    () => ({
      all: [...queryRoot, 'flows'] as const,
      list: [...queryRoot, 'flows', 'list'] as const,
      templates: [...queryRoot, 'flows', 'templates'] as const,
      flow: (id: string) => [...queryRoot, 'flows', 'one', id] as const,
      versions: (id: string) => [...queryRoot, 'flows', 'versions', id] as const,
      numbers: [...queryRoot, 'numbers'] as const,
    }),
    [queryRoot],
  );
}

export function useFlows(enabled = true) {
  const { apiCustomer } = usePvScope();
  const keys = useFlowKeys();
  return useQuery({ queryKey: keys.list, queryFn: () => listFlows(apiCustomer), enabled });
}

export function useFlowTemplates(enabled = true) {
  const { apiCustomer } = usePvScope();
  const keys = useFlowKeys();
  return useQuery({ queryKey: keys.templates, queryFn: () => listFlowTemplates(apiCustomer), enabled, staleTime: 10 * 60_000 });
}

/** One flow with its draft. Never refetched behind the builder's back: the builder owns the draft while it is open. */
export function useFlow(id: string) {
  const { apiCustomer } = usePvScope();
  const keys = useFlowKeys();
  return useQuery({
    queryKey: keys.flow(id),
    queryFn: () => getFlow(apiCustomer, id),
    staleTime: Infinity,
    gcTime: 0,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
    retry: (failures, error) => !isNotFound(error) && failures < 2,
  });
}

export function useFlowVersions(id: string, enabled: boolean) {
  const { apiCustomer } = usePvScope();
  const keys = useFlowKeys();
  return useQuery({ queryKey: keys.versions(id), queryFn: () => listFlowVersions(apiCustomer, id), enabled, staleTime: 0 });
}

/** Puts a flow the API just answered with where the builder reads it, and refreshes the lists that name it. */
export function useFlowAnswered(): (flow: PvFlow, also?: { numbers?: boolean; versions?: boolean }) => void {
  const queryClient = useQueryClient();
  const keys = useFlowKeys();
  return useCallback(
    (flow, also = {}) => {
      queryClient.setQueryData(keys.flow(flow.id), flow);
      void queryClient.invalidateQueries({ queryKey: keys.list });
      if (also.versions) void queryClient.invalidateQueries({ queryKey: keys.versions(flow.id) });
      if (also.numbers) void queryClient.invalidateQueries({ queryKey: keys.numbers });
    },
    [queryClient, keys],
  );
}

/** Create, copy and delete, from the list. */
export function useFlowChanges() {
  const { apiCustomer } = usePvScope();
  const keys = useFlowKeys();
  const queryClient = useQueryClient();
  const refresh = (): void => {
    void queryClient.invalidateQueries({ queryKey: keys.list });
  };

  const create = useMutation({
    mutationFn: (input: { name: string; template?: string; idempotencyKey: string }) =>
      createFlow(apiCustomer, input.template === undefined ? { name: input.name } : { name: input.name, template: input.template }, input.idempotencyKey),
    onSuccess: refresh,
  });
  const duplicate = useMutation({
    mutationFn: (id: string) => duplicateFlow(apiCustomer, id, newIdempotencyKey()),
    onSuccess: refresh,
  });
  const remove = useMutation({ mutationFn: (id: string) => deleteFlow(apiCustomer, id), onSuccess: refresh });
  return { create, duplicate, remove };
}
