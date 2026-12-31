// @vitest-environment jsdom
import floConsoleService from '@app/api';
import http from '@app/lib/axios';
import { useNamespaceStore } from '@app/store';
import { InternalAxiosRequestConfig } from 'axios';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const sent: InternalAxiosRequestConfig[] = [];
const header = () => sent[sent.length - 1]?.headers.get('X-Flo-Namespace');

beforeEach(() => {
  sent.length = 0;
  localStorage.clear();
  window.history.pushState({}, '', '/apps/app-1/secrets');
  useNamespaceStore.setState({ apps: { 'app-1': { enforced: true, picked: 'beta' } }, asking: false });
  http.defaults.adapter = async (config) => {
    sent.push(config);
    return { data: {}, status: 200, statusText: 'OK', headers: {}, config };
  };
});

describe('floConsoleService.in', () => {
  it('names the namespace of the item on every verb, over the picked one', async () => {
    const service = floConsoleService.in('acme').secretService;
    await service.getSecret('s1');
    expect(header()).toBe('acme');
    await service.updateSecret('s1', { value: 'v' });
    expect(header()).toBe('acme');
    expect(sent[sent.length - 1]?.headers.get('Content-Type')).toContain('application/json');
    await service.deleteSecret('s1');
    expect(header()).toBe('acme');
  });

  it('names it where namespaces are not enforced too', async () => {
    useNamespaceStore.setState({ apps: {} });
    await floConsoleService.in('acme').secretService.getSecret('s1');
    expect(header()).toBe('acme');
  });

  it('leaves the services as they are without one', async () => {
    expect(floConsoleService.in(undefined)).toBe(floConsoleService);
    await floConsoleService.in(undefined).secretService.getSecret('s1');
    expect(header()).toBe('beta');
  });

  it('names it on a streamed run', async () => {
    const fetched = vi.fn().mockResolvedValue({ ok: false, status: 500, text: async () => '', json: async () => ({}) });
    vi.stubGlobal('fetch', fetched);
    const service = floConsoleService.in('acme').agentService;
    await expect(service.streamInference('a1', 'hi', {}, { onEvent: vi.fn() })).rejects.toThrow();
    expect(fetched.mock.calls[0][1].headers['X-Flo-Namespace']).toBe('acme');
    vi.unstubAllGlobals();
  });
});
