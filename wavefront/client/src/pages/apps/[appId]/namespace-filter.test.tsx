// @vitest-environment jsdom
import { useNamespaceStore } from '@app/store';
import { renderWithClient } from '@app/test/render';
import { screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router';
import { describe, expect, it, vi } from 'vitest';
import AgentManagement from './agents';
import ChatbotManagement from './chatbots';
import WorkflowManagement from './workflows';

// Every list is empty.
vi.mock('@app/api', () => {
  const service = new Proxy({}, { get: () => async () => ({ data: { meta: { status: 'success' }, data: {} } }) });
  return { default: new Proxy({}, { get: () => service }) };
});

describe.each([
  ['Agents', AgentManagement],
  ['Chatbots', ChatbotManagement],
  ['Workflows', WorkflowManagement],
])('the namespace filter of %s', (title, Page) => {
  it.each([
    ['is there where namespaces are not enforced', false, null, 1],
    ['leaves it to the switcher with all of them picked', true, null, 0],
    ['leaves it to the switcher with one picked', true, 'acme', 0],
  ])('%s', async (_, enforced, picked, count) => {
    useNamespaceStore.setState({ apps: { 'app-1': { enforced, picked } }, asking: false });
    renderWithClient(
      <MemoryRouter initialEntries={['/apps/app-1/list']}>
        <Routes>
          <Route path="/apps/:app/list" element={<Page />} />
        </Routes>
      </MemoryRouter>
    );
    expect(await screen.findByPlaceholderText(`Search ${title.toLowerCase()}`)).toBeInTheDocument();
    expect(screen.queryAllByRole('combobox', { name: /namespace/i })).toHaveLength(count);
  });
});
