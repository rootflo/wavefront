// @vitest-environment jsdom
import { HmacKey, PayloadEncryptionRule } from '@app/types/payload-encryption';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import PayloadEncryptionTab from './PayloadEncryptionTab';
import { RuleDraft } from './payload-encryption-rules';

const saveMutate = vi.fn();
const saveReset = vi.fn();
let savedRules: PayloadEncryptionRule[] = [];
let keys: HmacKey[] = [];

vi.mock('@app/hooks', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@app/hooks')>()),
  useGetPayloadEncryptionRules: () => ({ data: savedRules, isLoading: false, error: null }),
  useGetHmacKeys: () => ({ data: keys, isLoading: false, isSuccess: true, error: null }),
  useUpdatePayloadEncryptionRules: () => ({ mutate: saveMutate, reset: saveReset, isPending: false, error: null }),
}));

const key = (clientKey: string): HmacKey => ({
  id: clientKey,
  client_key: clientKey,
  created_at: '2026-12-01T10:00:00',
});

const onGoToKeys = vi.fn();

// The page holds the drafts; this stands in for it.
const Harness = () => {
  const [drafts, setDrafts] = useState<RuleDraft[] | null>(null);
  return <PayloadEncryptionTab appId="app-1" drafts={drafts} onDraftsChange={setDrafts} onGoToKeys={onGoToKeys} />;
};

// The header renders the button twice: on the title row, and as the phone's floating pill.
const saveButton = () => screen.getAllByRole('button', { name: 'Save rules' })[0];

describe('PayloadEncryptionTab', () => {
  beforeEach(() => {
    saveMutate.mockReset();
    onGoToKeys.mockReset();
    savedRules = [
      { path: '/floware/v1/orders/{order_id}', action: 'allow', client_keys: ['hmac_demo0000000001'] },
      { path: '/floware/v1/orders/public', action: 'deny', client_keys: [] },
    ];
    keys = [key('hmac_demo0000000001'), key('hmac_demo0000000002')];
  });

  it('shows the saved rules with Save off until something changes', () => {
    render(<Harness />);
    expect(screen.getAllByTestId('encryption-rule')).toHaveLength(2);
    expect(screen.getByDisplayValue('/floware/v1/orders/{order_id}')).toBeInTheDocument();
    expect(screen.getByText('Never encrypted, for any key')).toBeInTheDocument();
    expect(saveButton()).toBeDisabled();
  });

  it('saves the whole list after an edit', async () => {
    render(<Harness />);
    const path = screen.getByDisplayValue('/floware/v1/orders/public');
    await userEvent.clear(path);
    await userEvent.type(path, '/floware/v1/orders/export');
    await userEvent.click(saveButton());

    await waitFor(() => expect(saveMutate).toHaveBeenCalledTimes(1));
    expect(saveMutate.mock.calls[0][0]).toEqual({
      rules: [
        { path: '/floware/v1/orders/{order_id}', action: 'allow', client_keys: ['hmac_demo0000000001'] },
        { path: '/floware/v1/orders/export', action: 'deny', client_keys: [] },
      ],
    });
  });

  it('keeps Save off and says why while a new rule is invalid', async () => {
    render(<Harness />);
    await userEvent.click(screen.getAllByRole('button', { name: 'Add rule' })[0]);
    const path = screen.getByLabelText('Rule 3 path');
    await userEvent.type(path, 'orders');
    await userEvent.tab();

    expect(screen.getByText("Path must start with '/'")).toBeInTheDocument();
    expect(screen.getByText('Choose at least one key')).toBeInTheDocument();
    expect(saveButton()).toBeDisabled();
  });

  it('points to the API keys tab when there are no keys and no rules', async () => {
    savedRules = [];
    keys = [];
    render(<Harness />);
    expect(screen.getByText('Create an API key first')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Go to API keys' }));
    expect(onGoToKeys).toHaveBeenCalled();
  });

  it('offers to add the first rule when there are keys but no rules', () => {
    savedRules = [];
    render(<Harness />);
    expect(screen.getByText('No encryption rules')).toBeInTheDocument();
  });
});
