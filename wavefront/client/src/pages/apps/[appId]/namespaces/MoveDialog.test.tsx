// @vitest-environment jsdom
import { useNotifyStore } from '@app/store';
import { renderWithClient } from '@app/test/render';
import { MoveResult } from '@app/types/namespace';
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { AxiosError, AxiosResponse } from 'axios';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import MoveDialog from './MoveDialog';

const moveResources = vi.fn();
const copyResources = vi.fn();
vi.mock('@app/api', () => ({
  default: {
    namespaceService: {
      listNamespaces: async () => ({
        data: {
          meta: { status: 'success' },
          data: { data: { enforcement: 'off', namespaces: ['acme', 'beta', 'default'].map((name) => ({ name })) } },
        },
      }),
      moveResources: (...args: unknown[]) => moveResources(...args),
      copyResources: (...args: unknown[]) => copyResources(...args),
    },
  },
}));

const items = [{ kind: 'agent', id: 'a1', name: 'helper', movable: true }];
const entity = { kind: 'agent', id: 'a1', name: 'helper', namespace: 'acme' };
const result = (changes: Partial<MoveResult> = {}): MoveResult => ({
  dry_run: true,
  blockers: [],
  warnings: [],
  rewritten: [],
  moved: [entity],
  ...changes,
});
const blocked = result({
  moved: [],
  blockers: [
    {
      problem: 'would_break',
      message: "agent 'helper' in 'beta' uses tool 'x' in 'acme'",
      locations: [{ document: 'helper.yaml', path: 'agent.tools[0]' }],
    },
  ],
});
const ok = (data: MoveResult) => ({ data: { data: { data } } });

const onClose = vi.fn();
const button = (name: string) => screen.getByRole('button', { name });
const pick = async (name: string) => {
  await userEvent.click(screen.getByRole('combobox', { name: 'Target namespace' }));
  await userEvent.click(await screen.findByRole('option', { name }));
};

beforeEach(() => {
  moveResources.mockReset();
  copyResources.mockReset();
  onClose.mockReset();
  useNotifyStore.getState().reset();
});

describe('MoveDialog', () => {
  beforeEach(() => {
    renderWithClient(<MoveDialog appId="app-1" source="acme" items={items} onClose={onClose} />);
  });

  it('moves what was checked, to where it was checked', async () => {
    moveResources.mockResolvedValue(
      ok(
        result({
          warnings: [{ problem: 'unseen_callers', message: 'Other callers are not known.' }],
          rewritten: [{ ...entity, kind: 'workflow', name: 'flow', versions: [1, 3] }],
        })
      )
    );
    expect(button('Check')).toBeDisabled();
    await pick('default');
    expect(button('Move')).toBeDisabled();
    await userEvent.click(button('Check'));
    expect(await screen.findByText('Other callers are not known.')).toBeInTheDocument();
    expect(screen.getByText('Workflow flow (v1, v3)')).toBeInTheDocument();
    expect(onClose).not.toHaveBeenCalled();

    await userEvent.click(button('Move'));
    await waitFor(() => expect(onClose).toHaveBeenCalled());
    const sent = [{ kind: 'agent', id: 'a1', namespace: 'acme' }];
    expect(moveResources.mock.calls).toEqual([
      ['default', sent, true],
      ['default', sent, false],
    ]);
    expect(useNotifyStore.getState().message).toBe('Moved 1 to default');
  });

  it('shows what stands in the way, and does not offer the move', async () => {
    moveResources.mockResolvedValue(ok(blocked));
    await pick('beta');
    await userEvent.click(button('Check'));
    expect(await screen.findByText(/uses tool 'x'/)).toBeInTheDocument();
    expect(screen.getByText('helper.yaml: agent.tools[0]')).toBeInTheDocument();
    expect(button('Move')).toBeDisabled();
  });

  it('forgets the check when another target is picked', async () => {
    moveResources.mockResolvedValue(ok(result()));
    await pick('beta');
    await userEvent.click(button('Check'));
    await waitFor(() => expect(button('Move')).toBeEnabled());
    await pick('default');
    expect(button('Move')).toBeDisabled();
    expect(screen.queryByText(/Nothing stands in the way/)).not.toBeInTheDocument();
  });

  it('says what a move left undone, and can finish it', async () => {
    const undone = {
      problem: 'cache_not_cleared',
      message: 'Moved, but floware may go on using old copies.',
      copies: ["agent 'helper'"],
    };
    const known = { problem: 'unseen_callers', message: 'Other callers are not known.' };
    moveResources
      .mockResolvedValueOnce(ok(result({ warnings: [known] })))
      .mockResolvedValueOnce(ok(result({ warnings: [known, undone] })))
      .mockRejectedValueOnce(new Error('no answer'))
      .mockResolvedValueOnce(ok(result({ warnings: [known], moved: [] })));
    await pick('beta');
    await userEvent.click(button('Check'));
    await waitFor(() => expect(button('Move')).toBeEnabled());
    await userEvent.click(button('Move'));
    expect(await screen.findByText(/may go on using old copies/)).toBeInTheDocument();
    expect(onClose).not.toHaveBeenCalled();
    expect(button('Check')).toBeDisabled();

    await userEvent.click(button('Try again'));
    await waitFor(() => expect(button('Try again')).toBeEnabled());
    await userEvent.click(button('Try again'));
    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(moveResources.mock.lastCall).toEqual(['beta', [{ kind: 'agent', id: 'a1', namespace: 'acme' }], false]);
  });

  it('shows why a move was refused that had passed the check', async () => {
    moveResources.mockResolvedValueOnce(ok(result())).mockImplementationOnce(async () => {
      // As the axios instance does for every failed request.
      useNotifyStore.getState().notifyError('Nothing was moved');
      throw new AxiosError('Conflict', 'ERR_BAD_REQUEST', undefined, undefined, {
        status: 409,
        data: { meta: { status: 'failure', code: -1, error: 'Nothing was moved' }, data: blocked },
      } as AxiosResponse);
    });
    await pick('beta');
    await userEvent.click(button('Check'));
    await waitFor(() => expect(button('Move')).toBeEnabled());
    await userEvent.click(button('Move'));
    expect(await screen.findByText(/uses tool 'x'/)).toBeInTheDocument();
    expect(button('Move')).toBeDisabled();
    expect(useNotifyStore.getState().visible).toBe(false);
    expect(onClose).not.toHaveBeenCalled();
  });
});

