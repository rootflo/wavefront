import { QueryClient } from '@tanstack/react-query';
import { describe, expect, it } from 'vitest';
import { getAgentKey } from './query-keys';

describe('the key of an item that has copies', () => {
  it('differs by namespace, and the one without names every copy', async () => {
    const client = new QueryClient();
    const acme = getAgentKey('app-1', 'a1', undefined, 'acme');
    const beta = getAgentKey('app-1', 'a1', undefined, 'beta');
    client.setQueryData(acme, 'acme');
    client.setQueryData(beta, 'beta');
    expect(client.getQueryData(acme)).toBe('acme');

    await client.invalidateQueries({ queryKey: getAgentKey('app-1', 'a1') });
    expect(client.getQueryState(acme)?.isInvalidated).toBe(true);
    expect(client.getQueryState(beta)?.isInvalidated).toBe(true);
  });
});
