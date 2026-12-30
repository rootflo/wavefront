// @vitest-environment jsdom
import http from '@app/lib/axios';
import { readPickedNamespace, savePickedNamespace } from '@app/lib/namespace';
import { NamespaceList } from '@app/types/namespace';
import { AxiosHeaders, InternalAxiosRequestConfig } from 'axios';
import { beforeEach, describe, expect, it } from 'vitest';
import { namespaceHeaders, useNamespaceStore } from './namespace-store';

const URL = '/v1/app-1/floware/v1/secrets';
const list = (enforcement: NamespaceList['enforcement'], ...names: string[]): NamespaceList => ({
  enforcement,
  namespaces: names.map((name) => ({ name, created_at: '', updated_at: '' })),
});
const settle = (value: NamespaceList | undefined) => useNamespaceStore.getState().settle('app-1', value);

beforeEach(() => {
  localStorage.clear();
  useNamespaceStore.setState({ apps: {}, asking: false });
});

describe('the picked namespace', () => {
  it('starts with what was picked last, in this app only', () => {
    savePickedNamespace('app-1', 'acme');
    savePickedNamespace('app-2', 'beta');
    settle(list('enforce', 'acme', 'beta'));
    expect(namespaceHeaders(URL)).toEqual({ 'X-Flo-Namespace': 'acme' });
    expect(namespaceHeaders('/v1/app-2/floware/v1/secrets')).toEqual({});
  });

  it('starts with what the address asks for, which another tab may not have picked', () => {
    const now = list('enforce', 'acme', 'beta');
    savePickedNamespace('app-1', 'beta');
    useNamespaceStore.getState().settle('app-1', now, 'acme');
    expect(namespaceHeaders(URL)).toEqual({ 'X-Flo-Namespace': 'acme' });
    // Only at the start.
    useNamespaceStore.getState().settle('app-1', now, 'beta');
    expect(namespaceHeaders(URL)).toEqual({ 'X-Flo-Namespace': 'acme' });
    expect(readPickedNamespace('app-1')).toBe('beta');
  });

  it('is none when the address asks for all of them', () => {
    savePickedNamespace('app-1', 'beta');
    useNamespaceStore.getState().settle('app-1', list('enforce', 'beta'), '*');
    expect(namespaceHeaders(URL)).toEqual({});
    expect(readPickedNamespace('app-1')).toBe('beta');
  });

  it('is not changed by what another tab picks', () => {
    settle(list('enforce', 'acme', 'beta'));
    useNamespaceStore.getState().pick('app-1', 'acme');
    savePickedNamespace('app-1', 'beta');
    settle(list('enforce', 'acme', 'beta'));
    expect(namespaceHeaders(URL)).toEqual({ 'X-Flo-Namespace': 'acme' });
    expect(readPickedNamespace('app-1')).toBe('beta');
  });

  it('follows a rename, in this tab and in the next', () => {
    settle(list('enforce', 'acme'));
    useNamespaceStore.getState().pick('app-1', 'acme');
    const renamed: NamespaceList = {
      enforcement: 'enforce',
      namespaces: [{ name: 'acme-prod', old_names: ['acme'], created_at: '', updated_at: '' }],
    };
    settle(renamed);
    expect(namespaceHeaders(URL)).toEqual({ 'X-Flo-Namespace': 'acme-prod' });

    useNamespaceStore.setState({ apps: {} });
    settle(renamed);
    expect(namespaceHeaders(URL)).toEqual({ 'X-Flo-Namespace': 'acme-prod' });
  });

  it.each([list('off', 'acme'), list(undefined, 'acme'), list('enforce', 'beta')])(
    'is forgotten once it cannot be used (%o)',
    (now) => {
      savePickedNamespace('app-1', 'acme');
      settle(now);
      expect(namespaceHeaders(URL)).toEqual({});
      expect(readPickedNamespace('app-1')).toBeNull();
    }
  );

  it('is not sent, but kept for later, when the list did not load', () => {
    savePickedNamespace('app-1', 'acme');
    settle(undefined);
    expect(namespaceHeaders(URL)).toEqual({});
    expect(readPickedNamespace('app-1')).toBe('acme');
  });

  it('survives storage that holds something else', () => {
    localStorage.setItem('wavefront-namespaces', 'not json');
    expect(readPickedNamespace('app-1')).toBeNull();
    savePickedNamespace('app-1', 'acme');
    expect(readPickedNamespace('app-1')).toBe('acme');
  });
});

describe('requests', () => {
  const send = async (url: string, headers = {}) => {
    let sent: InternalAxiosRequestConfig | undefined;
    await http.get(url, {
      headers,
      adapter: async (config) => {
        sent = config;
        return { data: {}, status: 200, statusText: 'OK', headers: new AxiosHeaders(), config };
      },
    });
    return sent?.headers.get('X-Flo-Namespace');
  };

  beforeEach(() => {
    window.history.pushState({}, '', '/apps/app-1/secrets');
    settle(list('enforce', 'acme'));
  });

  it('name the picked namespace, also where the app is filled in from the address', async () => {
    expect(await send('/v1/:appId/floware/v1/secrets')).toBeUndefined();
    useNamespaceStore.getState().pick('app-1', 'acme');
    expect(await send('/v1/:appId/floware/v1/secrets')).toBe('acme');
    expect(await send('/v1/:appId/floware/v1/users')).toBe('*');
    expect(await send('/v1/apps')).toBeUndefined();
  });

  it('keep a namespace that the call names itself', async () => {
    useNamespaceStore.getState().pick('app-1', 'acme');
    expect(await send(URL, { 'x-flo-namespace': '*' })).toBe('*');
  });
});
