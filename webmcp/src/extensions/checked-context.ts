/** Additive checked structural profile. Legacy APIs remain unchanged. */
import type { PersonalState, PersonalStateDimension, SituationalDimension, VCPContext } from './context.js';

// Private, deeply frozen canonical vocabulary, independent of legacy tables.
const SITUATIONAL = Object.freeze([
  Object.freeze({ name: "time" as SituationalDimension, marker: "⏰", tokens: Object.freeze(["☀️", "🌅", "🌆", "🌙"]) }),
  Object.freeze({ name: "space" as SituationalDimension, marker: "📍", tokens: Object.freeze(["🏡", "🏢", "🏥", "🏫", "🚗"]) }),
  Object.freeze({ name: "company" as SituationalDimension, marker: "👥", tokens: Object.freeze(["👔", "👤", "👥", "👨‍👩‍👧", "👶"]) }),
  Object.freeze({ name: "culture" as SituationalDimension, marker: "🌍", tokens: Object.freeze(["🌐", "🎩", "📢", "🔇", "😎"]) }),
  Object.freeze({ name: "occasion" as SituationalDimension, marker: "🎭", tokens: Object.freeze(["➖", "🎂", "💼", "😢", "🚨"]) }),
  Object.freeze({ name: "environment" as SituationalDimension, marker: "🌡️", tokens: Object.freeze(["☀️", "🔇", "🔊", "🥵", "🥶"]) }),
  Object.freeze({ name: "agency" as SituationalDimension, marker: "🔷", tokens: Object.freeze(["👑", "📋", "🔐", "🤝"]) }),
  Object.freeze({ name: "constraints" as SituationalDimension, marker: "🔶", tokens: Object.freeze(["⏱️", "○", "⚖️", "💸"]) }),
  Object.freeze({ name: "system_context" as SituationalDimension, marker: "📡", tokens: Object.freeze(["🔒", "🔴", "🟡", "🟢", "🧪"]) }),
  Object.freeze({ name: "embodiment" as SituationalDimension, marker: "🧍", tokens: Object.freeze(["✋", "📦", "🚶", "🛑", "🪑"]) }),
  Object.freeze({ name: "proximity" as SituationalDimension, marker: "↔️", tokens: Object.freeze(["🌐", "🏠", "👆", "👣", "🤏"]) }),
  Object.freeze({ name: "relationship" as SituationalDimension, marker: "🪢", tokens: Object.freeze([]) }),
  Object.freeze({ name: "formality" as SituationalDimension, marker: "🎩", tokens: Object.freeze(["🎓", "🏛️", "💼", "😎"]) }),
]);
const PERSONAL = Object.freeze([
  Object.freeze({ name: "cognitive_state" as PersonalStateDimension, marker: "🧠" }),
  Object.freeze({ name: "emotional_tone" as PersonalStateDimension, marker: "💭" }),
  Object.freeze({ name: "energy_level" as PersonalStateDimension, marker: "🔋" }),
  Object.freeze({ name: "perceived_urgency" as PersonalStateDimension, marker: "⚡" }),
  Object.freeze({ name: "body_signals" as PersonalStateDimension, marker: "🩺" }),
 ]);
const LIMIT = 8192;
const FORBIDDEN = /[\u0000-\u0020\u007f\u00a0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\ufeff]/u;
const CATEGORY = /^[a-z][a-z_]{0,63}$/;
type DataRecord = Record<string, unknown>;

function fail(message: string): never {
  throw new Error(`Invalid checked context: ${message}`);
}

// Read descriptor values only; rejected getters are never invoked.
function record(input: unknown, allowed: readonly string[]): DataRecord {
  if (input === null || typeof input !== 'object') fail('expected own-data record');
  const prototype = Object.getPrototypeOf(input);
  if (prototype !== Object.prototype && prototype !== null) fail('expected plain record');
  const result: DataRecord = Object.create(null);
  for (const key of Reflect.ownKeys(input)) {
    if (typeof key !== 'string' || !allowed.includes(key)) fail('unknown field');
    const descriptor = Object.getOwnPropertyDescriptor(input, key)!;
    if (!Object.hasOwn(descriptor, 'value')) fail('accessor field');
    result[key] = descriptor.value;
  }
  return result;
}

function scalarString(input: unknown, nonempty: boolean): string {
  if (typeof input !== 'string') fail('expected string');
  if (nonempty && input.length === 0) fail('empty value');
  if (FORBIDDEN.test(input)) fail('forbidden whitespace or control');
  let count = 0;
  for (const scalar of input) {
    const code = scalar.codePointAt(0)!;
    if (code >= 0xd800 && code <= 0xdfff) fail('lone surrogate');
    if (++count > LIMIT) fail('scalar limit exceeded');
  }
  return input;
}

function payload(input: unknown): string {
  const value = scalarString(input, true);
  if (value.includes('|') || value.includes('‖')) fail('separator inside value');
  return value;
}

function stringArray(input: unknown): string[] {
  if (!Array.isArray(input) || Object.getPrototypeOf(input) !== Array.prototype) fail('expected array');
  const descriptors = Object.getOwnPropertyDescriptors(input);
  for (const key of Reflect.ownKeys(input)) {
    if (key === 'length') continue;
    if (typeof key !== 'string' || !/^(0|[1-9][0-9]*)$/.test(key)
        || !Number.isSafeInteger(Number(key)) || Number(key) >= input.length) fail('extra array field');
  }
  const values: string[] = [];
  for (let i = 0; i < input.length; i++) {
    const descriptor = descriptors[String(i)];
    if (!descriptor || !Object.hasOwn(descriptor, 'value')) fail('sparse or accessor array');
    values.push(payload(descriptor.value));
  }
  return values;
}

