// @vitest-environment jsdom
import { renderWithClient } from '@app/test/render';
import { DynamicQuery } from '@app/types/datasource';
import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import DynamicQueries from './DynamicQueries';

const queries: DynamicQuery[] = Array.from({ length: 23 }, (_, i) => {
  const file = `query_${String(i + 1).padStart(2, '0')}.yaml`;
  return { version: 'v1', file, full_path: `dynamic_query/v1/${file}` };
});

const renderList = () =>
  renderWithClient(
    <DynamicQueries
      dynamicQueries={queries}
      onCreate={vi.fn()}
      onDownload={vi.fn()}
      onDownloadMany={vi.fn()}
      onUploadMany={vi.fn()}
      setQueryCrud={vi.fn()}
      setSelectedQuery={vi.fn()}
    />
  );

describe('DynamicQueries', () => {
  it('shows one page of queries at a time', async () => {
    renderList();
    expect(screen.getByText('1–10 of 23')).toBeInTheDocument();
    expect(screen.getByText('query_10.yaml')).toBeInTheDocument();
    expect(screen.queryByText('query_11.yaml')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Previous' })).toBeDisabled();

    await userEvent.click(screen.getByRole('button', { name: 'Next' }));
    await userEvent.click(screen.getByRole('button', { name: 'Next' }));

    expect(screen.getByText('21–23 of 23')).toBeInTheDocument();
    expect(screen.getByText('query_23.yaml')).toBeInTheDocument();
    expect(screen.queryByText('query_10.yaml')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Next' })).toBeDisabled();
  });

  it('searches every query, not just the shown page, and starts the matches on their first page', async () => {
    renderList();
    await userEvent.click(screen.getByRole('button', { name: 'Next' }));
    await userEvent.type(screen.getByPlaceholderText('Search queries'), 'query_2');

    expect(screen.getByText('1–4 of 4')).toBeInTheDocument();
    expect(screen.getByText('query_23.yaml')).toBeInTheDocument();
  });
});
