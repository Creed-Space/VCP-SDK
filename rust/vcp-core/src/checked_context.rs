//! Additive, structurally checked context profile. Legacy codecs remain unchanged.
//!
//! Normalization is semantic; never use re-encoded output in place of original
//! signed bytes. This local profile does not claim ratified protocol conformance.

use std::collections::BTreeMap;

use serde::Serialize;
use serde_json::Value;

use crate::error::{VcpError, VcpResult};

const MAX_SCALARS: usize = 8192;
// Private canonical vocabulary, in canonical wire order.
const SITUATIONAL: &[(&str, &str, &[&str])] = &[
    ("time", "⏰", &["☀️", "🌅", "🌆", "🌙"]),
    ("space", "📍", &["🏡", "🏢", "🏥", "🏫", "🚗"]),
    ("company", "👥", &["👔", "👤", "👥", "👨‍👩‍👧", "👶"]),
    ("culture", "🌍", &["🌐", "🎩", "📢", "🔇", "😎"]),
    ("occasion", "🎭", &["➖", "🎂", "💼", "😢", "🚨"]),
    ("environment", "🌡️", &["☀️", "🔇", "🔊", "🥵", "🥶"]),
    ("agency", "🔷", &["👑", "📋", "🔐", "🤝"]),
    ("constraints", "🔶", &["⏱️", "○", "⚖️", "💸"]),
    ("system_context", "📡", &["🔒", "🔴", "🟡", "🟢", "🧪"]),
    ("embodiment", "🧍", &["✋", "📦", "🚶", "🛑", "🪑"]),
    ("proximity", "↔️", &["🌐", "🏠", "👆", "👣", "🤏"]),
    ("relationship", "🪢", &[]),
    ("formality", "🎩", &["🎓", "🏛️", "💼", "😎"]),
];
const PERSONAL: &[(&str, &str)] = &[
    ("cognitive_state", "🧠"),
    ("emotional_tone", "💭"),
    ("energy_level", "🔋"),
    ("perceived_urgency", "⚡"),
    ("body_signals", "🩺"),
];

/// Personal state with unspecified intensity preserved explicitly.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct CheckedPersonalValue {
    pub value: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub intensity: Option<u8>,
}

/// A checked-only context. Public fields are revalidated on every checked encode.
/// There is deliberately no implicit conversion to or from legacy `FullContext`.
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize)]
pub struct CheckedContext {
    pub situational: BTreeMap<String, Vec<String>>,
    pub personal: BTreeMap<String, CheckedPersonalValue>,
}

fn invalid(message: &str) -> VcpError {
    VcpError::ParseError(message.to_owned())
}

fn forbidden(c: char) -> bool {
    matches!(c, '\u{0000}'..='\u{0020}' | '\u{007f}' | '\u{00a0}'
        | '\u{1680}' | '\u{2000}'..='\u{200a}' | '\u{2028}' | '\u{2029}'
        | '\u{202f}' | '\u{205f}' | '\u{3000}' | '\u{feff}')
}

fn payload(value: &str) -> VcpResult<()> {
    if value.is_empty() || value.chars().any(|c| forbidden(c) || c == '|' || c == '‖') {
        return Err(invalid("empty or forbidden context payload"));
    }
    Ok(())
}

fn bounded(wire: &str) -> VcpResult<()> {
    if wire.chars().count() > MAX_SCALARS {
        return Err(invalid("checked context exceeds 8192 Unicode scalars"));
    }
    Ok(())
}

// Longest alias match, retaining ZWJ sequences as single vocabulary tokens.
fn known_tokens(mut input: &str, vocabulary: &[&str]) -> Option<Vec<String>> {
    let mut result = Vec::new();
    while !input.is_empty() {
        let mut best: Option<(&str, &str)> = None;
        for &canonical in vocabulary {
            let bare = canonical.strip_suffix('\u{fe0f}');
            for alias in std::iter::once(canonical).chain(bare) {
                if input.starts_with(alias)
                    && best.map_or(true, |(matched, _)| alias.len() > matched.len())
                {
                    best = Some((alias, canonical));
                }
            }
        }
        let (matched, canonical) = best?;
        result.push(canonical.to_owned());
        input = &input[matched.len()..];
    }
    Some(result)
}

