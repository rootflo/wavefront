// @vitest-environment jsdom
import { CreatedHmacKey, HmacKey } from '@app/types/payload-encryption';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { AxiosError, AxiosResponse } from 'axios';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import ApiKeysTab from './ApiKeysTab';

const createMutate = vi.fn();
const deleteMutateAsync = vi.fn();

const keys: HmacKey[] = [
  { id: 'k1', client_key: 'hmac_demo0000000001', created_at: '2026-12-01T10:00:00' },
  { id: 'k2', client_key: 'hmac_demo0000000002', created_at: '2026-12-02T10:00:00' },
];

vi.mock('@app/hooks', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@app/hooks')>()),
  useGetHmacKeys: () => ({ data: keys, isLoading: false, isError: false, error: null }),
  useGetPayloadEncryptionRules: () => ({
    data: [{ path: '/floware/v1/orders', action: 'allow', client_keys: ['hmac_demo0000000001'] }],
  }),
  useCreateHmacKey: () => ({ mutate: createMutate, isPending: false }),
  useDeleteHmacKey: () => ({ mutateAsync: deleteMutateAsync }),
}));

const conflict = (paths: string[]) =>
  new AxiosError('Conflict', 'ERR_BAD_REQUEST', undefined, undefined, {
    status: 409,
    data: { meta: { status: 'failure', code: -1, error: 'in use' }, data: { paths } },
  } as AxiosResponse);

describe('ApiKeysTab', () => {
  beforeEach(() => {
    createMutate.mockReset();
    deleteMutateAsync.mockReset();
  });

  it('lists the keys with how many rules use each', () => {
    render(<ApiKeysTab appId="app-1" onEditRules={vi.fn()} />);
    expect(screen.getAllByText('hmac_demo0000000001').length).toBeGreaterThan(0);
    expect(screen.getAllByText('1 rule').length).toBeGreaterThan(0);
    expect(screen.getAllByText('Not used').length).toBeGreaterThan(0);
  });

  it('shows the new secret once, with a warning, after creating a key', async () => {
    const created: CreatedHmacKey = {
      client_key: 'hmac_demo0000000003',
      client_secret: 'fake-secret-for-tests-only',
      created_at: '2026-12-05T10:00:00',
    };
    createMutate.mockImplementation((_vars, callbacks) => callbacks.onSuccess(created));
    render(<ApiKeysTab appId="app-1" onEditRules={vi.fn()} />);
    await userEvent.click(screen.getAllByRole('button', { name: 'Create key' })[0]);

    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('fake-secret-for-tests-only')).toBeInTheDocument();
    expect(within(dialog).getByText(/only time the client secret is shown/)).toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole('button', { name: "I've saved the secret" }));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('names the rules that still use a key it could not delete', async () => {
    deleteMutateAsync.mockRejectedValue(conflict(['/floware/v1/orders']));
    const onEditRules = vi.fn();
    render(<ApiKeysTab appId="app-1" onEditRules={onEditRules} />);
    await userEvent.click(screen.getByRole('button', { name: 'Delete hmac_demo0000000001' }));
    await userEvent.click(screen.getByRole('button', { name: 'Delete' }));

    expect(deleteMutateAsync).toHaveBeenCalledWith('hmac_demo0000000001');
    expect(await screen.findByText('Key in use')).toBeInTheDocument();
    expect(screen.getByText('/floware/v1/orders')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Edit rules' }));
    expect(onEditRules).toHaveBeenCalled();
  });
});
