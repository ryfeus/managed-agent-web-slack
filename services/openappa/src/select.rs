use crate::RuntimeError;
use appa_engine::value::ToolName;
use appa_policy::Config;
use serde::Deserialize;
use serde_json::{Map, Value, json};
use std::io::Read;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    version: u32,
    policy: String,
    tool_name: String,
    arguments: Map<String, Value>,
    candidates: Vec<String>,
}

fn grants(mut request: Request) -> Result<Vec<String>, RuntimeError> {
    let name = &request.tool_name;
    if request.version != 1
        || !crate::valid_tool_name(name)
        || request.arguments.contains_key("_as")
        || !(1..=2).contains(&request.candidates.len())
        || request.candidates.windows(2).any(|pair| pair[0] == pair[1])
        || request
            .candidates
            .iter()
            .any(|c| !matches!(c.as_str(), "member" | "service"))
    {
        return Err(RuntimeError::InvalidRequest);
    }
    let mut document: toml::Value =
        toml::from_str(&request.policy).map_err(|_| RuntimeError::InvalidPolicy)?;
    crate::take_host_config(&mut document)?;
    let policy = document
        .get("policy")
        .and_then(toml::Value::as_table)
        .ok_or(RuntimeError::InvalidPolicy)?;
    let sources = appa_runtime::config::source_registrations_of(&document)
        .map_err(|_| RuntimeError::InvalidPolicy)?;
    let config = Config::from_toml_str_routed(
        &toml::to_string(policy).map_err(|_| RuntimeError::InvalidPolicy)?,
        Default::default(),
        sources,
    )
    .map_err(|_| RuntimeError::InvalidPolicy)?;
    let engine = config.engine();
    let tool = ToolName::new(format!("host/cma-custom/{name}"));
    let mut granted = Vec::new();
    for kind in request.candidates {
        request.arguments.insert("_as".into(), json!(kind));
        let bytes =
            serde_json::to_vec(&request.arguments).map_err(|_| RuntimeError::InvalidRequest)?;
        if let Ok(call) = engine.resolve_call(tool.clone(), &bytes)
            && engine
                .registry()
                .declaration(&call)
                .is_some_and(|d| d.name().as_str() != "*")
        {
            granted.push(kind);
        }
    }
    Ok(granted)
}

fn select(input: impl Read) -> Result<Vec<String>, RuntimeError> {
    const MAX_REQUEST: usize = 2 * 1024 * 1024;
    let mut bytes = Vec::new();
    let size = input
        .take(MAX_REQUEST as u64 + 1)
        .read_to_end(&mut bytes)
        .map_err(|_| RuntimeError::InvalidRequest)?;
    if size > MAX_REQUEST {
        return Err(RuntimeError::InvalidRequest);
    }
    grants(serde_json::from_slice(&bytes).map_err(|_| RuntimeError::InvalidRequest)?)
}

pub(super) fn response(input: impl Read) -> Value {
    match select(input) {
        Ok(granted) => json!({"version": 1, "granted": granted}),
        Err(error) => json!({"version": 1, "error": error}),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const ACME: &str = include_str!("../../../examples/acme-customer-doc/appa.toml");
    const ROUTED: &str = include_str!("../tests/grant-routing.toml");

    fn append(policy: &str, sheet: &str) -> Value {
        json!({"version": 1, "policy": policy, "tool_name": "googlesheets_append_rows",
               "arguments": {"spreadsheet_id": sheet, "range": "Summary!A:B", "rows": [["x", "y"]]},
               "candidates": ["member", "service"]})
    }

    fn run(input: &Value) -> Value {
        response(input.to_string().as_bytes())
    }

    #[test]
    fn resolves_only_explicit_matching_contracts() {
        for (policy, sheet, expected) in [
            (ROUTED, "customer-status", json!(["member"])),
            (ROUTED, "ops-internal", json!(["service"])),
            (ROUTED, "unknown", json!([])),
        ] {
            assert_eq!(
                run(&append(policy, sheet)),
                json!({"version": 1, "granted": expected})
            );
        }
        let mut write = append(ROUTED, "customer-status");
        write["arguments"]["rows"] = json!([["x", "y", "z"]]);
        assert_eq!(run(&write)["granted"], json!([]));
        let mut read = append(ACME, "");
        read["tool_name"] = json!("googledocs_get_document");
        read["arguments"] = json!({"document_id": "acme-rollout-doc"});
        assert_eq!(run(&read)["granted"], json!(["member"]));
    }

    #[test]
    fn preserves_candidate_order_and_scope() {
        let policy = ROUTED.replace("ops-internal", "customer-status");
        let mut input = append(&policy, "customer-status");
        for candidates in [json!(["service", "member"]), json!(["member"])] {
            input["candidates"] = candidates.clone();
            assert_eq!(run(&input)["granted"], candidates);
        }
    }

    #[test]
    fn rejects_malformed_or_forged_requests() {
        for (field, value) in [
            ("version", json!(7)),
            ("extra", json!(true)),
            ("tool_name", json!("bad/name")),
            ("tool_name", json!("")),
            ("tool_name", json!("x".repeat(65))),
            ("arguments", json!([])),
            ("arguments", json!({"_as": null})),
            ("candidates", json!([])),
            ("candidates", json!(["unknown"])),
            ("candidates", json!(["member", "member"])),
        ] {
            let mut input = append(ROUTED, "customer-status");
            input[field] = value;
            assert_eq!(
                run(&input),
                json!({"version": 1, "error": "invalid_request"})
            );
        }
    }

    #[test]
    fn compiles_provider_selectors_from_declarations_alone() {
        let policy = format!("{ROUTED}\n[policy.audience]\nself = ['github:viewer']\n");
        assert_eq!(
            run(&append(&policy, "customer-status"))["error"],
            "invalid_policy"
        );
        let bound = policy
            + "[externals.audience.github]\nselectors = [{template='viewer', feeds='self'}]\nurl='https://unused.invalid'\n";
        assert_eq!(
            run(&append(&bound, "customer-status"))["granted"],
            json!(["member"])
        );
    }
}
