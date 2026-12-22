// @vitest-environment jsdom
import { renderWithClient } from '@app/test/render';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import DatasourcesManagement from './index';

const { datasourcesService } = vi.hoisted(() => ({
  datasourcesService: {
    getAllDatasources: vi.fn(),
    deleteDatasource: vi.fn(),
  },
}));

vi.mock('@app/api', () => ({ default: { datasourcesService } }));

const makeDatasource = (index: number) => ({
  id: `ds-${index}`,
  name: `datasource-${String(index).padStart(2, '0')}`,
  type: 'postgres',
  config: {},
  description: `Description ${index}`,
  created_at: '2026-01-01T00:00:00Z',
});

const allItems = Array.from({ length: 15 }, (_, index) => makeDatasource(index + 1));

const mockPagedEndpoint = (itemsSource = () => allItems) => {
  datasourcesService.getAllDatasources.mockImplementation(async (params?: Record<string, unknown>) => {
    const query = params ?? {};
    const search = typeof query.search === 'string' ? query.search.trim().toLowerCase() : '';
    const offset = typeof query.offset === 'number' ? query.offset : 0;
    const limit = typeof query.limit === 'number' ? query.limit : undefined;

    let filtered = itemsSource();
    if (search) {
      filtered = filtered.filter(
        (item) =>
          item.name.toLowerCase().includes(search) ||
          item.id.toLowerCase().includes(search) ||
          item.type.toLowerCase().includes(search)
      );
    }

    const pageItems = limit !== undefined ? filtered.slice(offset, offset + limit) : filtered;
    return {
      data: {
        meta: { status: 'success' },
        data: {
          datasources: pageItems,
          count: pageItems.length,
          total: filtered.length,
          offset,
          ...(limit !== undefined ? { limit } : {}),
        },
      },
    };
  });
};

const renderPage = () =>
  renderWithClient(
    <MemoryRouter initialEntries={['/apps/app-1/datasources']}>
      <Routes>
        <Route path="/apps/:app/datasources" element={<DatasourcesManagement />} />
      </Routes>
    </MemoryRouter>
  );

describe('DatasourcesManagement paging', () => {
  beforeEach(() => {
    Object.values(datasourcesService).forEach((fn) => fn.mockReset());
    mockPagedEndpoint();
  });

  it('loads the first page and navigates between pages', async () => {
    renderPage();

    expect(await screen.findByText('datasource-01')).toBeInTheDocument();
    expect(screen.queryByText('datasource-13')).not.toBeInTheDocument();
    expect(screen.getByText('1–12 of 15 · Page 1 of 2')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Previous' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Next' })).toBeEnabled();
    expect(datasourcesService.getAllDatasources).toHaveBeenCalledWith({
      search: undefined,
      limit: 12,
      offset: 0,
    });

    await userEvent.click(screen.getByRole('button', { name: 'Next' }));

    expect(await screen.findByText('datasource-13')).toBeInTheDocument();
    expect(screen.queryByText('datasource-01')).not.toBeInTheDocument();
    expect(screen.getByText('13–15 of 15 · Page 2 of 2')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Previous' })).toBeEnabled();
    expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled();
  });

  it('resets to the first page when page size or search changes', async () => {
    renderPage();
    await screen.findByText('datasource-01');

    await userEvent.click(screen.getByRole('button', { name: 'Next' }));
    await screen.findByText('datasource-13');

    await userEvent.click(screen.getByRole('combobox', { name: 'Datasources per page' }));
    await userEvent.click(await screen.findByRole('option', { name: '24 per page' }));

    await waitFor(() =>
      expect(datasourcesService.getAllDatasources).toHaveBeenLastCalledWith({
        search: undefined,
        limit: 24,
        offset: 0,
      })
    );
    expect(await screen.findByText('1–15 of 15')).toBeInTheDocument();

    await userEvent.type(screen.getByPlaceholderText('Search datasources'), 'datasource-02');
    await waitFor(() =>
      expect(datasourcesService.getAllDatasources).toHaveBeenLastCalledWith({
        search: 'datasource-02',
        limit: 24,
        offset: 0,
      })
    );
    expect(await screen.findByText('1–1 of 1')).toBeInTheDocument();
  });

  it('steps back to the previous page when deleting the last item on the final page', async () => {
    let items = Array.from({ length: 13 }, (_, index) => makeDatasource(index + 1));
    mockPagedEndpoint(() => items);
    datasourcesService.deleteDatasource.mockImplementation(async (id: string) => {
      items = items.filter((item) => item.id !== id);
      return { data: { meta: { status: 'success' }, data: { datasource_id: id } } };
    });

    renderPage();
    await screen.findByText('datasource-01');

    await userEvent.click(screen.getByRole('button', { name: 'Next' }));
    expect(await screen.findByText('datasource-13')).toBeInTheDocument();

    const card = screen.getByRole('heading', { name: 'datasource-13' }).closest('.frost-card') as HTMLElement;
    await userEvent.click(within(card).getByRole('button', { name: 'More actions' }));
    await userEvent.click(await screen.findByRole('menuitem', { name: 'Delete datasource' }));
    const dialog = await screen.findByRole('alertdialog');
    await userEvent.click(within(dialog).getByRole('button', { name: 'Delete' }));

    await waitFor(() => expect(datasourcesService.deleteDatasource).toHaveBeenCalledWith('ds-13'));
    expect(await screen.findByText('datasource-01')).toBeInTheDocument();
    expect(screen.getByText('1–12 of 12')).toBeInTheDocument();
  });
});
