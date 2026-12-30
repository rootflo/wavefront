// @vitest-environment jsdom
import { useNamespaceStore } from '@app/store';
import { renderWithClient } from '@app/test/render';
import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import FunctionsPage from './index';

vi.mock('@app/hooks', async (original) => ({
  ...(await original<typeof import('@app/hooks')>()),
  useGetMessageProcessors: () => ({ data: [{ id: 'f-1', name: 'clean-up', namespace: 'acme' }], isLoading: false }),
}));

const open = async (picked?: string) => {
  useNamespaceStore
    .getState()
    .settle(
      'app-1',
      { enforcement: 'enforce', namespaces: [{ name: 'acme', created_at: '', updated_at: '' }] },
      picked
    );
  renderWithClient(
    <MemoryRouter initialEntries={['/apps/app-1/functions']}>
      <Routes>
        <Route path="/apps/:app/functions" element={<FunctionsPage />} />
      </Routes>
    </MemoryRouter>
  );
  await userEvent.click(screen.getByRole('radio', { name: /table/i }));
};

describe('the table of functions', () => {
  beforeEach(() => {
    localStorage.clear();
    useNamespaceStore.setState({ apps: {}, asking: false });
  });

  it('has a column for the namespace while it holds every one', async () => {
    await open();
    expect(screen.getByRole('columnheader', { name: 'Namespace' })).toBeInTheDocument();
    expect(screen.getByRole('cell', { name: 'acme' })).toBeInTheDocument();
  });

  it('has none with one picked', async () => {
    await open('acme');
    expect(screen.getByRole('cell', { name: 'clean-up' })).toBeInTheDocument();
    expect(screen.queryByRole('columnheader', { name: 'Namespace' })).not.toBeInTheDocument();
  });
});
