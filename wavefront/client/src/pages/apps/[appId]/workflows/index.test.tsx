// @vitest-environment jsdom
import { renderWithClient } from '@app/test/render';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import WorkflowManagement from './index';

const { workflowService } = vi.hoisted(() => ({
  workflowService: {
    listWorkflows: vi.fn(),
    deleteWorkflow: vi.fn(),
    getWorkflow: vi.fn(),
  },
}));

vi.mock('@app/api', () => ({ default: { workflowService } }));

vi.mock('@app/hooks', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@app/hooks')>()),
  useGetNamespaces: () => ({ data: [{ name: 'default' }, { name: 'support' }], isLoading: false }),
}));

const makeWorkflow = (index: number, namespace = 'default') => ({
  id: `wf-${index}`,
  name: `workflow-${String(index).padStart(2, '0')}`,
  namespace,
  current_version: 1,
  created_at: '2026-01-01T00:00:00Z',
  updated_at: '2026-01-01T00:00:00Z',
});

const allItems = Array.from({ length: 15 }, (_, index) =>
  makeWorkflow(index + 1, index % 2 === 0 ? 'default' : 'support')
);

const mockPagedEndpoint = (itemsSource = () => allItems) => {
  workflowService.listWorkflows.mockImplementation(async (params?: string | Record<string, unknown>) => {
    const query = typeof params === 'string' ? { namespace: params } : (params ?? {});
    const namespace = typeof query.namespace === 'string' ? query.namespace : undefined;
    const search = typeof query.search === 'string' ? query.search.trim().toLowerCase() : '';
    const offset = typeof query.offset === 'number' ? query.offset : 0;
    const limit = typeof query.limit === 'number' ? query.limit : undefined;

    let filtered = itemsSource();
    if (namespace) {
      filtered = filtered.filter((item) => item.namespace === namespace);
    }
    if (search) {
      filtered = filtered.filter(
        (item) =>
          item.name.toLowerCase().includes(search) ||
          item.id.toLowerCase().includes(search) ||
          item.namespace.toLowerCase().includes(search)
      );
    }

    const pageItems = limit !== undefined ? filtered.slice(offset, offset + limit) : filtered;
    return {
      data: {
        meta: { status: 'success' },
        data: {
          message: 'Workflows retrieved successfully',
          data: {
            workflows: pageItems,
            count: pageItems.length,
            total: filtered.length,
            offset,
            ...(limit !== undefined ? { limit } : {}),
          },
        },
      },
    };
  });
};

const renderPage = () =>
  renderWithClient(
    <MemoryRouter initialEntries={['/apps/app-1/workflows']}>
      <Routes>
        <Route path="/apps/:app/workflows" element={<WorkflowManagement />} />
      </Routes>
    </MemoryRouter>
  );

describe('WorkflowManagement paging', () => {
  beforeEach(() => {
    Object.values(workflowService).forEach((fn) => fn.mockReset());
    mockPagedEndpoint();
  });

  it('loads the first page and navigates between pages', async () => {
    renderPage();

    expect(await screen.findByText('workflow-01')).toBeInTheDocument();
    expect(screen.queryByText('workflow-13')).not.toBeInTheDocument();
    expect(screen.getByText('1–12 of 15 · Page 1 of 2')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Previous' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Next' })).toBeEnabled();
    expect(workflowService.listWorkflows).toHaveBeenCalledWith({
      namespace: undefined,
      search: undefined,
      limit: 12,
      offset: 0,
    });

    await userEvent.click(screen.getByRole('button', { name: 'Next' }));

    expect(await screen.findByText('workflow-13')).toBeInTheDocument();
    expect(screen.queryByText('workflow-01')).not.toBeInTheDocument();
    expect(screen.getByText('13–15 of 15 · Page 2 of 2')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Previous' })).toBeEnabled();
    expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled();
    expect(workflowService.listWorkflows).toHaveBeenLastCalledWith({
      namespace: undefined,
      search: undefined,
      limit: 12,
      offset: 12,
    });
  });

  it('resets to the first page when page size or filters change', async () => {
    renderPage();
    await screen.findByText('workflow-01');

    await userEvent.click(screen.getByRole('button', { name: 'Next' }));
    await screen.findByText('workflow-13');

    await userEvent.click(screen.getByRole('combobox', { name: 'Workflows per page' }));
    await userEvent.click(await screen.findByRole('option', { name: '24 per page' }));

    await waitFor(() =>
      expect(workflowService.listWorkflows).toHaveBeenLastCalledWith({
        namespace: undefined,
        search: undefined,
        limit: 24,
        offset: 0,
      })
    );
    expect(await screen.findByText('1–15 of 15')).toBeInTheDocument();
    expect(screen.getByText('workflow-15')).toBeInTheDocument();

    await userEvent.type(screen.getByPlaceholderText('Search workflows'), 'workflow-02');
    await waitFor(() =>
      expect(workflowService.listWorkflows).toHaveBeenLastCalledWith({
        namespace: undefined,
        search: 'workflow-02',
        limit: 24,
        offset: 0,
      })
    );
    expect(await screen.findByText('1–1 of 1')).toBeInTheDocument();
  });

  it('steps back to the previous page when deleting the last item on the final page', async () => {
    let items = Array.from({ length: 13 }, (_, index) => makeWorkflow(index + 1));
    mockPagedEndpoint(() => items);
    workflowService.deleteWorkflow.mockImplementation(async (id: string) => {
      items = items.filter((item) => item.id !== id);
      return { data: { meta: { status: 'success' }, data: { message: 'Deleted', data: { workflow_id: id } } } };
    });

    renderPage();
    await screen.findByText('workflow-01');

    await userEvent.click(screen.getByRole('button', { name: 'Next' }));
    expect(await screen.findByText('workflow-13')).toBeInTheDocument();
    expect(screen.getByText('13–13 of 13 · Page 2 of 2')).toBeInTheDocument();

    const card = screen.getByRole('heading', { name: 'workflow-13' }).closest('.frost-card') as HTMLElement;
    await userEvent.click(within(card).getByRole('button', { name: 'More actions' }));
    await userEvent.click(await screen.findByRole('menuitem', { name: 'Delete workflow' }));
    const dialog = await screen.findByRole('alertdialog');
    await userEvent.click(within(dialog).getByRole('button', { name: 'Delete' }));

    await waitFor(() => expect(workflowService.deleteWorkflow).toHaveBeenCalledWith('wf-13'));
    expect(await screen.findByText('workflow-01')).toBeInTheDocument();
    expect(screen.getByText('1–12 of 12')).toBeInTheDocument();
  });

  it('resets to the first page when namespace changes', async () => {
    renderPage();
    await screen.findByText('workflow-01');

    await userEvent.click(screen.getByRole('button', { name: 'Next' }));
    await screen.findByText('workflow-13');

    await userEvent.click(screen.getByRole('combobox', { name: 'Namespace' }));
    await userEvent.click(await screen.findByRole('option', { name: 'support' }));

    await waitFor(() =>
      expect(workflowService.listWorkflows).toHaveBeenLastCalledWith({
        namespace: 'support',
        search: undefined,
        limit: 12,
        offset: 0,
      })
    );
    expect(await screen.findByText('1–7 of 7')).toBeInTheDocument();
  });
});
