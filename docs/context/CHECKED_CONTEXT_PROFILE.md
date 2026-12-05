# Checked context profile, additive source contract

Authority: Nell explicitly approved "Strict checked APIs; preserve legacy APIs" on 2026-10-27. Publication, ratification and activation holds remain. Root selected the following bounded structural profile after Astra source advice. This is a local API profile, with explicit narrowing choices, not a claim of complete wrapper-schema conformance, negotiated VEP capability or a ratified new protocol.

## Entry points and legacy boundary
Python new adaptation/checked_context.py: encode_context_checked(VCPContext)->str, decode_context_checked(str)->VCPContext, context_from_json_checked(parsed object)->VCPContext, exported additively from adaptation/__init__.py. TypeScript new extensions/checked-context.ts: encodeContextChecked(VCPContext)->string, decodeContextChecked(string)->VCPContext, contextFromJSONChecked(unknown)->VCPContext, exported additively from src/index.ts. Rust new checked_context.rs: public CheckedContext and CheckedPersonalValue{value:String,intensity:Option<u8>}; BTreeMap<String,Vec<String>> situational and BTreeMap<String,CheckedPersonalValue> personal; to_wire_checked(&self)->VcpResult<String>, from_wire_checked(&str)->VcpResult<Self>, from_json_checked(&serde_json::Value)->VcpResult<Self>, pub mod/export additively in lib.rs. Rust derives Serialize for the nested JSON shape, omitting None intensity. No implicit conversion to legacy FullContext.

Use ValueError, thrown Error and existing VcpError::ParseError. No runtime imports/CLI changes, legacy migrations, changed legacy function bodies, existing test edits, dependency or lock changes, generated dist, package publication or signed-byte rewriting. Production new modules may import current context types, but use private immutable canonical vocabulary data listed below rather than a mutable shared legacy table. Do not import/read refused SDK orchestrator/revocation files.

## Common structure
13 situational and5personal names/markers and order are given by the canonical vocabulary table below. Only environment 🌡️ and proximity ↔️ dimension markers accept their bare VS16 alias. Match longest marker first. Decode any dimension order; encode canonical order. Empty wire "" is empty context; personal-only starts with ‖. At most one ‖, with nonempty personal band if present. Reject empty | segments, marker-only payloads, unknown/wrong-band markers, and repeated dimensions including aliases. Do not strip/trim/coerce inputs or skip invalid members.

## Values, round trips and profile choices
Situational values are nonempty scalar strings. Literal | and ‖ in values are rejected on every checked encode/object-ingestion boundary. Marker characters inside values remain valid (e.g. 👥👥 and 🌍🎩). One opaque unknown payload is allowed per dimension. A fully recognized concatenated vocabulary sequence is split using the same private longest-alias-match algorithm in all languages, with known bare VS16 aliases normalized to canonical tokens and ZWJ sequences intact. Multiple input array items must each be exactly one recognized vocabulary token; no opaque multi-item concatenation. Revalidate mutable context content at checked encode and normalize into a new local copy, never mutate caller input. This is semantic token normalization, not byte-preserving decode/re-encode; original signed wire bytes stay untouched.

Empty situational arrays are removed first, including relationship: []. For every remaining relationship entry, the profile is deliberately narrower than schema shorthand: exactly one array item, exactly one colon, nonempty tie and function, open vocabulary (family:caregiving accepted; family, :social, family:, a:b:c rejected). No contested closed vocabulary is ratified.

Personal categorical values use ASCII [a-z][a-z_]{0,63}. Wire optional intensity is exactly :[1-5]; all other colons/suffixes reject, including +4,04,6,Unicode digits and whitespace. Parsed-object intensity omitted/null means unspecified and emits no suffix; mathematically integral JSON numbers1..5 only; booleans/nonintegral numbers/strings reject. Normalize an accepted numeric1.0 to integer1. Parsed JavaScript objects cannot distinguish JSON1 from1.0, so no lexical integer-token claim is made. Preserve unspecified intensity, especially Rust. Legacy arbitrary personal values/extended qualifiers remain legacy-only.