describe('MoveDialog, copying', () => {
  const model = { kind: 'llm_config', id: 'm1', name: 'gpt', namespace: 'acme' };
  const settings = { kind: 'configuration', id: 'c1', name: 'limits', namespace: 'zebra' };
  const copied = result({ moved: undefined, copied: [entity, model, settings] });
  const sent = [{ kind: 'agent', id: 'a1', namespace: 'acme' }];

  beforeEach(() => {
    renderWithClient(<MoveDialog appId="app-1" source="acme" items={items} copying onClose={onClose} />);
  });

  it('copies with what they use, and says what that is', async () => {
    copyResources.mockResolvedValue(ok({ ...copied, rewritten: [{ ...entity, kind: 'function', versions: [] }] }));
    await pick('beta');
    await userEvent.click(button('Check'));
    const check = within(await screen.findByRole('region', { name: 'Result of the check' }));
    expect(check.getAllByRole('listitem').map((item) => item.textContent)).toEqual([
      'LLM config gpt',
      'Configuration limits (from zebra)',
      'Function helper',
    ]);

    await userEvent.click(button('Copy'));
    await waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(copyResources.mock.calls).toEqual([
      ['beta', sent, true, true],
      ['beta', sent, true, false],
    ]);
    expect(moveResources).not.toHaveBeenCalled();
    expect(useNotifyStore.getState().message).toBe('Copied 3 to beta');
  });

  it('copies only what was selected, and checks that again', async () => {
    copyResources.mockResolvedValue(ok(copied));
    await pick('beta');
    await userEvent.click(button('Check'));
    await waitFor(() => expect(button('Copy')).toBeEnabled());
    await userEvent.click(screen.getByRole('checkbox', { name: 'Also copy what they use' }));
    expect(button('Copy')).toBeDisabled();
    await userEvent.click(button('Check'));
    expect(copyResources).toHaveBeenLastCalledWith('beta', sent, false, true);
  });

  it('offers every namespace but their own', async () => {
    await userEvent.click(screen.getByRole('combobox', { name: 'Target namespace' }));
    expect((await screen.findAllByRole('option')).map((option) => option.textContent)).toEqual(['beta', 'default']);
  });

  it('finishes a copy by moving the copies to where they are', async () => {
    const undone = { problem: 'cache_not_cleared', message: 'Copied, but floware may go on using old copies.' };
    copyResources
      .mockResolvedValueOnce(ok(copied))
      .mockResolvedValueOnce(ok({ ...copied, dry_run: false, warnings: [undone] }));
    moveResources
      .mockResolvedValueOnce(ok(blocked))
      .mockResolvedValueOnce(ok(result({ moved: [], warnings: [undone] })))
      .mockResolvedValueOnce(ok(result({ moved: [] })));
    await pick('beta');
    await userEvent.click(button('Check'));
    await waitFor(() => expect(button('Copy')).toBeEnabled());
    await userEvent.click(button('Copy'));
    expect(await screen.findByText('Copied to beta, but not finished')).toBeInTheDocument();
    expect(screen.getByRole('checkbox', { name: 'Also copy what they use' })).toBeDisabled();

    await userEvent.click(button('Try again'));
    expect(await screen.findByText('It could not be finished')).toBeInTheDocument();
    await userEvent.click(button('Try again'));
    await waitFor(() => expect(button('Try again')).toBeEnabled());
    await userEvent.click(button('Try again'));
    await waitFor(() => expect(onClose).toHaveBeenCalled());
    // A configuration cannot be moved, not even there.
    const there = [
      { kind: 'agent', id: 'a1', namespace: 'beta' },
      { kind: 'llm_config', id: 'm1', namespace: 'beta' },
    ];
    expect(moveResources.mock.calls).toEqual(Array(3).fill(['beta', there, false]));
    expect(copyResources).toHaveBeenCalledTimes(2);
    expect(useNotifyStore.getState().message).toBe('Copied 3 to beta');
  });

  it('says what only came out while copying', async () => {
    const known = { problem: 'documents', message: 'Documents that are copied: 2.' };
    const lost = { problem: 'files_missing', message: 'Documents without a file any more: 1.' };
    copyResources
      .mockResolvedValueOnce(ok({ ...copied, warnings: [known] }))
      .mockResolvedValueOnce(ok({ ...copied, dry_run: false, warnings: [known, lost] }));
    await pick('beta');
    await userEvent.click(button('Check'));
    await waitFor(() => expect(button('Copy')).toBeEnabled());
    await userEvent.click(button('Copy'));

    expect(await screen.findByText('Copied 3 to beta. Good to know')).toBeInTheDocument();
    expect(screen.getByText(lost.message)).toBeInTheDocument();
    expect(screen.queryByText(known.message)).not.toBeInTheDocument();
    // It is done: nothing to copy or to finish.
    expect(button('Check')).toBeDisabled();
    expect(screen.queryByRole('button', { name: /^(Copy|Try again)$/ })).not.toBeInTheDocument();
    expect(onClose).not.toHaveBeenCalled();
    await userEvent.click(screen.getAllByRole('button', { name: 'Close' })[0]);
    expect(onClose).toHaveBeenCalled();
    expect(copyResources).toHaveBeenCalledTimes(2);
  });

  it('says both, and closes once it is finished', async () => {
    const lost = { problem: 'files_missing', message: 'Documents without a file any more: 1.' };
    const undone = { problem: 'cache_not_cleared', message: 'Copied, but floware may go on using old copies.' };
    copyResources
      .mockResolvedValueOnce(ok(copied))
      .mockResolvedValueOnce(ok({ ...copied, dry_run: false, warnings: [lost, undone] }));
    // A move always has something to say.
    const always = { problem: 'unseen_callers', message: 'Other callers are not known.' };
    moveResources.mockResolvedValue(ok(result({ moved: [], warnings: [always] })));
    await pick('beta');
    await userEvent.click(button('Check'));
    await waitFor(() => expect(button('Copy')).toBeEnabled());
    await userEvent.click(button('Copy'));

    expect(await screen.findByText('Copied to beta, but not finished')).toBeInTheDocument();
    expect(screen.getByText(undone.message)).toBeInTheDocument();
    expect(screen.getByText(lost.message)).toBeInTheDocument();
    await userEvent.click(button('Try again'));
    await waitFor(() => expect(onClose).toHaveBeenCalled());
  });

  it('cannot finish what can only be copied', async () => {
    const undone = { problem: 'cache_not_cleared', message: 'Copied, but floware may go on using old copies.' };
    copyResources.mockResolvedValue(ok(result({ moved: undefined, copied: [settings], warnings: [undone] })));
    await pick('beta');
    await userEvent.click(button('Check'));
    await waitFor(() => expect(button('Copy')).toBeEnabled());
    await userEvent.click(button('Copy'));
    expect(await screen.findByText('Copied to beta, but not finished')).toBeInTheDocument();
    expect(button('Try again')).toBeDisabled();
  });
});
