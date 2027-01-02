// @vitest-environment jsdom
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import BulkUploadDialog, { ExistingItemsQuery } from './BulkUploadDialog';

const LOADED = { isSuccess: true, isFetching: false, isError: false };

const setup = async (existingItems: ExistingItemsQuery) => {
  const onUpload = vi.fn(async () => {});
  const dialog = (query: ExistingItemsQuery) => (
    <BulkUploadDialog
      isOpen
      onOpenChange={vi.fn()}
      title="Upload"
      description="Upload files"
      existingItems={query}
      parseFile={() => ({ error: '' })}
      onUpload={onUpload}
    />
  );
  const { rerender } = render(dialog(existingItems));
  const input = document.querySelector<HTMLInputElement>('input[type="file"]')!;
  await userEvent.upload(input, new File(['id: sales'], 'sales.yaml', { type: 'text/yaml' }));
  await screen.findByText('sales.yaml');
  return { onUpload, update: (query: ExistingItemsQuery) => rerender(dialog(query)) };
};

const uploadButton = () => screen.getByRole('button', { name: 'Upload (1)' });

describe('BulkUploadDialog duplicate check', () => {
  it.each([
    ['loading for the first time', { isSuccess: false, isFetching: true, isError: false }],
    ['refreshing a cached list', { isSuccess: true, isFetching: true, isError: false }],
  ])('blocks the upload while %s, then allows it', async (_, query) => {
    const { onUpload, update } = await setup(query);
    expect(screen.getByText('Checking for duplicates…')).toBeInTheDocument();
    expect(uploadButton()).toBeDisabled();

    update(LOADED);
    expect(screen.getByText('Ready to upload')).toBeInTheDocument();
    await userEvent.click(uploadButton());
    expect(onUpload).toHaveBeenCalledOnce();
  });

  it('blocks the upload and says why when the list fails to load', async () => {
    await setup({ isSuccess: false, isFetching: false, isError: true });
    expect(screen.getByRole('alert')).toHaveTextContent('Could not load the existing items');
    expect(uploadButton()).toBeDisabled();
  });
});