## Parsed-object ingestion
Only {situational?:{known_name:string[]},personal?:{known_name:{value:string,intensity?:integral-number|null}}}. Missing bands are empty; null/array/nonobject bands reject. Reject unknown keys at all levels, scalar tags, non-string elements, extra personal fields and coercible objects. Empty situational arrays mean absence. Copy accepted arrays/maps. These APIs consume parsed objects, so discarded duplicate raw-JSON member names cannot be detected; duplicate-aware raw-text parsing is a separate concern. JS requires ordinary own-data records (Object.prototype or null prototype), no accessors/coercion; hostile Proxy traps are outside an in-process API guarantee.

## Explicit checked-only lexical/size bound
8192Unicode scalar values maximum on input wire and canonical encoded output. Every checked decoder and parsed-object ingestion API must validate that its normalized result can be canonically encoded within this bound before returning; alias expansion cannot create a success that checked encode would reject. The limit is supported by schema maxLength8192 and existing Rust MAX_CONTEXT_WIRE_CHARS. Python/TS reject lone surrogates; JS count code points, not UTF16 length. No Unicode normalization. Reject C0(U+0000..001F), DEL(U+007F), and this explicit ECMAScript whitespace set in all wire/payload values: U+0020,00A0,1680,2000..200A,2028,2029,202F,205F,3000,FEFF. This avoids host-Unicode isspace differences and follows the schema's wire lexical intent. Empty context is a documented profile convenience. No ingress-memory, CPU, cumulative resource, network or host-admission guarantee is implied.

## Shared golden comparison
The golden normalized field is a test-only semantic projection, not a production serializer: always include both bands, omit empty situational dimensions, omit unspecified personal intensity, preserve all remaining values. Existing legacy JSON serializers remain unchanged; byte-identical JSON output across languages is not promised. Tests project the returned context without requiring a new production serialization API.

## Tests and ownership
Root owns docs/context/CHECKED_CONTEXT_PROFILE.md and testdata/checked_context_profile.json, using this contract and testdata/checked_context_profile.json. Each language owns one new module, one new test file and additive index exports only. Existing legacy tests/source definitions remain byte-identical. New tests consume the shared root testdata JSON (relative to repo root, no temporary host paths), using existing pytest/Vitest/Rust test setup. Pin successful empty/situational/personal/all18 cases, aliases/duplicate aliases, known-multitag/ZWJ/opaque semantics, malformed structure, nested shape/unknown keys, personal numeric suffix/intensity, relationship profile, ownership/mutation and8192/8193astral boundaries. Lone surrogates are Python/TS-only direct test literals, not shared JSON that Rust cannot parse. No tests/imports/compiler/typecheck/build may run under current source-only containment boundary. Root native syntax/source-diff/preservation checks are separate from runtime proof.

## Canonical vocabulary

The tables are private implementation constants; mutable legacy tables do not redefine this profile. Personal values follow the ASCII category rule above, rather than a closed vocabulary.

| Situational order | Name | Marker | Known tokens |
|---|---|---|---|
| 1 | time | ⏰ | ☀️, 🌅, 🌆, 🌙 |
| 2 | space | 📍 | 🏡, 🏢, 🏥, 🏫, 🚗 |
| 3 | company | 👥 | 👔, 👤, 👥, 👨‍👩‍👧, 👶 |
| 4 | culture | 🌍 | 🌐, 🎩, 📢, 🔇, 😎 |
| 5 | occasion | 🎭 | ➖, 🎂, 💼, 😢, 🚨 |
| 6 | environment | 🌡️ | ☀️, 🔇, 🔊, 🥵, 🥶 |
| 7 | agency | 🔷 | 👑, 📋, 🔐, 🤝 |
| 8 | constraints | 🔶 | ⏱️, ○, ⚖️, 💸 |
| 9 | system_context | 📡 | 🔒, 🔴, 🟡, 🟢, 🧪 |
| 10 | embodiment | 🧍 | ✋, 📦, 🚶, 🛑, 🪑 |
| 11 | proximity | ↔️ | 🌐, 🏠, 👆, 👣, 🤏 |
| 12 | relationship | 🪢 | open tie:function |
| 13 | formality | 🎩 | 🎓, 🏛️, 💼, 😎 |

| Personal order | Name | Marker |
|---|---|---|
| 1 | cognitive_state | 🧠 |
| 2 | emotional_tone | 💭 |
| 3 | energy_level | 🔋 |
| 4 | perceived_urgency | ⚡ |
| 5 | body_signals | 🩺 |
