// @vitest-environment jsdom
import { useNamespaceStore } from '@app/store';
import { NamespaceList } from '@app/types/namespace';
import { render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { beforeEach, describe, expect, it } from 'vitest';
import ResourceCard from './ResourceCard';

const settle = (enforcement: NamespaceList['enforcement'], picked?: string) =>
  useNamespaceStore
    .getState()
    .settle('app-1', { enforcement, namespaces: [{ name: 'acme', created_at: '', updated_at: '' }] }, picked);

const open = (namespace?: string) =>
  render(
    <MemoryRouter initialEntries={['/apps/app-1/secrets']}>
      <Routes>
        <Route
          path="/apps/:app/secrets"
          element={<ResourceCard title="API_KEY" metadata={[{ label: 'Type', value: 'text' }]} namespace={namespace} />}
        />
      </Routes>
    </MemoryRouter>
  );

describe('the namespace on a card', () => {
  beforeEach(() => {
    localStorage.clear();
    useNamespaceStore.setState({ apps: {}, asking: false });
  });

  it('comes first while the list holds every namespace', () => {
    settle('enforce');
    open('acme');
    expect(screen.getByText('acme · text')).toBeInTheDocument();
  });

  it('is left out with one picked', () => {
    settle('enforce', 'acme');
    open('acme');
    expect(screen.getByText('text')).toBeInTheDocument();
  });

  it.each(['off', 'report'] as const)('is left out where namespaces are not enforced (%s)', (enforcement) => {
    settle(enforcement);
    open('acme');
    expect(screen.getByText('text')).toBeInTheDocument();
  });

  it('is left out when the server did not say', () => {
    settle('enforce');
    open();
    expect(screen.getByText('text')).toBeInTheDocument();
  });
});
