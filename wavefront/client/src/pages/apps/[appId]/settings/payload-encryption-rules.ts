import { PayloadEncryptionAction, PayloadEncryptionRule } from '@app/types/payload-encryption';

// Limits the server enforces (auth_module payload_encryption_service).
export const MAX_RULES = 200;
export const MAX_KEYS_PER_RULE = 50;
export const MAX_PATH_LENGTH = 512;

export const ACTION_LABELS: Record<PayloadEncryptionAction, string> = {
  allow: 'Require encryption',
  deny: 'Exclude',
};

/** A rule as edited: `id` keeps React rows stable while paths change; the path is kept as typed. */
export interface RuleDraft {
  id: string;
  path: string;
  action: PayloadEncryptionAction;
  clientKeys: string[];
}

export interface RuleErrors {
  path?: string;
  clientKeys?: string;
}

let nextDraftId = 0;
const newDraftId = () => `rule-${++nextDraftId}`;

export const emptyRule = (): RuleDraft => ({ id: newDraftId(), path: '', action: 'allow', clientKeys: [] });

export const toDrafts = (rules: PayloadEncryptionRule[]): RuleDraft[] =>
  rules.map((rule) => ({ id: newDraftId(), path: rule.path, action: rule.action, clientKeys: [...rule.client_keys] }));

/** The PUT body: paths trimmed, keys de-duplicated, and none on a deny rule (the server rejects them). */
export const toRules = (drafts: RuleDraft[]): PayloadEncryptionRule[] =>
  drafts.map((draft) => ({
    path: draft.path.trim(),
    action: draft.action,
    client_keys: draft.action === 'allow' ? [...new Set(draft.clientKeys)] : [],
  }));

/**
 * The same checks the server makes, so the Save button can stay off until they pass.
 * `knownKeys` flags keys that no longer exist; leave it out while the key list is loading.
 */
export const validateRule = (draft: RuleDraft, knownKeys?: ReadonlySet<string>): RuleErrors => {
  const errors: RuleErrors = {};
  const path = draft.path.trim();
  if (!path) {
    errors.path = 'Enter a path';
  } else if (!path.startsWith('/')) {
    errors.path = "Path must start with '/'";
  } else if (/\s/.test(path)) {
    errors.path = 'Path cannot contain spaces';
  } else if (path.length > MAX_PATH_LENGTH) {
    errors.path = `Path must be at most ${MAX_PATH_LENGTH} characters`;
  }

  if (draft.action === 'allow') {
    const keys = new Set(draft.clientKeys);
    const unknown = knownKeys ? [...keys].filter((key) => !knownKeys.has(key)) : [];
    if (keys.size === 0) {
      errors.clientKeys = 'Choose at least one key';
    } else if (unknown.length > 0) {
      errors.clientKeys = `Unknown key${unknown.length > 1 ? 's' : ''}: ${unknown.join(', ')}`;
    } else if (keys.size > MAX_KEYS_PER_RULE) {
      errors.clientKeys = `At most ${MAX_KEYS_PER_RULE} keys per rule`;
    }
  }
  return errors;
};

export const hasErrors = (errors: RuleErrors) => Boolean(errors.path || errors.clientKeys);

/** Whether the drafts would save as anything other than `saved`. Key order within a rule doesn't count. */
export const rulesChanged = (drafts: RuleDraft[], saved: PayloadEncryptionRule[]): boolean => {
  const next = toRules(drafts);
  if (next.length !== saved.length) return true;
  return next.some((rule, index) => {
    const before = saved[index];
    return (
      rule.path !== before.path ||
      rule.action !== before.action ||
      [...rule.client_keys].sort().join('\n') !== [...new Set(before.client_keys)].sort().join('\n')
    );
  });
};
