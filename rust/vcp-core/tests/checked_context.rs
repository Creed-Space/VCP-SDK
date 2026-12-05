//! Source-prepared tests for the additive checked profile. Run only when the
//! source-only containment boundary is explicitly released.
use serde_json::{json, Value};
use vcp_core::{CheckedContext, CheckedPersonalValue, VcpError};

fn goldens() -> Value {
    serde_json::from_str(include_str!(concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/../../testdata/checked_context_profile.json"
    )))
    .unwrap()
}

fn projection(context: &CheckedContext) -> Value {
    // Both bands are intentional in this test-only semantic projection.
    serde_json::to_value(context).unwrap()
}

#[test]
fn shared_valid_objects_and_wires() {
    let data = goldens();
    for case in data["valid"].as_array().unwrap() {
        let context = CheckedContext::from_json_checked(&case["input"]).unwrap();
        assert_eq!(projection(&context), case["normalized"], "{}", case["id"]);
        let wire = case["wire"].as_str().unwrap();
        assert_eq!(context.to_wire_checked().unwrap(), wire, "{}", case["id"]);
        let decoded = CheckedContext::from_wire_checked(wire).unwrap();
        assert_eq!(projection(&decoded), case["normalized"], "{}", case["id"]);
    }
    for case in data["valid_wire"].as_array().unwrap() {
        let context = CheckedContext::from_wire_checked(case["wire"].as_str().unwrap()).unwrap();
        assert_eq!(projection(&context), case["normalized"], "{}", case["id"]);
        assert_eq!(context.to_wire_checked().unwrap(), case["canonical_wire"].as_str().unwrap());
    }
}

#[test]
fn shared_invalid_inputs_and_alias_expansion() {
    let data = goldens();
    for wire in data["invalid_wire"].as_array().unwrap() {
        assert!(matches!(CheckedContext::from_wire_checked(wire.as_str().unwrap()),
            Err(VcpError::ParseError(_))), "{wire}");
    }
    for object in data["invalid_objects"].as_array().unwrap() {
        assert!(matches!(CheckedContext::from_json_checked(object),
            Err(VcpError::ParseError(_))), "{object}");
    }
    for case in data["generated_boundary_cases"].as_array().unwrap() {
        let wire = format!("{}{}", case["wire_prefix"].as_str().unwrap(),
            case["repeated_input_token"].as_str().unwrap().repeat(case["repeat"].as_u64().unwrap() as usize));
        assert!(CheckedContext::from_wire_checked(&wire).is_err());
        let object = json!({"situational": {"time": [
            case["repeated_input_token"].as_str().unwrap().repeat(case["repeat"].as_u64().unwrap() as usize)
        ]}});
        assert!(CheckedContext::from_json_checked(&object).is_err());
    }
}

#[test]
fn scalar_boundary_is_enforced_on_all_entry_points() {
    for (count, accepted) in [(8191, true), (8192, false)] {
        let value = "🦊".repeat(count);
        let wire = format!("📍{value}");
        let object = json!({"situational": {"space": [value]}});
        assert_eq!(CheckedContext::from_wire_checked(&wire).is_ok(), accepted);
        assert_eq!(CheckedContext::from_json_checked(&object).is_ok(), accepted);
        let mut context = CheckedContext::default();
        context.situational.insert("space".into(), vec!["🦊".repeat(count)]);
        assert_eq!(context.to_wire_checked().is_ok(), accepted);
    }
}

#[test]
fn checked_encode_revalidates_public_fields_without_mutation() {
    let input = json!({"situational": {"time": ["☀"], "relationship": []},
        "personal": {"cognitive_state": {"value": "focused"}}});
    let mut context = CheckedContext::from_json_checked(&input).unwrap();
    assert_eq!(input["situational"]["time"][0], "☀");
    assert!(!context.situational.contains_key("relationship"));
    context.situational.insert("time".into(), vec!["☀".into()]);
    let before = context.clone();
    assert_eq!(context.to_wire_checked().unwrap(), "⏰☀️‖🧠focused");
    assert_eq!(context, before);
    context.situational.get_mut("time").unwrap().push("opaque".into());
    assert!(context.to_wire_checked().is_err());
    context.situational.clear();
    context.personal.get_mut("cognitive_state").unwrap().intensity = Some(0);
    assert!(context.to_wire_checked().is_err());
    context.personal.insert("unknown".into(), CheckedPersonalValue {
        value: "focused".into(), intensity: None,
    });
    assert!(context.to_wire_checked().is_err());
}

#[test]
fn lexical_rules_and_private_vocabulary_normalization() {
    for scalar in ['\u{0000}', '\u{001f}', '\u{0020}', '\u{007f}', '\u{00a0}',
        '\u{1680}', '\u{2000}', '\u{200a}', '\u{2028}', '\u{2029}', '\u{202f}',
        '\u{205f}', '\u{3000}', '\u{feff}'] {
        let value = format!("x{scalar}y");
        assert!(CheckedContext::from_wire_checked(&format!("📍{value}")).is_err());
        assert!(CheckedContext::from_json_checked(&json!({"situational": {"space": [value]}})).is_err());
    }
    let context = CheckedContext::from_json_checked(&json!({"situational": {
        "constraints": ["⚖", "⏱"], "formality": ["🏛"], "time": ["☀🌙"]
    }})).unwrap();
    assert_eq!(context.to_wire_checked().unwrap(), "⏰☀️🌙|🔶⚖️⏱️|🎩🏛️");
    for object in [
        json!({"situational": {"time": ["🌅🌙", "🌅"]}}),
        json!({"personal": {"cognitive_state": {"value": "a".repeat(65)}}}),
        json!({"personal": {"cognitive_state": {"value": "_focused"}}}),
    ] {
        assert!(CheckedContext::from_json_checked(&object).is_err());
    }
    let max_category = json!({"personal": {"cognitive_state": {"value": "a".repeat(64)}}});
    assert!(CheckedContext::from_json_checked(&max_category).is_ok());
    assert!(CheckedContext::from_wire_checked("‖🧠focused:1|🧠calm:2").is_err());
}