fn normalize_values(name: &str, values: &[String], vocabulary: &[&str]) -> VcpResult<Vec<String>> {
    for value in values {
        payload(value)?;
    }
    if values.is_empty() {
        return Ok(Vec::new());
    }
    if name == "relationship" {
        if values.len() != 1 {
            return Err(invalid("relationship requires exactly one compound value"));
        }
        let parts: Vec<_> = values[0].split(':').collect();
        if parts.len() != 2 || parts.iter().any(|part| part.is_empty()) {
            return Err(invalid("relationship requires nonempty tie:function"));
        }
        return Ok(values.to_vec());
    }
    if values.len() == 1 {
        return Ok(known_tokens(&values[0], vocabulary).unwrap_or_else(|| values.to_vec()));
    }
    let mut normalized = Vec::new();
    for value in values {
        let tokens = known_tokens(value, vocabulary)
            .ok_or_else(|| invalid("multiple values require recognized vocabulary tokens"))?;
        if tokens.len() != 1 {
            return Err(invalid("each array item must be exactly one vocabulary token"));
        }
        normalized.extend(tokens);
    }
    Ok(normalized)
}

fn validate_personal(state: &CheckedPersonalValue) -> VcpResult<()> {
    let bytes = state.value.as_bytes();
    if bytes.is_empty() || bytes.len() > 64 || !bytes[0].is_ascii_lowercase()
        || !bytes.iter().all(|b| b.is_ascii_lowercase() || *b == b'_')
        || state.intensity.is_some_and(|n| !(1..=5).contains(&n))
    {
        return Err(invalid("invalid personal category or intensity"));
    }
    Ok(())
}

fn match_marker<'a>(segment: &'a str, dimensions: &[(&str, &str)]) -> Option<(String, &'a str)> {
    let mut best: Option<(&str, &str)> = None;
    for &(name, marker) in dimensions {
        let alias = if name == "environment" || name == "proximity" {
            marker.strip_suffix('\u{fe0f}')
        } else {
            None
        };
        for candidate in std::iter::once(marker).chain(alias) {
            if segment.starts_with(candidate)
                && best.map_or(true, |(_, matched)| candidate.len() > matched.len())
            {
                best = Some((name, candidate));
            }
        }
    }
    best.map(|(name, marker)| (name.to_owned(), &segment[marker.len()..]))
}

impl CheckedContext {
    fn normalized(&self) -> VcpResult<Self> {
        let mut result = Self::default();
        for (name, values) in &self.situational {
            let (_, _, vocabulary) = SITUATIONAL.iter().find(|(known, _, _)| *known == name.as_str())
                .ok_or_else(|| invalid("unknown situational dimension"))?;
            let values = normalize_values(name, values, vocabulary)?;
            if !values.is_empty() {
                result.situational.insert(name.clone(), values);
            }
        }
        for (name, state) in &self.personal {
            if !PERSONAL.iter().any(|(known, _)| *known == name.as_str()) {
                return Err(invalid("unknown personal dimension"));
            }
            validate_personal(state)?;
            result.personal.insert(name.clone(), state.clone());
        }
        Ok(result)
    }

    fn canonical_wire(&self) -> String {
        let mut situational = Vec::new();
        for &(name, marker, _) in SITUATIONAL {
            if let Some(values) = self.situational.get(name) {
                situational.push(format!("{marker}{}", values.concat()));
            }
        }
        let mut personal = Vec::new();
        for &(name, marker) in PERSONAL {
            if let Some(state) = self.personal.get(name) {
                let suffix = state.intensity.map_or_else(String::new, |n| format!(":{n}"));
                personal.push(format!("{marker}{}{suffix}", state.value));
            }
        }
        let mut wire = situational.join("|");
        if !personal.is_empty() {
            wire.push('‖');
            wire.push_str(&personal.join("|"));
        }
        wire
    }

    /// Validate and encode a normalized local copy without mutating the caller.
    pub fn to_wire_checked(&self) -> VcpResult<String> {
        let wire = self.normalized()?.canonical_wire();
        bounded(&wire)?;
        Ok(wire)
    }

