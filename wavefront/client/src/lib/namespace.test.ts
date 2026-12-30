import { describe, expect, it } from 'vitest';
import {
  itemHeaders,
  itemPath,
  namespaceForUrl,
  onePerId,
  rowKey,
  sectionListPath,
  usableNamespace,
} from './namespace';

const item = (name: string, ...old_names: string[]) => ({ name, old_names, created_at: '', updated_at: '' });
const inAcme = (appId: string) => (appId === 'app-1' ? 'acme' : null);

describe('namespaceForUrl', () => {
  it.each([
    '/v1/app-1/floware/v1/secrets',
    '/v1/app-1/floware/v1/secrets?limit=10',
    'https://console.test/api/v1/app-1/floware/v2/agents/a1/inference',
    '/v1/app-1/floware/v1/email-connections/c1',
    // Only the whole word is the deployment's.
    '/v1/app-1/floware/v1/namespaces-report',
  ])('names the picked one for %s', (url) => {
    expect(namespaceForUrl(url, inAcme)).toBe('acme');
  });

  it.each([
    '/v1/app-1/floware/v1/namespaces',
    '/v1/app-1/floware/v1/namespaces?limit=10',
    '/v1/app-1/floware/v1/namespaces/acme/resources',
    '/v1/app-1/floware/v1/namespaces/acme/resources',
    '/v1/app-1/floware/v1/users',
    '/v1/app-1/floware/v1/users/u1',
    '/v1/app-1/floware/v1/groups',
    '/v1/app-1/floware/v1/developer/secrets',
    '/v1/app-1/floware/v1/developer/payload-encryption',
    '/v1/app-1/floware/v1/authenticators/x',
    '/v1/app-1/floware/v1/email-connections/c1/set-primary',
  ])('works on the whole deployment for %s', (url) => {
    expect(namespaceForUrl(url, inAcme)).toBe('*');
  });

  it.each([
    // Another app, where nothing was picked: not even `*`, which an older floware would not know.
    '/v1/app-2/floware/v1/secrets',
    '/v1/app-2/floware/v1/namespaces',
    // The console's own.
    '/v1/apps',
    '/v1/users/u1/apps',
  ])('names none for %s', (url) => {
    expect(namespaceForUrl(url, inAcme)).toBeUndefined();
  });
});

describe('usableNamespace', () => {
  const namespaces = [item('acme', 'acme-pilot'), item('default')];

  it('is the wanted one where namespaces are enforced and it exists', () => {
    expect(usableNamespace('acme', { namespaces, enforcement: 'enforce' })).toBe('acme');
  });

  it('is the new name of one that was renamed', () => {
    expect(usableNamespace('acme-pilot', { namespaces, enforcement: 'enforce' })).toBe('acme');
    expect(usableNamespace('acme-pilot', { namespaces, enforcement: 'off' })).toBeNull();
  });

  it('is none otherwise', () => {
    expect(usableNamespace('gone', { namespaces, enforcement: 'enforce' })).toBeNull();
    expect(usableNamespace('acme', { namespaces, enforcement: 'report' })).toBeNull();
    expect(usableNamespace('acme', { namespaces, enforcement: 'off' })).toBeNull();
    expect(usableNamespace('acme', { namespaces })).toBeNull();
    expect(usableNamespace('acme', undefined)).toBeNull();
    expect(usableNamespace(null, { namespaces, enforcement: 'enforce' })).toBeNull();
  });
});

describe('sectionListPath', () => {
  it.each([
    ['/apps/a/agents/agent-1', '/apps/a/agents'],
    ['/apps/a/agents', '/apps/a/agents'],
    ['/apps/a/configurations/acme/limits', '/apps/a/configurations'],
    ['/apps/a/voice-agents', '/apps/a/voice-agents'],
    ['/apps/a/voice-agents/tools', '/apps/a/voice-agents/tools'],
  ])('%s -> %s', (page, list) => {
    expect(sectionListPath(page)).toBe(list);
  });
});

describe('itemPath', () => {
  it('names the namespace of the item', () => {
    expect(itemPath('/apps/a/agents/1', 'acme')).toBe('/apps/a/agents/1?in=acme');
    const editor = '/apps/a/workflows/1/editor?version=2';
    expect(itemPath(editor, 'a b')).toBe(`${editor}&in=a%20b`);
  });

  it('is the path as it is for a row without one', () => {
    expect(itemPath('/apps/a/agents/1', undefined)).toBe('/apps/a/agents/1');
    expect(itemPath('/apps/a/agents/1', null)).toBe('/apps/a/agents/1');
  });
});

describe('itemHeaders', () => {
  it('names the namespace of the item', () => {
    expect(itemHeaders('acme')).toEqual({ 'X-Flo-Namespace': 'acme' });
  });

  it.each([undefined, null, ''])('names nothing for %s', (namespace) => {
    expect(itemHeaders(namespace)).toEqual({});
  });
});

describe('a list with copies', () => {
  const rows = [
    { id: '1', namespace: 'default' },
    { id: '2', namespace: 'default' },
    { id: '1', namespace: 'acme' },
  ];

  it('tells them apart', () => {
    expect(new Set(rows.map(rowKey)).size).toBe(3);
  });

  it('offers one per id: the copy in the namespace, or else the first', () => {
    expect(onePerId(rows, 'acme')).toEqual([rows[2], rows[1]]);
    expect(onePerId(rows, 'beta')).toEqual([rows[0], rows[1]]);
    expect(onePerId(rows, undefined)).toEqual([rows[0], rows[1]]);
  });

  it('offers the original over another copy where rows say which it is', () => {
    const copies = [
      { id: '1', namespace: 'beta', is_original: false },
      { id: '1', namespace: 'acme', is_original: true },
    ];
    expect(onePerId(copies, 'gamma')).toEqual([copies[1]]);
    expect(onePerId(copies, 'beta')).toEqual([copies[0]]);
  });

  it('can be picked by something else than the id', () => {
    const secrets = [
      { name: 'KEY', namespace: 'default' },
      { name: 'KEY', namespace: 'acme' },
    ];
    expect(onePerId(secrets, 'acme', (secret) => secret.name)).toEqual([secrets[1]]);
  });
});
