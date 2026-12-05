import { describe, expect, it } from 'vitest';
import {
  MAX_KEYS_PER_RULE,
  RuleDraft,
  emptyRule,
  hasErrors,
  rulesChanged,
  toDrafts,
  toRules,
  validateRule,
} from './payload-encryption-rules';

const draft = (patch: Partial<RuleDraft>): RuleDraft => ({ ...emptyRule(), ...patch });

describe('validateRule', () => {
  it('accepts an allow rule with a {param} path and a key', () => {
    const errors = validateRule(draft({ path: '/floware/v1/orders/{order_id}', clientKeys: ['hmac_a'] }));
    expect(errors).toEqual({});
    expect(hasErrors(errors)).toBe(false);
  });

  it.each([
    ['', 'Enter a path'],
    ['floware/v1/orders', "Path must start with '/'"],
    ['/floware/v1/my orders', 'Path cannot contain spaces'],
    ['/floware/v1/orders\t', undefined],
    [`/${'a'.repeat(512)}`, 'Path must be at most 512 characters'],
  ])('checks the path %j', (path, expected) => {
    expect(validateRule(draft({ path, clientKeys: ['hmac_a'] })).path).toBe(expected);
  });

  it('needs at least one key on an allow rule', () => {
    expect(validateRule(draft({ path: '/x', action: 'allow', clientKeys: [] })).clientKeys).toBe(
      'Choose at least one key'
    );
  });

  it('ignores keys on a deny rule, which never takes any', () => {
    expect(validateRule(draft({ path: '/x', action: 'deny', clientKeys: [] }))).toEqual({});
    expect(validateRule(draft({ path: '/x', action: 'deny', clientKeys: ['hmac_a'] }))).toEqual({});
  });

  it('names keys that no longer exist, once the key list is known', () => {
    const rule = draft({ path: '/x', clientKeys: ['hmac_a', 'hmac_gone'] });
    expect(validateRule(rule).clientKeys).toBeUndefined();
    expect(validateRule(rule, new Set(['hmac_a'])).clientKeys).toBe('Unknown key: hmac_gone');
  });

  it('caps the keys per rule', () => {
    const clientKeys = Array.from({ length: MAX_KEYS_PER_RULE + 1 }, (_, i) => `hmac_${i}`);
    expect(validateRule(draft({ path: '/x', clientKeys })).clientKeys).toBe('At most 50 keys per rule');
  });
});

describe('toRules', () => {
  it('trims paths, de-duplicates keys and drops keys from deny rules', () => {
    expect(
      toRules([
        draft({ path: ' /a ', action: 'allow', clientKeys: ['hmac_a', 'hmac_b', 'hmac_a'] }),
        draft({ path: '/b', action: 'deny', clientKeys: ['hmac_a'] }),
      ])
    ).toEqual([
      { path: '/a', action: 'allow', client_keys: ['hmac_a', 'hmac_b'] },
      { path: '/b', action: 'deny', client_keys: [] },
    ]);
  });

  it('round-trips the saved rules', () => {
    const rules = [
      { path: '/a/{id}', action: 'allow' as const, client_keys: ['hmac_a'] },
      { path: '/a/public', action: 'deny' as const, client_keys: [] },
    ];
    expect(toRules(toDrafts(rules))).toEqual(rules);
  });
});

describe('rulesChanged', () => {
  const saved = [{ path: '/a', action: 'allow' as const, client_keys: ['hmac_a', 'hmac_b'] }];

  it('is false for the loaded rules, and for key order or surrounding spaces alone', () => {
    expect(rulesChanged(toDrafts(saved), saved)).toBe(false);
    expect(rulesChanged([draft({ path: ' /a', clientKeys: ['hmac_b', 'hmac_a'] })], saved)).toBe(false);
  });

  it('is true for an edited path, action, key list, or rule count', () => {
    expect(rulesChanged([draft({ path: '/b', clientKeys: ['hmac_a', 'hmac_b'] })], saved)).toBe(true);
    expect(rulesChanged([draft({ path: '/a', action: 'deny' })], saved)).toBe(true);
    expect(rulesChanged([draft({ path: '/a', clientKeys: ['hmac_a'] })], saved)).toBe(true);
    expect(rulesChanged([], saved)).toBe(true);
  });
});
