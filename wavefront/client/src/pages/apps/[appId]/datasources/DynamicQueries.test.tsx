// @vitest-environment jsdom
import { renderWithClient } from '@app/test/render';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import DynamicQueries from './DynamicQueries';

const { datasourcesService } = vi.hoisted(() => ({
  datasourcesService: {
    getAllDynamicQueries: vi.fn(),
  },
}));

vi.mock('@app/api', () => ({ default: { datasourcesService } }));

const makeQuery = (index: number) => {
  const file = `query-${String(index).padStart(2, '0')}.yaml`;
  return {
    version: 'v1',
    file,
    full_path: `dynamic_query/v1/${file}`,
  };
};

const allItems = Array.from({ length: 15 }, (_, index) => makeQuery(index + 1));

const mockPagedEndpoint = (itemsSource = () => allItems) => {
  datasourcesService.getAllDynamicQueries.mockImplementation(
    async (_dsId: string, params?: Record<string, unknown>) => {
      const query = params ?? {};
      const search = typeof query.search === 'string' ? query.search.trim().toLowerCase() : '';
      const offset = typeof query.offset === 'number' ? query.offset : 0;
      const limit = typeof query.limit === 'number' ? query.limit : undefined;

      let filtered = itemsSource();
      if (search) {
        filtered = filtered.filter(
          (item) => item.file.toLowerCase().includes(search) || item.version.toLowerCase().includes(search)
        );
      }

      const pageItems = limit !== undefined ? filtered.slice(offset, offset + limit) : filtered;
      return {
        data: {
          meta: { status: 'success' },
          data: {
            yamls: pageItems,
            count: pageItems.length,
            total: filtered.length,
            total_count: filtered.length,
            offset,
            has_more: offset + pageItems.length < filtered.length,
            ...(limit !== undefined ? { limit } : {}),
          },
        },
      };
    }
  );
};

const renderPanel = () =>
  renderWithClient(
    <DynamicQueries
      appId="app-1"
      datasourceId="ds-1"
      onCreate={vi.fn()}
      onDownload={vi.fn()}
      onDownloadMany={vi.fn(async () => '')}
      onUploadMany={vi.fn(async () => '')}
      setQueryCrud={vi.fn()}
      setSelectedQuery={vi.fn()}
    />
  );

describe('DynamicQueries paging', () => {
  beforeEach(() => {
    datasourcesService.getAllDynamicQueries.mockReset();
    mockPagedEndpoint();
  });

  it('loads the first page and navigates between pages', async () => {
    renderPanel();

    expect(await screen.findByText('query-01.yaml')).toBeInTheDocument();
    expect(screen.queryByText('query-13.yaml')).not.toBeInTheDocument();
    expect(screen.getByText('1–12 of 15 · Page 1 of 2')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Previous' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Next' })).toBeEnabled();
    expect(datasourcesService.getAllDynamicQueries).toHaveBeenCalledWith('ds-1', {
      search: undefined,
      limit: 12,
      offset: 0,
    });

    await userEvent.click(screen.getByRole('button', { name: 'Next' }));

    expect(await screen.findByText('query-13.yaml')).toBeInTheDocument();
    expect(screen.queryByText('query-01.yaml')).not.toBeInTheDocument();
    expect(screen.getByText('13–15 of 15 · Page 2 of 2')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Previous' })).toBeEnabled();
    expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled();
  });

  it('resets to the first page when page size or search changes', async () => {
    renderPanel();
    await screen.findByText('query-01.yaml');

    await userEvent.click(screen.getByRole('button', { name: 'Next' }));
    await screen.findByText('query-13.yaml');

    await userEvent.click(screen.getByRole('combobox', { name: 'Dynamic queries per page' }));
    await userEvent.click(await screen.findByRole('option', { name: '24 per page' }));

    await waitFor(() =>
      expect(datasourcesService.getAllDynamicQueries).toHaveBeenLastCalledWith('ds-1', {
        search: undefined,
        limit: 24,
        offset: 0,
      })
    );
    expect(await screen.findByText('1–15 of 15')).toBeInTheDocument();

    await userEvent.type(screen.getByPlaceholderText('Search queries'), 'query-02');
    await waitFor(() =>
      expect(datasourcesService.getAllDynamicQueries).toHaveBeenLastCalledWith('ds-1', {
        search: 'query-02',
        limit: 24,
        offset: 0,
      })
    );
    expect(await screen.findByText('1–1 of 1')).toBeInTheDocument();
  });

  it('clamps back to the previous page when the last page becomes empty after a deletion', async () => {
    let items = Array.from({ length: 13 }, (_, index) => makeQuery(index + 1));
    mockPagedEndpoint(() => items);

    const { client } = renderPanel();
    await screen.findByText('query-01.yaml');

    await userEvent.click(screen.getByRole('button', { name: 'Next' }));
    expect(await screen.findByText('query-13.yaml')).toBeInTheDocument();

    items = items.slice(0, 12);
    await client.invalidateQueries({ queryKey: ['dynamic-queries', 'app-1', 'ds-1'] });

    expect(await screen.findByText('query-01.yaml')).toBeInTheDocument();
    expect(screen.getByText('1–12 of 12')).toBeInTheDocument();
  });

  it('rejects an uploaded id that exists on another page', async () => {
    renderPanel();
    await screen.findByText('query-01.yaml');

    await userEvent.click(screen.getByRole('button', { name: 'Upload' }));
    await screen.findByRole('dialog');
    const input = document.querySelector<HTMLInputElement>('input[type="file"]')!;
    const content = 'id: query-15\nname: Q\nqueries:\n  - id: q\n    description: d\n    query: SELECT 1\n';
    await userEvent.upload(input, new File([content], 'new.yaml', { type: 'text/yaml' }));

    expect(await screen.findByText('A dynamic query with id "query-15" already exists')).toBeInTheDocument();
  });
});