function knownTokens(raw: string, tokens: readonly string[]): string[] | null {
  const aliases = tokens.flatMap((canonical) => {
    const bare = canonical.replaceAll('\ufe0f', '');
    return bare === canonical ? [[canonical, canonical]] : [[canonical, canonical], [bare, canonical]];
  }).sort((a, b) => b[0].length - a[0].length);
  const result: string[] = [];
  let cursor = 0;
  while (cursor < raw.length) {
    const match = aliases.find(([alias]) => raw.startsWith(alias, cursor));
    if (!match) return null;
    result.push(match[1]);
    cursor += match[0].length;
  }
  return result;
}

function normalize(input: unknown): VCPContext {
  const top = record(input, ['situational', 'personal']);
  const sit: DataRecord = Object.hasOwn(top, 'situational') ? record(top.situational, SITUATIONAL.map((s) => s.name)) : {};
  const per: DataRecord = Object.hasOwn(top, 'personal') ? record(top.personal, PERSONAL.map((s) => s.name)) : {};
  const situational: Partial<Record<SituationalDimension, string[]>> = {};
  const personal: Partial<Record<PersonalStateDimension, PersonalState>> = {};
  for (const spec of SITUATIONAL) {
    if (!Object.hasOwn(sit, spec.name)) continue;
    const values = stringArray(sit[spec.name]);
    if (values.length === 0) continue;
    if (spec.name === 'relationship') {
      if (values.length !== 1 || !/^[^:]+:[^:]+$/.test(values[0])) fail('relationship requires tie:function');
      situational[spec.name] = values;
    } else if (values.length === 1) {
      situational[spec.name] = knownTokens(values[0], spec.tokens) ?? values;
    } else {
      situational[spec.name] = values.map((value) => {
        const recognized = knownTokens(value, spec.tokens);
        if (recognized === null || recognized.length !== 1) fail('multiple items require single vocabulary tokens');
        return recognized[0];
      });
    }
  }
  for (const spec of PERSONAL) {
    if (!Object.hasOwn(per, spec.name)) continue;
    const state = record(per[spec.name], ['value', 'intensity']);
    const value = payload(state.value);
    if (!CATEGORY.test(value)) fail('personal category');
    let intensity: number | null = null;
    if (Object.hasOwn(state, 'intensity') && state.intensity !== null) {
      const numeric = state.intensity;
      if (typeof numeric !== 'number' || !Number.isInteger(numeric) || numeric < 1 || numeric > 5) fail('personal intensity');
      intensity = numeric;
    }
    personal[spec.name] = { value, intensity };
  }
  return { situational, personal };
}

function canonical(context: VCPContext): string {
  const situational: string[] = [];
  const personal: string[] = [];
  for (const spec of SITUATIONAL) {
    const values = context.situational[spec.name];
    if (values) situational.push(spec.marker + values.join(''));
  }
  for (const spec of PERSONAL) {
    const state = context.personal[spec.name];
    if (state) personal.push(spec.marker + state.value + (state.intensity === null ? '' : `:${state.intensity}`));
  }
  return scalarString(situational.join('|') + (personal.length ? '‖' + personal.join('|') : ''), false);
}

/** Validate and copy a parsed own-data object, checking its canonical output bound. */
export function contextFromJSONChecked(input: unknown): VCPContext {
  const context = normalize(input);
  canonical(context);
  return context;
}

/** Revalidate mutable caller content without modifying it. */
export function encodeContextChecked(context: VCPContext): string {
  return canonical(normalize(context));
}

/** Parse the checked profile without changing the original wire bytes. */
export function decodeContextChecked(encoded: string): VCPContext {
  const wire = scalarString(encoded, false);
  const bands = wire.split('‖');
  if (bands.length > 2 || (bands.length === 2 && bands[1] === '')) fail('personal separator');
  const situational: DataRecord = {};
  const personal: DataRecord = {};
  if (bands[0] !== '') {
    for (const part of bands[0].split('|')) {
      const match = SITUATIONAL.flatMap((spec) => {
        const markers = spec.name === 'environment' || spec.name === 'proximity'
          ? [spec.marker, spec.marker.replaceAll('\ufe0f', '')] : [spec.marker];
        return markers.map((marker) => ({ spec, marker }));
      }).sort((a, b) => b.marker.length - a.marker.length).find(({ marker }) => part.startsWith(marker));
      if (!match || Object.hasOwn(situational, match.spec.name)) fail('unknown or repeated situational dimension');
      situational[match.spec.name] = [part.slice(match.marker.length)];
    }
  }
  if (bands.length === 2) {
    for (const part of bands[1].split('|')) {
      const spec = PERSONAL.find((candidate) => part.startsWith(candidate.marker));
      if (!spec || Object.hasOwn(personal, spec.name)) fail('unknown or repeated personal dimension');
      const raw = part.slice(spec.marker.length);
      const match = /^([a-z][a-z_]{0,63})(?::([1-5]))?$/.exec(raw);
      if (!match) fail('personal payload');
      personal[spec.name] = { value: match[1], intensity: match[2] === undefined ? null : Number(match[2]) };
    }
  }
  return contextFromJSONChecked({ situational, personal });
}
