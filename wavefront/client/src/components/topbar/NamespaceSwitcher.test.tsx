// @vitest-environment jsdom
import NamespaceGate from '@app/components/NamespaceGate';
import { useNamespace } from '@app/hooks';
import { readPickedNamespace, savePickedNamespace } from '@app/lib/namespace';
import { namespaceHeaders, useNamespaceStore } from '@app/store';
import { renderWithClient } from '@app/test/render';
import { NamespaceList } from '@app/types/namespace';
import { useQuery } from '@tanstack/react-query';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes, useLocation, useParams } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import NamespaceSwitcher from './NamespaceSwitcher';

const listNamespaces = vi.fn();
vi.mock('@app/api', () => ({ default: { namespaceService: { listNamespaces: () => listNamespaces() } } }));

const answer = (enforcement: NamespaceList['enforcement']) => ({
  data: {
    meta: { status: 'success' },
    data: { data: { enforcement, namespaces: [{ name: 'acme' }, { name: 'beta' }] } },
  },
});

/** What each request of the page would have named, in order. */
const asked: string[] = [];
const created = vi.fn();

const Page = () => {
  const { id } = useParams();
  const { inNamespace } = useNamespace();
  useQuery({
    queryKey: ['things', 'app-1', id],
    queryFn: () => {
      const name = namespaceHeaders('/v1/app-1/floware/v1/things')['X-Flo-Namespace'] ?? 'none';
      asked.push(id ? `${id} in ${name}` : `list in ${name}`);
      return name;
    },
  });
  return (
    <>
      <p>path {useLocation().pathname}</p>
      <button onClick={inNamespace(created)}>Create</button>
    </>
  );
};

const open = (path = '/apps/app-1/things') =>
  renderWithClient(
    <MemoryRouter initialEntries={[path]}>
      <NamespaceSwitcher appId="app-1" />
      <Routes>
        {['things', 'things/:id'].map((page) => (
          <Route
            key={page}
            path={`/apps/:app/${page}`}
            element={
              <NamespaceGate>
                <Page />
              </NamespaceGate>
            }
          />
        ))}
      </Routes>
    </MemoryRouter>
  );

const switcher = () => screen.queryByRole('button', { name: 'Select namespace' });

beforeEach(() => {
  localStorage.clear();
  asked.length = 0;
  created.mockReset();
  listNamespaces.mockReset().mockResolvedValue(answer('enforce'));
  useNamespaceStore.setState({ apps: {}, asking: false });
});

describe('NamespaceSwitcher and NamespaceGate', () => {
  it.each(['off', 'report', undefined] as const)('is not there when the mode is %s', async (mode) => {
    savePickedNamespace('app-1', 'acme');
    listNamespaces.mockResolvedValue(answer(mode));
    open();
    await screen.findByText('path /apps/app-1/things');
    expect(switcher()).not.toBeInTheDocument();
    expect(asked).toEqual(['list in none']);
    await userEvent.click(screen.getByRole('button', { name: 'Create' }));
    expect(created).toHaveBeenCalledOnce();
  });

  it('is not there when the list fails, and the page loads without a namespace', async () => {
    savePickedNamespace('app-1', 'acme');
    listNamespaces.mockRejectedValue(new Error('no'));
    open();
    await screen.findByText('path /apps/app-1/things');
    expect(switcher()).not.toBeInTheDocument();
    expect(asked).toEqual(['list in none']);
  });

  it('holds the page back until the list is there, then uses what was picked before', async () => {
    savePickedNamespace('app-1', 'acme');
    let arrive: (value: unknown) => void = () => {};
    listNamespaces.mockReturnValue(new Promise((resolve) => (arrive = resolve)));
    open();
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(screen.queryByText(/^path/)).not.toBeInTheDocument();
    expect(asked).toEqual([]);
    arrive(answer('enforce'));
    await screen.findByText('path /apps/app-1/things');
    expect(switcher()).toHaveTextContent('acme');
    expect(asked).toEqual(['list in acme']);
  });

  it('starts with the namespace in the address', async () => {
    savePickedNamespace('app-1', 'acme');
    open('/apps/app-1/things?namespace=beta');
    await screen.findByText('path /apps/app-1/things');
    expect(switcher()).toHaveTextContent('beta');
    expect(asked).toEqual(['list in beta']);
  });

  it('goes to the section list and loads everything again on switching', async () => {
    savePickedNamespace('app-1', 'acme');
    const { client } = open('/apps/app-1/things/t1');
    client.setQueryData(['others', 'app-1'], 'of acme');
    client.setQueryData(['others', 'app-2'], 'of another app');
    await userEvent.click(await screen.findByRole('button', { name: 'Select namespace' }));
    await userEvent.click(await screen.findByRole('menuitemradio', { name: 'beta' }));

    await screen.findByText('path /apps/app-1/things');
    await waitFor(() => expect(asked).toContain('list in beta'));
    // The open item was never asked for in the new namespace.
    expect(asked).not.toContain('t1 in beta');
    expect(client.getQueryData(['others', 'app-1'])).toBeUndefined();
    expect(client.getQueryData(['others', 'app-2'])).toBe('of another app');
    expect(listNamespaces).toHaveBeenCalledOnce();
    expect(readPickedNamespace('app-1')).toBe('beta');
  });

  it('asks for a namespace before creating with all of them picked', async () => {
    open();
    await userEvent.click(await screen.findByRole('button', { name: 'Create' }));
    expect(created).not.toHaveBeenCalled();
    expect(await screen.findByText(/Pick the namespace to create this in/)).toBeInTheDocument();
    await userEvent.click(screen.getByRole('menuitemradio', { name: 'acme' }));
    await waitFor(() => expect(switcher()).toHaveTextContent('acme'));
    await userEvent.click(screen.getByRole('button', { name: 'Create' }));
    expect(created).toHaveBeenCalledOnce();
  });
});
