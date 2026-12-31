// @vitest-environment jsdom
import { useNamespaceStore } from '@app/store';
import { renderWithClient } from '@app/test/render';
import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router';
import { describe, expect, it, vi } from 'vitest';
import FunctionsPage from './index';

const remove = vi.fn().mockResolvedValue({});
vi.mock('@app/hooks', async (original) => ({
  ...(await original<typeof import('@app/hooks')>()),
  useGetMessageProcessors: () => ({
    data: [
      { id: 'f-1', name: 'clean-up', namespace: 'default' },
      { id: 'f-1', name: 'clean-up', namespace: 'acme' },
    ],
    isLoading: false,
  }),
  useDeleteMessageProcessor: () => ({ mutateAsync: remove }),
}));

const Address = () => <p>{useLocation().search}</p>;

const open = async () => {
  useNamespaceStore.setState({ apps: { 'app-1': { enforced: true, picked: null } }, asking: false });
  renderWithClient(
    <MemoryRouter initialEntries={['/apps/app-1/functions']}>
      <Routes>
        <Route path="/apps/:app/functions" element={<FunctionsPage />} />
        <Route path="/apps/:app/functions/:functionId" element={<Address />} />
      </Routes>
    </MemoryRouter>
  );
  await userEvent.click(screen.getByRole('radio', { name: /table/i }));
  return screen.getByRole('row', { name: /acme/ });
};

describe('a function that was copied', () => {
  it('is opened in the namespace of the row', async () => {
    await userEvent.click(await open());
    expect(screen.getByText('?in=acme')).toBeInTheDocument();
  });

  it('is deleted in the namespace of the row', async () => {
    const row = await open();
    await userEvent.click(within(row).getByRole('button', { name: 'Delete' }));
    const dialog = await screen.findByRole('alertdialog');
    await userEvent.click(within(dialog).getByRole('button', { name: 'Delete' }));
    expect(remove).toHaveBeenCalledWith({ processorId: 'f-1', namespace: 'acme' });
  });
});
