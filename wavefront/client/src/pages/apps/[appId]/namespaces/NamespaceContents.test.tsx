// @vitest-environment jsdom
import { renderWithClient } from '@app/test/render';
import { NamespaceResource } from '@app/types/namespace';
import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import NamespaceContents from './NamespaceContents';

const resources: NamespaceResource[] = [
  { kind: 'agent', id: 'a1', name: 'helper', movable: true, copyable: true },
  { kind: 'configuration', id: 'c1', name: 'limits', movable: false, copyable: true },
  { kind: 'email_connection', id: 'e1', name: 'support', movable: true, copyable: false },
  { kind: 'guardrail_policy', id: 'g1', name: 'policy', movable: false, copyable: false },
  // As an older floware lists it.
  { kind: 'secret', id: 's1', name: 'token', movable: true },
];
vi.mock('@app/api', () => ({
  default: {
    namespaceService: {
      listNamespaces: async () => ({
        data: {
          meta: { status: 'success' },
          data: { data: { namespaces: ['acme', 'beta'].map((name) => ({ name })) } },
        },
      }),
      listResources: async () => ({ data: { data: { data: { resources } } } }),
    },
  },
}));

const box = (name: string) => screen.getByRole('checkbox', { name: `Select ${name}` });
const button = (name: string) => screen.getByRole('button', { name });

describe('NamespaceContents', () => {
  beforeEach(async () => {
    renderWithClient(<NamespaceContents appId="app-1" name="acme" />);
    await screen.findByText('helper');
  });

  it('offers to move and to copy what is selected', async () => {
    expect(button('Move')).toBeDisabled();
    expect(button('Copy')).toBeDisabled();
    await userEvent.click(box('helper'));
    expect(button('Move 1 selected')).toBeEnabled();

    await userEvent.click(button('Copy 1 selected'));
    const dialog = within(await screen.findByRole('dialog', { name: 'Copy to another namespace' }));
    expect(dialog.getByText('Agent: helper')).toBeInTheDocument();
    await userEvent.click(dialog.getByRole('button', { name: 'Cancel' }));

    await userEvent.click(button('Move 1 selected'));
    const other = within(await screen.findByRole('dialog', { name: 'Move to another namespace' }));
    expect(other.queryByRole('checkbox')).not.toBeInTheDocument();
  });

  it('says why something selected cannot be moved or copied', async () => {
    expect(box('policy')).toBeDisabled();
    await userEvent.click(box('helper'));
    await userEvent.click(box('limits'));
    expect(button('Copy 2 selected')).toBeEnabled();
    expect(button('Move 2 selected')).toBeDisabled();
    expect(screen.getByRole('status')).toHaveTextContent('Cannot be moved, only copied: Configuration.');

    await userEvent.click(box('limits'));
    await userEvent.click(box('support'));
    await userEvent.click(box('token'));
    expect(button('Copy 3 selected')).toBeDisabled();
    expect(button('Move 3 selected')).toBeEnabled();
    expect(screen.getByRole('status')).toHaveTextContent('Cannot be copied: Email connection and Secret.');
  });
});
