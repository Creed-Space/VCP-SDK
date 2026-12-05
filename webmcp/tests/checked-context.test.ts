import { readFileSync } from 'node:fs';
import { describe, expect, it } from 'vitest';
import { contextFromJSONChecked, decodeContextChecked, encodeContextChecked } from '../src/extensions/checked-context.js';
import type { VCPContext } from '../src/extensions/context.js';

const goldens = JSON.parse(readFileSync(new URL('../../testdata/checked_context_profile.json', import.meta.url), 'utf8')) as {
  valid: Array<{ id: string; input: unknown; wire: string; normalized: unknown }>;
  valid_wire: Array<{ id: string; wire: string; canonical_wire: string; normalized: unknown }>;
  invalid_wire: string[];
  invalid_objects: unknown[];
  generated_boundary_cases: Array<{ wire_prefix: string; repeated_input_token: string; repeat: number }>;
};

// A test-only semantic projection; legacy production JSON serialization is unchanged.
function project(context: VCPContext): unknown {
  const personal = Object.fromEntries(Object.entries(context.personal).map(([name, state]) => [
    name, state.intensity === null ? { value: state.value } : { value: state.value, intensity: state.intensity },
  ]));
  return { situational: context.situational, personal };
}

const unchecked = (input: unknown): VCPContext => input as VCPContext;

