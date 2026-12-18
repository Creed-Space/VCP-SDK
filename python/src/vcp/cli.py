"""Command line entry point for VCP runtime diagnostics."""

from __future__ import annotations

import argparse
import json
from collections.abc import Sequence

from .agent import runtime_identity
from .decision_verifier import VCPDecisionVerifier


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="vcp")
    commands = parser.add_subparsers(dest="command", required=True)
    doctor = commands.add_parser("doctor", help="diagnose VCP runtime identity")
    doctor.add_argument("--json", action="store_true", dest="as_json")

    verify = commands.add_parser(
        "verify-decision",
        help="run batched Gemini Decision 2 semantic VCP audit (uses GEMINI_API_KEY or OPENROUTER_API_KEY)",
    )
    verify.add_argument("--content", required=True, help="Untrusted content or action to audit")
    verify.add_argument("--vcp-context", default="", help="Declared VCP token, CSM-1 code, or context")
    verify.add_argument(
        "--clause",
        action="append",
        default=[],
        help="Constitutional clause as id=description (repeatable)",
    )
    verify.add_argument("--threshold", type=float, default=0.50)

    args = parser.parse_args(argv)

    if args.command == "verify-decision":
        clauses: dict[str, str] = {}
        for item in args.clause:
            if "=" not in item:
                parser.error(f"--clause must be id=description, got {item!r}")
            cid, desc = item.split("=", 1)
            clauses[cid.strip()] = desc.strip()
        verifier = VCPDecisionVerifier(violation_threshold=args.threshold)
        report = verifier.verify(args.content, vcp_context=args.vcp_context, clauses=clauses)
        print(
            json.dumps(
                {
                    "verified": report.verified,
                    "recommended_action": report.recommended_action,
                    "vcp_scores": report.vcp_scores,
                    "clause_scores": report.clause_scores,
                    "violated_clauses": list(report.violated_clauses),
                    "provider": report.provider,
                    "model": report.model,
                    "input_tokens": report.input_tokens,
                    "fail_closed_error": report.fail_closed_error,
                    "error": report.error,
                },
                indent=2,
                sort_keys=True,
            )
        )
        return 0 if report.verified else 1

    identity = runtime_identity()
    payload = identity.model_dump(mode="json")
    if args.as_json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        print(f"distribution: {identity.distribution} {identity.version}")
        print(f"implementation: {identity.implementation}")
        print(f"module: {identity.module_path}")
        print(f"profiles: {', '.join(identity.supported_profiles)}")
        print(f"schema: {identity.schema_digest}")
        print(
            "discovered distributions: "
            + (", ".join(identity.discovered_distributions) or "source tree only")
        )
        print(f"collision: {'yes' if identity.collision else 'no'}")
        for transition in identity.safe_next:
            print(f"safe next: {transition}")
    return 2 if identity.collision else 0
