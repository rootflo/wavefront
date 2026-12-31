// @vitest-environment jsdom
import { useNamespaceStore } from '@app/store';
import { renderWithClient } from '@app/test/render';
import { screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import WorkflowManagement from './index';

const createWorkflow = vi.fn();
vi.mock('@app/api', () => ({
  default: {
    workflowService: {
      listWorkflows: async () => ({ data: { meta: { status: 'success' }, data: { data: { workflows: [] } } } }),
      createWorkflow: (...args: unknown[]) => createWorkflow(...args),
    },
    namespaceService: {
      listNamespaces: async () => ({
        data: { meta: { status: 'success' }, data: { data: { namespaces: [{ name: 'acme' }, { name: 'default' }] } } },
      }),
    },
  },
}));

const YAML = `apiVersion: flo/alpha-v1
metadata:
  name: flow
arium:
  agents: []
  workflow:
    start: a
    edges: []
    end: [a]
`;

const open = (enforced: boolean, picked: string | null) => {
  useNamespaceStore.setState({ apps: { 'app-1': { enforced, picked } }, asking: false });
  renderWithClient(
    <MemoryRouter initialEntries={['/apps/app-1/workflows']}>
      <Routes>
        <Route path="/apps/:app/workflows" element={<WorkflowManagement />} />
      </Routes>
    </MemoryRouter>
  );
};

const uploadOne = async () => {
  await userEvent.click(screen.getByRole('button', { name: 'Upload' }));
  const dialog = await screen.findByRole('dialog');
  const input = dialog.querySelector('input[type="file"]') as HTMLInputElement;
  await userEvent.upload(input, new File([YAML], 'flow.yaml', { type: 'application/yaml' }));
  const submit = await screen.findByRole('button', { name: /^Upload \(1\)$/ });
  await waitFor(() => expect(submit).toBeEnabled());
  await userEvent.click(submit);
};

describe('uploading workflows', () => {
  beforeEach(() => {
    createWorkflow.mockReset().mockResolvedValue({ data: { meta: { status: 'success' } } });
  });

  it('puts them in the picked namespace, with no filter to choose another', async () => {
    open(true, 'acme');
    expect(screen.queryByText('All namespaces')).not.toBeInTheDocument();
    await uploadOne();
    await waitFor(() => expect(createWorkflow).toHaveBeenCalledWith('flow', YAML, 'acme'));
  });

  it('asks for a namespace first with all of them picked', async () => {
    open(true, null);
    await userEvent.click(screen.getByRole('button', { name: 'Upload' }));
    expect(useNamespaceStore.getState().asking).toBe(true);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it.each([
    [true, 'acme', '?namespace=acme'],
    [true, null, '?namespace=*'],
    [false, null, ''],
  ])('opens the editor in the namespace of this tab (enforced: %s, picked: %s)', async (enforced, picked, query) => {
    const openTab = vi.spyOn(window, 'open').mockReturnValue(null);
    open(enforced, picked);
    await userEvent.click(screen.getAllByRole('button', { name: 'Create workflow' })[0]);
    expect(openTab).toHaveBeenCalledWith(`/apps/app-1/workflows/new${query}`, '_blank', 'noopener');
    openTab.mockRestore();
  });

  it('still uses the default one where namespaces are not enforced', async () => {
    open(false, null);
    await uploadOne();
    await waitFor(() => expect(createWorkflow).toHaveBeenCalledWith('flow', YAML, 'default'));
  });
});