describe('additive checked context profile', () => {
  for (const sample of goldens.valid) {
    it(`shared object and wire: ${sample.id}`, () => {
      const context = contextFromJSONChecked(sample.input);
      expect(project(context)).toEqual(sample.normalized);
      expect(encodeContextChecked(context)).toBe(sample.wire);
      expect(project(decodeContextChecked(sample.wire))).toEqual(sample.normalized);
    });
  }
  for (const sample of goldens.valid_wire) {
    it(`shared canonicalization: ${sample.id}`, () => {
      const context = decodeContextChecked(sample.wire);
      expect(project(context)).toEqual(sample.normalized);
      expect(encodeContextChecked(context)).toBe(sample.canonical_wire);
    });
  }
  for (const [index, wire] of goldens.invalid_wire.entries()) {
    it(`rejects shared wire ${index}`, () => expect(() => decodeContextChecked(wire)).toThrow(Error));
  }
  for (const [index, input] of goldens.invalid_objects.entries()) {
    it(`rejects shared object at ingestion and encode ${index}`, () => {
      expect(() => contextFromJSONChecked(input)).toThrow(Error);
      expect(() => encodeContextChecked(unchecked(input))).toThrow(Error);
    });
  }
  it('normalizes bare value aliases and concatenated tokens without splitting ZWJ', () => {
    const context = contextFromJSONChecked({ situational: { time: ['☀🌅'], company: ['👨‍👩‍👧', '👥'] } });
    expect(context.situational.time).toEqual(['☀️', '🌅']);
    expect(encodeContextChecked(context)).toBe('⏰☀️🌅|👥👨‍👩‍👧👥');
    expect(decodeContextChecked('⏰☀x').situational.time).toEqual(['☀x']);
    expect(() => contextFromJSONChecked({ situational: { time: ['☀🌅', '🌙'] } })).toThrow();
  });
  it('copies accepted maps, arrays and states and revalidates mutations', () => {
    const input = { situational: { time: ['☀'] }, personal: { cognitive_state: { value: 'focused', intensity: 4 } } };
    const context = contextFromJSONChecked(input);
    expect(input.situational.time).toEqual(['☀']);
    input.situational.time[0] = 'changed';
    input.personal.cognitive_state.value = 'changed';
    expect(encodeContextChecked(context)).toBe('⏰☀️‖🧠focused:4');
    (context.situational.time as string[]).push('opaque');
    expect(() => encodeContextChecked(context)).toThrow();
  });
  it('accepts null-prototype own-data records and rejects inherited fields', () => {
    const input = Object.assign(Object.create(null), { personal: Object.assign(Object.create(null), {
      cognitive_state: Object.assign(Object.create(null), { value: 'focused' }),
    }) });
    expect(encodeContextChecked(contextFromJSONChecked(input))).toBe('‖🧠focused');
    expect(() => contextFromJSONChecked(Object.create({ situational: {} }))).toThrow();
    expect(() => contextFromJSONChecked(new Date())).toThrow();
  });
  it('rejects accessors, symbols, coercion and sparse or decorated arrays without calling getters', () => {
    let calls = 0;
    const getter = { get() { calls++; return {}; }, enumerable: true };
    const cases: unknown[] = [
      Object.defineProperty({}, 'situational', getter),
      { situational: Object.defineProperty({}, 'time', getter) },
      { personal: { cognitive_state: Object.defineProperty({}, 'value', getter) } },
      { personal: { cognitive_state: { value: 'focused', intensity: undefined } } },
      { situational: { time: [new String('🌅')] } },
      { situational: { time: new Array(1) } },
      { situational: { time: Object.defineProperty(['🌅'], '0', getter) } },
      { situational: { time: Object.assign(['🌅'], { extra: true }) } },
      { situational: { time: Object.assign(['🌅'], { '4294967295': 'ignored' }) } },
      { situational: { time: Object.assign(['🌅'], { '99999999999999999999': 'ignored' }) } },
      { situational: { time: Object.defineProperty(['🌅'], '4294967295', getter) } },
      { situational: { time: Object.defineProperty(['🌅'], '99999999999999999999', getter) } },
      { [Symbol('unknown')]: 1 },
      Object.defineProperty({}, 'unknown', { value: 1 }),
    ];
    for (const input of cases) {
      expect(() => contextFromJSONChecked(input)).toThrow();
      expect(() => encodeContextChecked(unchecked(input))).toThrow();
    }
    expect(calls).toBe(0);
  });
  it('enforces exact personal category and intensity syntax', () => {
    for (const value of ['a', 'a'.repeat(64), 'future_state']) {
      expect(encodeContextChecked(contextFromJSONChecked({ personal: { cognitive_state: { value } } }))).toBe('‖🧠' + value);
    }
    for (const value of ['', 'a'.repeat(65), '_a', 'a1', 'é', 'Focused']) {
      expect(() => contextFromJSONChecked({ personal: { cognitive_state: { value } } })).toThrow();
    }
    for (const intensity of [NaN, Infinity, -Infinity, undefined, {}, false]) {
      expect(() => contextFromJSONChecked({ personal: { cognitive_state: { value: 'focused', intensity } } })).toThrow();
    }
    for (const suffix of [':-1', ':1.0', ':1:2', ': 4', ':４']) {
      expect(() => decodeContextChecked('‖🧠focused' + suffix)).toThrow();
    }
    expect(decodeContextChecked('‖🧠focused').personal.cognitive_state?.intensity).toBeNull();
  });
  it('rejects every profile whitespace/control and lone surrogate on all boundaries', () => {
    const codes = [...Array.from({ length: 33 }, (_, i) => i), 0x7f, 0xa0, 0x1680,
      ...Array.from({ length: 11 }, (_, i) => 0x2000 + i), 0x2028, 0x2029, 0x202f, 0x205f, 0x3000, 0xfeff, 0xd800, 0xdfff];
    for (const code of codes) {
      const value = 'x' + String.fromCodePoint(code);
      const input = { situational: { space: [value] } };
      expect(() => decodeContextChecked('📍' + value)).toThrow();
      expect(() => contextFromJSONChecked(input)).toThrow();
      expect(() => encodeContextChecked(unchecked(input))).toThrow();
    }
    expect(decodeContextChecked('📍x\u0085').situational.space).toEqual(['x\u0085']);
  });
  it('counts Unicode scalars at the exact wire/canonical bound', () => {
    const value = '😀'.repeat(8191);
    const wire = '📍' + value;
    const input = { situational: { space: [value] } };
    expect(encodeContextChecked(contextFromJSONChecked(input))).toBe(wire);
    expect(encodeContextChecked(decodeContextChecked(wire))).toBe(wire);
    const tooLarge = { situational: { space: [value + '😀'] } };
    expect(() => decodeContextChecked(wire + '😀')).toThrow();
    expect(() => contextFromJSONChecked(tooLarge)).toThrow();
    expect(() => encodeContextChecked(unchecked(tooLarge))).toThrow();
  });
  it('rejects canonical alias expansion exceeding the bound on every success path', () => {
    for (const sample of goldens.generated_boundary_cases) {
      const value = sample.repeated_input_token.repeat(sample.repeat);
      expect(() => decodeContextChecked(sample.wire_prefix + value)).toThrow();
      const input = { situational: { time: [value] } };
      expect(() => contextFromJSONChecked(input)).toThrow();
      expect(() => encodeContextChecked(unchecked(input))).toThrow();
    }
  });
  it('requires primitive wire strings and rejects unknown or repeated dimensions', () => {
    for (const input of [null, {}, new String(''), 1]) {
      expect(() => decodeContextChecked(input as string)).toThrow();
    }
    for (const wire of ['‖🧠focused|🧠calm', '‖🧠focused|', '⏰🌅‖💭calm‖🔋rested']) {
      expect(() => decodeContextChecked(wire)).toThrow();
    }
  });
});
