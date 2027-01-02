// @vitest-environment jsdom
import { renderWithClient } from '@app/test/render';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import FunctionsManagement from './index';

const { messageProcessorService } = vi.hoisted(() => ({
  messageProcessorService: {
    listMessageProcessors: vi.fn(),
    deleteMessageProcessor: vi.fn(),
    getMessageProcessor: vi.fn(),
  },
}));

vi.mock('@app/api', () => ({ default: { messageProcessorService } }));

const makeProcessor = (index: number) => ({
  id: `fn-${index}`,
  name: `function-${String(index).padStart(2, '0')}`,
  description: `Function description ${index}`,
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
});

const allItems = Array.from({ length: 15 }, (_, index) => makeProcessor(index + 1));

const mockPagedEndpoint = (itemsSource = () => allItems) => {
  messageProcessorService.listMessageProcessors.mockImplementation(async (params?: Record<string, unknown>) => {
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
          (item.description ?? '').toLowerCase().includes(search)
      );
    }

    const pageItems = limit !== undefined ? filtered.slice(offset, offset + limit) : filtered;
    return {
      data: {
        meta: { status: 'success' },
        data: {
          processors: pageItems,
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
    <MemoryRouter initialEntries={['/apps/app-1/functions']}>
      <Routes>
        <Route path="/apps/:app/functions" element={<FunctionsManagement />} />
      </Routes>
    </MemoryRouter>
  );

describe('FunctionsManagement paging', () => {
  beforeEach(() => {
    Object.values(messageProcessorService).forEach((fn) => fn.mockReset());
    mockPagedEndpoint();
  });

  it('loads the first page and navigates between pages', async () => {
    renderPage();

    expect(await screen.findByText('function-01')).toBeInTheDocument();
    expect(screen.queryByText('function-13')).not.toBeInTheDocument();
    expect(screen.getByText('1–12 of 15 · Page 1 of 2')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Previous' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Next' })).toBeEnabled();
    expect(messageProcessorService.listMessageProcessors).toHaveBeenCalledWith({
      search: undefined,
      limit: 12,
      offset: 0,
    });

    await userEvent.click(screen.getByRole('button', { name: 'Next' }));

    expect(await screen.findByText('function-13')).toBeInTheDocument();
    expect(screen.queryByText('function-01')).not.toBeInTheDocument();
    expect(screen.getByText('13–15 of 15 · Page 2 of 2')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Previous' })).toBeEnabled();
    expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled();
  });

  it('resets to the first page when page size or search changes', async () => {
    renderPage();
    await screen.findByText('function-01');

    await userEvent.click(screen.getByRole('button', { name: 'Next' }));
    await screen.findByText('function-13');

    await userEvent.click(screen.getByRole('combobox', { name: 'Functions per page' }));
    await userEvent.click(await screen.findByRole('option', { name: '24 per page' }));

    await waitFor(() =>
      expect(messageProcessorService.listMessageProcessors).toHaveBeenLastCalledWith({
        search: undefined,
        limit: 24,
        offset: 0,
      })
    );
    expect(await screen.findByText('1–15 of 15')).toBeInTheDocument();

    await userEvent.type(screen.getByPlaceholderText('Search functions'), 'function-02');
    await waitFor(() =>
      expect(messageProcessorService.listMessageProcessors).toHaveBeenLastCalledWith({
        search: 'function-02',
        limit: 24,
        offset: 0,
      })
    );
    expect(await screen.findByText('1–1 of 1')).toBeInTheDocument();
  });

  it('steps back to the previous page when deleting the last item on the final page', async () => {
    let items = Array.from({ length: 13 }, (_, index) => makeProcessor(index + 1));
    mockPagedEndpoint(() => items);
    messageProcessorService.deleteMessageProcessor.mockImplementation(async (id: string) => {
      items = items.filter((item) => item.id !== id);
      return { data: { meta: { status: 'success' }, data: { processor_id: id } } };
    });

    renderPage();
    await screen.findByText('function-01');

    await userEvent.click(screen.getByRole('button', { name: 'Next' }));
    expect(await screen.findByText('function-13')).toBeInTheDocument();

    const card = screen.getByRole('heading', { name: 'function-13' }).closest('.frost-card') as HTMLElement;
    await userEvent.click(within(card).getByRole('button', { name: 'More actions' }));
    await userEvent.click(await screen.findByRole('menuitem', { name: 'Delete function' }));
    const dialog = await screen.findByRole('alertdialog');
    await userEvent.click(within(dialog).getByRole('button', { name: 'Delete' }));

    await waitFor(() => expect(messageProcessorService.deleteMessageProcessor).toHaveBeenCalledWith('fn-13'));
    expect(await screen.findByText('function-01')).toBeInTheDocument();
    expect(screen.getByText('1–12 of 12')).toBeInTheDocument();
  });
});
