// @vitest-environment jsdom
import { renderWithClient } from '@app/test/render';
import { useNotifyStore } from '@app/store';
import { NamespaceList } from '@app/types/namespace';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { AxiosError, AxiosResponse } from 'axios';
import { MemoryRouter, Route, Routes } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import NamespacesPage from './index';

const service = vi.hoisted(() => ({
  listNamespaces: vi.fn(),
  createNamespace: vi.fn(),
  updateNamespace: vi.fn(),
  deleteNamespace: vi.fn(),
}));
vi.mock('@app/api', () => ({ default: { namespaceService: service } }));

const open = (enforcement: NamespaceList['enforcement'] = 'enforce') => {
  service.listNamespaces.mockResolvedValue({
    data: {
      meta: { status: 'success' },
      data: {
        data: {
          enforcement,
          namespaces: [
            { name: 'acme', created_at: '2026-12-01T10:00:00' },
            { name: 'default', created_at: '2026-12-01T10:00:00' },
          ],
        },
      },
    },
  });
  renderWithClient(
    <MemoryRouter initialEntries={['/apps/app-1/namespaces']}>
      <Routes>
        <Route path="/apps/:app/namespaces" element={<NamespacesPage />} />
      </Routes>
    </MemoryRouter>
  );
};

describe('NamespacesPage', () => {
  beforeEach(() => Object.values(service).forEach((mock) => mock.mockReset()));

  it('says so when namespaces are not enforced', async () => {
    open('report');
    expect(await screen.findByText(/does not enforce namespaces/)).toBeInTheDocument();
  });

  it('does not say so where namespaces are enforced', async () => {
    open('enforce');
    expect(await screen.findByText('acme')).toBeInTheDocument();
    expect(screen.queryByText(/does not enforce namespaces/)).not.toBeInTheDocument();
  });

  it('creates one, but not with a name that cannot be used', async () => {
    service.createNamespace.mockResolvedValue({ data: {} });
    open();
    await screen.findByText('acme');
    await userEvent.click(screen.getAllByRole('button', { name: 'Create namespace' })[0]);
    const dialog = await screen.findByRole('dialog');
    const name = within(dialog).getByLabelText(/^Name/);
    await userEvent.type(name, 'no spaces');
    expect(within(dialog).getByRole('button', { name: 'Create Namespace' })).toBeDisabled();
    await userEvent.clear(name);
    await userEvent.type(name, 'beta{Enter}');
    await waitFor(() => expect(service.createNamespace).toHaveBeenCalledWith({ name: 'beta', description: null }));
  });

  const edit = async (card: number) => {
    await screen.findByText('acme');
    await userEvent.click(screen.getAllByRole('button', { name: /actions|more/i })[card]);
    await userEvent.click(await screen.findByRole('menuitem', { name: /edit/i }));
    return screen.findByRole('dialog');
  };

  it('renames one, and sends no name when only something else changed', async () => {
    service.updateNamespace.mockResolvedValue({ data: {} });
    open();
    let dialog = await edit(0);
    await userEvent.type(within(dialog).getByLabelText('Description'), 'Pilot{Enter}');
    await waitFor(() => expect(service.updateNamespace).toHaveBeenLastCalledWith('acme', { description: 'Pilot' }));
    await waitFor(() => expect(dialog).not.toBeInTheDocument());

    dialog = await edit(0);
    const name = within(dialog).getByLabelText(/^Name/);
    await userEvent.clear(name);
    await userEvent.type(name, 'acme prod');
    expect(within(dialog).getByRole('button', { name: 'Save Changes' })).toBeDisabled();
    await userEvent.clear(name);
    await userEvent.type(name, 'acme-prod{Enter}');
    await waitFor(() =>
      expect(service.updateNamespace).toHaveBeenLastCalledWith('acme', {
        name: 'acme-prod',
        description: null,
      })
    );
  });

  it('describes the default one, but does not rename it', async () => {
    service.updateNamespace.mockResolvedValue({ data: {} });
    open();
    const dialog = await edit(1);
    expect(within(dialog).getByLabelText(/^Name/)).toBeDisabled();
    await userEvent.type(within(dialog).getByLabelText('Description'), 'The rest{Enter}');
    await waitFor(() => expect(service.updateNamespace).toHaveBeenCalledWith('default', { description: 'The rest' }));
  });

  it('offers to delete any but the default one', async () => {
    open();
    await screen.findByText('acme');
    const menus = screen.getAllByRole('button', { name: /actions|more/i });
    await userEvent.click(menus[1]);
    expect(await screen.findByRole('menuitem', { name: /edit/i })).toBeInTheDocument();
    expect(screen.queryByRole('menuitem', { name: /delete/i })).not.toBeInTheDocument();
  });

  it('says what a namespace still holds when it cannot be deleted', async () => {
    service.deleteNamespace.mockImplementation(async () => {
      // As the axios instance does for every failed request.
      useNotifyStore.getState().notifyError('Not empty');
      throw new AxiosError('Conflict', 'ERR_BAD_REQUEST', undefined, undefined, {
        status: 409,
        data: { meta: { status: 'failure' }, data: { contents: { llm_configs: 2, deleted_agents: 1 } } },
      } as AxiosResponse);
    });
    open();
    await screen.findByText('acme');
    const menus = screen.getAllByRole('button', { name: /actions|more/i });
    await userEvent.click(menus[0]);
    await userEvent.click(await screen.findByRole('menuitem', { name: /delete/i }));
    await userEvent.click(await screen.findByRole('button', { name: 'Delete' }));
    expect(await screen.findByText('Namespace not empty')).toBeInTheDocument();
    expect(screen.getByText('LLM configs: 2')).toBeInTheDocument();
    expect(screen.getByText('Deleted agents: 1')).toBeInTheDocument();
    expect(useNotifyStore.getState().visible).toBe(false);
  });
});