    /// Decode the checked wire profile, accepting arbitrary dimension order.
    pub fn from_wire_checked(wire: &str) -> VcpResult<Self> {
        bounded(wire)?;
        if wire.chars().any(forbidden) {
            return Err(invalid("forbidden character in context wire"));
        }
        let mut bands = wire.split('‖');
        let situational = bands.next().unwrap_or_default();
        let personal = bands.next();
        if bands.next().is_some() || personal == Some("") {
            return Err(invalid("invalid personal band separator"));
        }
        let mut result = Self::default();
        let dimensions: Vec<_> = SITUATIONAL.iter().map(|&(n, m, _)| (n, m)).collect();
        if !situational.is_empty() {
            for segment in situational.split('|') {
                let (name, value) = match_marker(segment, &dimensions)
                    .ok_or_else(|| invalid("unknown or wrong-band situational marker"))?;
                if result.situational.insert(name, vec![value.to_owned()]).is_some() {
                    return Err(invalid("repeated situational dimension"));
                }
            }
        }
        if let Some(personal) = personal {
            for segment in personal.split('|') {
                let (name, raw) = match_marker(segment, PERSONAL)
                    .ok_or_else(|| invalid("unknown or wrong-band personal marker"))?;
                let mut pieces = raw.split(':');
                let value = pieces.next().unwrap_or_default().to_owned();
                let intensity = match pieces.next() {
                    None => None,
                    Some("1") => Some(1), Some("2") => Some(2), Some("3") => Some(3),
                    Some("4") => Some(4), Some("5") => Some(5),
                    Some(_) => return Err(invalid("invalid personal intensity suffix")),
                };
                if pieces.next().is_some() {
                    return Err(invalid("extra personal intensity suffix"));
                }
                if result.personal.insert(name, CheckedPersonalValue { value, intensity }).is_some() {
                    return Err(invalid("repeated personal dimension"));
                }
            }
        }
        let result = result.normalized()?;
        bounded(&result.canonical_wire())?;
        Ok(result)
    }

    /// Ingest an already parsed JSON object, rejecting unknown keys and coercion.
    /// Duplicate raw JSON names cannot be recovered from `serde_json::Value`.
    pub fn from_json_checked(input: &Value) -> VcpResult<Self> {
        let object = input.as_object().ok_or_else(|| invalid("context must be an object"))?;
        if object.keys().any(|k| k != "situational" && k != "personal") {
            return Err(invalid("unknown context key"));
        }
        let mut result = Self::default();
        if let Some(band) = object.get("situational") {
            for (name, values) in band.as_object().ok_or_else(|| invalid("situational must be an object"))? {
                let values = values.as_array().ok_or_else(|| invalid("situational values must be arrays"))?;
                let values = values.iter().map(|value| value.as_str().map(str::to_owned)
                    .ok_or_else(|| invalid("situational values must be strings")))
                    .collect::<VcpResult<Vec<_>>>()?;
                result.situational.insert(name.clone(), values);
            }
        }
        if let Some(band) = object.get("personal") {
            for (name, state) in band.as_object().ok_or_else(|| invalid("personal must be an object"))? {
                let state = state.as_object().ok_or_else(|| invalid("personal state must be an object"))?;
                if state.keys().any(|k| k != "value" && k != "intensity") {
                    return Err(invalid("unknown personal state key"));
                }
                let value = state.get("value").and_then(Value::as_str)
                    .ok_or_else(|| invalid("personal value must be a string"))?.to_owned();
                let intensity = match state.get("intensity") {
                    None | Some(Value::Null) => None,
                    Some(Value::Number(number)) => {
                        let n = number.as_f64().ok_or_else(|| invalid("invalid intensity number"))?;
                        if !(1.0..=5.0).contains(&n) || n.fract() != 0.0 {
                            return Err(invalid("intensity must be integral and within 1..5"));
                        }
                        Some(n as u8)
                    }
                    Some(_) => return Err(invalid("intensity must be a number or null")),
                };
                result.personal.insert(name.clone(), CheckedPersonalValue { value, intensity });
            }
        }
        let result = result.normalized()?;
        bounded(&result.canonical_wire())?;
        Ok(result)
    }
}
