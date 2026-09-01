#!/usr/bin/env python3
"""Create and validate the Maivrix relay candidate release contract.

The workflow validator is deliberately dependency-free so it can run before a
candidate image is published.  The manifest creator binds the published digest
to the exact source tree, workflow blob, lockfiles, Dockerfile, and migration
inventory used by the build.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any


EXPECTED_REPOSITORY = "maivrix/buzz"
EXPECTED_IMAGE_REPOSITORY = "ghcr.io/maivrix/buzz-relay-staging"
EXPECTED_WORKFLOW_PATH = ".github/workflows/maivrix-relay-candidate.yml"
PREDICATE_TYPE = "https://maivrix.com/attestations/buzz-relay-candidate/v1"
COMPATIBILITY_REPOSITORY = "block/buzz"
COMPATIBILITY_TAG = "desktop-v0.5.20"
COMPATIBILITY_SHA = "95154bee4034ca7a40b33095c2ddbde8c9aa1614"
COMPATIBILITY_SCRIPT = "scripts/run-desktop-release-smoke.sh"

SHA_PATTERN = re.compile(r"^[0-9a-f]{40}$")
DIGEST_PATTERN = re.compile(r"^sha256:[0-9a-f]{64}$")
TAG_PATTERN = re.compile(
    r"^candidate-run-[1-9][0-9]*-attempt-[1-9][0-9]*-sha-[0-9a-f]{40}$"
)
ACTION_PIN_PATTERN = re.compile(r"^[^\s@]+@([0-9a-f]{40})(?:\s+#.*)?$")

REQUIRED_ACTIONS = {
    "actions/checkout": "df4cb1c069e1874edd31b4311f1884172cec0e10",
    "docker/setup-buildx-action": "d7f5e7f509e45cec5c76c4d5afdd7de93d0b3df5",
    "docker/login-action": "650006c6eb7dba73a995cc03b0b2d7f5ca915bee",
    "docker/build-push-action": "f9f3042f7e2789586610d6e8b85c8f03e5195baf",
    "actions/attest-build-provenance": "0f67c3f4856b2e3261c31976d6725780e5e4c373",
    "actions/attest": "1e69f48acb82d1966a394da916b4c1698aa569d6",
    "actions/upload-artifact": "043fb46d1a93c77aae656e7c1c64a875d1fc6a0a",
}

REQUIRED_WORKFLOW_SNIPPETS = (
    "workflow_dispatch:",
    '$REPOSITORY" != "maivrix/buzz"',
    '$DISPATCH_REF" != "refs/heads/main"',
    '$REF_PROTECTED" != "true"',
    "CURRENT_MAIN_SHA",
    "github.workflow_sha",
    "git rev-parse \"${WORKFLOW_SHA}:${WORKFLOW_PATH}\"",
    "candidate-run-${GITHUB_RUN_ID}-attempt-${GITHUB_RUN_ATTEMPT}-sha-${source_sha}",
    "ghcr.io/maivrix/buzz-relay-staging",
    "platforms: linux/amd64",
    "target: runtime",
    "BUZZ_SOURCE_SHA=${{ needs.gate.outputs.source_sha }}",
    "BUZZ_BUILD_ID=github-actions:${{ github.run_id }}:${{ github.run_attempt }}",
    "BUZZ_BUILD_URL=https://github.com/${{ github.repository }}/actions/runs/${{ github.run_id }}/attempts/${{ github.run_attempt }}",
    "subject-digest: ${{ steps.build.outputs.digest }}",
    f"predicate-type: {PREDICATE_TYPE}",
    "push-to-registry: true",
    "UPSTREAM_DESKTOP_SHA: 95154bee4034ca7a40b33095c2ddbde8c9aa1614",
    "UPSTREAM_DESKTOP_TAG: desktop-v0.5.20",
    "BUZZ_E2E_RELAY_BIN",
    "password: ${{ github.token }}",
    "id-token: write",
    "attestations: write",
    "packages: write",
    "persist-credentials: false",
)


class ContractError(ValueError):
    """Raised when a candidate or workflow violates the release contract."""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _git(repo_root: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(repo_root), *args],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    return completed.stdout.strip()


def _git_bytes(repo_root: Path, *args: str) -> bytes:
    return subprocess.run(
        ["git", "-C", str(repo_root), *args],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    ).stdout


def workflow_contract_errors(text: str) -> list[str]:
    """Return every static workflow contract violation in *text*."""

    errors: list[str] = []

    for snippet in REQUIRED_WORKFLOW_SNIPPETS:
        if snippet not in text:
            errors.append(f"missing required workflow contract: {snippet}")

    # Publication is intentionally manual.  These checks are scoped to trigger
    # indentation so comments and step names cannot accidentally satisfy them.
    trigger_match = re.search(
        r"(?ms)^on:\s*\n(?P<body>.*?)(?=^[A-Za-z_][A-Za-z0-9_-]*:)",
        text,
    )
    if trigger_match is None:
        errors.append("workflow must declare a top-level on block")
    else:
        trigger_body = trigger_match.group("body")
        if not re.fullmatch(r"\s*workflow_dispatch:\s*", trigger_body):
            errors.append("workflow trigger must contain only workflow_dispatch")

    uses_values = re.findall(r"(?m)^\s*-?\s*uses:\s*([^\n]+?)\s*$", text)
    seen_actions: dict[str, str] = {}
    for uses_value in uses_values:
        uses_value = uses_value.strip()
        if uses_value.startswith("./"):
            continue
        pin_match = ACTION_PIN_PATTERN.fullmatch(uses_value)
        if pin_match is None:
            errors.append(f"action is not pinned to a full commit SHA: {uses_value}")
            continue
        action_name = uses_value.split("@", 1)[0]
        seen_actions[action_name] = pin_match.group(1)

    for action_name, expected_pin in REQUIRED_ACTIONS.items():
        actual_pin = seen_actions.get(action_name)
        if actual_pin is None:
            errors.append(f"required pinned action is missing: {action_name}")
        elif actual_pin != expected_pin:
            errors.append(
                f"unexpected pin for {action_name}: {actual_pin} (expected {expected_pin})"
            )

    if re.search(r"\$\{\{\s*secrets\.", text, flags=re.IGNORECASE):
        errors.append("workflow may not read repository or environment secrets")
    if re.search(r"(?m)^\s*environment\s*:", text):
        errors.append("candidate workflow may not target a GitHub deployment environment")
    if re.search(r"(?i)\b(?:HETZNER|CLOUDFLARE_API|R2_ACCESS|DATABASE_URL|SSH_PRIVATE)\b", text):
        errors.append("candidate workflow references a production credential surface")

    mutable_tag_patterns = (
        r"(?i)(?:IMAGE_TAG|tags?)\s*:\s*(?:latest|main|stable|production|prod)\b",
        r"(?i)(?:image_tag|tag)=['\"]?(?:latest|main|stable|production|prod)\b",
        r"(?i)ghcr\.io/maivrix/buzz-relay-staging:(?:latest|main|stable|production|prod)\b",
    )
    if any(re.search(pattern, text) for pattern in mutable_tag_patterns):
        errors.append("candidate workflow contains a mutable image tag")

    forbidden_commands = (
        r"(?m)^\s*(?:ssh|scp|rsync|kubectl|wrangler)\b",
        r"(?m)^\s*docker\s+compose\b",
    )
    if any(re.search(pattern, text) for pattern in forbidden_commands):
        errors.append("candidate workflow contains a deployment command")

    return errors


def validate_workflow(path: Path) -> None:
    errors = workflow_contract_errors(path.read_text(encoding="utf-8"))
    if errors:
        raise ContractError("\n".join(f"- {error}" for error in errors))


def _require_sha(value: str, label: str) -> str:
    normalized = value.lower()
    if not SHA_PATTERN.fullmatch(normalized):
        raise ContractError(f"{label} must be an exact 40-character hexadecimal SHA")
    return normalized


def _require_positive_integer(value: int, label: str) -> int:
    if value < 1:
        raise ContractError(f"{label} must be a positive integer")
    return value


def _tree_inventory(repo_root: Path) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    input_paths = (Path("Cargo.lock"), Path("pnpm-lock.yaml"), Path("Dockerfile"))
    inputs: list[dict[str, str]] = []
    for relative_path in input_paths:
        absolute_path = repo_root / relative_path
        if not absolute_path.is_file():
            raise ContractError(f"required build input is missing: {relative_path.as_posix()}")
        inputs.append(
            {"path": relative_path.as_posix(), "sha256": _sha256(absolute_path)}
        )

    migrations: list[dict[str, str]] = []
    for absolute_path in sorted((repo_root / "migrations").glob("*.sql")):
        migrations.append(
            {
                "filename": absolute_path.name,
                "path": absolute_path.relative_to(repo_root).as_posix(),
                "sha256": _sha256(absolute_path),
            }
        )
    if not migrations:
        raise ContractError("migration inventory must contain at least one SQL migration")

    return inputs, migrations


def create_candidate(
    *,
    repo_root: Path,
    repository: str,
    source_sha: str,
    workflow_sha: str,
    workflow_ref: str,
    image_repository: str,
    image_tag: str,
    image_digest: str,
    run_id: int,
    run_attempt: int,
    run_url: str,
    compatibility_status: str,
    compatibility_source_sha: str,
) -> dict[str, Any]:
    """Create a deterministic candidate predicate for the checked-out tree."""

    source_sha = _require_sha(source_sha, "source SHA")
    workflow_sha = _require_sha(workflow_sha, "workflow SHA")
    _require_positive_integer(run_id, "run ID")
    _require_positive_integer(run_attempt, "run attempt")

    if repository != EXPECTED_REPOSITORY:
        raise ContractError(f"repository must be {EXPECTED_REPOSITORY}")
    if image_repository != EXPECTED_IMAGE_REPOSITORY:
        raise ContractError(f"image repository must be {EXPECTED_IMAGE_REPOSITORY}")
    if source_sha != workflow_sha:
        raise ContractError("workflow commit must equal the candidate source commit")
    if _git(repo_root, "rev-parse", "HEAD").lower() != source_sha:
        raise ContractError("checked-out HEAD does not equal the candidate source SHA")
    if subprocess.run(
        ["git", "-C", str(repo_root), "diff", "--quiet", "HEAD", "--"],
        check=False,
    ).returncode != 0:
        raise ContractError("tracked source files changed after the bound checkout")
    if not DIGEST_PATTERN.fullmatch(image_digest):
        raise ContractError("image digest must be an immutable sha256 digest")
    if not TAG_PATTERN.fullmatch(image_tag):
        raise ContractError("image tag does not satisfy the immutable run tag contract")

    expected_tag = (
        f"candidate-run-{run_id}-attempt-{run_attempt}-sha-{source_sha}"
    )
    if image_tag != expected_tag:
        raise ContractError("image tag is not bound to this run, attempt, and source SHA")

    expected_run_url = (
        f"https://github.com/{repository}/actions/runs/{run_id}/attempts/{run_attempt}"
    )
    if run_url != expected_run_url:
        raise ContractError("CI run URL is not bound to this repository/run/attempt")

    expected_workflow_ref = f"{repository}/{EXPECTED_WORKFLOW_PATH}@refs/heads/main"
    if workflow_ref != expected_workflow_ref:
        raise ContractError("workflow ref must identify the reviewed workflow on main")
    compatibility_source_sha = _require_sha(
        compatibility_source_sha, "compatibility source SHA"
    )
    if compatibility_status != "passed":
        raise ContractError("candidate evidence requires a passed compatibility gate")
    if compatibility_source_sha != COMPATIBILITY_SHA:
        raise ContractError(
            f"compatibility source must be {COMPATIBILITY_TAG} at {COMPATIBILITY_SHA}"
        )

    workflow_path = repo_root / EXPECTED_WORKFLOW_PATH
    if not workflow_path.is_file():
        raise ContractError(f"workflow is missing: {EXPECTED_WORKFLOW_PATH}")
    workflow_blob_oid = _git(
        repo_root, "rev-parse", f"{workflow_sha}:{EXPECTED_WORKFLOW_PATH}"
    ).lower()
    if not SHA_PATTERN.fullmatch(workflow_blob_oid):
        raise ContractError("workflow git blob identity is not a 40-character object ID")
    workflow_sha256 = _sha256(workflow_path)
    committed_workflow_sha256 = hashlib.sha256(
        _git_bytes(repo_root, "show", f"{workflow_sha}:{EXPECTED_WORKFLOW_PATH}")
    ).hexdigest()
    if workflow_sha256 != committed_workflow_sha256:
        raise ContractError("workflow file bytes do not match the bound workflow blob")

    inputs, migrations = _tree_inventory(repo_root)
    build_id = f"github-actions:{run_id}:{run_attempt}"

    return {
        "schema": "maivrix-buzz-relay-candidate/v1",
        "candidate_id": f"run-{run_id}-attempt-{run_attempt}-sha-{source_sha}",
        "repository": repository,
        "source": {"ref": "refs/heads/main", "sha": source_sha},
        "workflow": {
            "path": EXPECTED_WORKFLOW_PATH,
            "ref": workflow_ref,
            "commit_sha": workflow_sha,
            "git_blob_oid": workflow_blob_oid,
            "sha256": workflow_sha256,
        },
        "image": {
            "repository": image_repository,
            "tag": image_tag,
            "ref": f"{image_repository}:{image_tag}",
            "digest": image_digest,
            "digest_ref": f"{image_repository}@{image_digest}",
            "platforms": ["linux/amd64"],
        },
        "build": {
            "target": "runtime",
            "arguments": {
                "BUZZ_SOURCE_SHA": source_sha,
                "BUZZ_BUILD_ID": build_id,
                "BUZZ_BUILD_URL": run_url,
            },
            "inputs": inputs,
            "migrations": migrations,
        },
        "ci": {
            "provider": "github-actions",
            "event": "workflow_dispatch",
            "run_id": run_id,
            "run_attempt": run_attempt,
            "run_url": run_url,
        },
        "compatibility": {
            "status": compatibility_status,
            "source_repository": COMPATIBILITY_REPOSITORY,
            "source_tag": COMPATIBILITY_TAG,
            "source_sha": compatibility_source_sha,
            "script": COMPATIBILITY_SCRIPT,
            "relay_input": f"{image_repository}@{image_digest}",
            "desktop_apps_rebuilt_or_distributed": False,
        },
        "attestation": {
            "predicate_type": PREDICATE_TYPE,
            "subject_name": image_repository,
            "subject_digest": image_digest,
        },
        "assurance": {
            "classification": "immutable-and-provenanced",
            "byte_for_byte_reproducible": False,
            "remaining_reproducibility_blocker": (
                "The Docker build still resolves mutable Debian/Rust/Node image tags and "
                "network package repositories; the digest is immutable and attested, but "
                "independent clean builds are not yet expected to be byte-identical."
            ),
        },
    }


def validate_candidate(candidate: dict[str, Any], repo_root: Path) -> None:
    """Validate a candidate predicate and recompute every source-tree binding."""

    try:
        rebuilt = create_candidate(
            repo_root=repo_root,
            repository=candidate["repository"],
            source_sha=candidate["source"]["sha"],
            workflow_sha=candidate["workflow"]["commit_sha"],
            workflow_ref=candidate["workflow"]["ref"],
            image_repository=candidate["image"]["repository"],
            image_tag=candidate["image"]["tag"],
            image_digest=candidate["image"]["digest"],
            run_id=candidate["ci"]["run_id"],
            run_attempt=candidate["ci"]["run_attempt"],
            run_url=candidate["ci"]["run_url"],
            compatibility_status=candidate["compatibility"]["status"],
            compatibility_source_sha=candidate["compatibility"]["source_sha"],
        )
    except (KeyError, TypeError) as error:
        raise ContractError(f"candidate is missing a required field: {error}") from error

    if candidate != rebuilt:
        raise ContractError("candidate contents do not match the checked-out source tree")


def _write_candidate(candidate: dict[str, Any], output: Path, checksum_output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(candidate, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    checksum_output.parent.mkdir(parents=True, exist_ok=True)
    checksum_output.write_text(
        f"{_sha256(output)}  {output.name}\n", encoding="utf-8"
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)

    workflow_parser = subparsers.add_parser("validate-workflow")
    workflow_parser.add_argument("--workflow", type=Path, required=True)

    create_parser = subparsers.add_parser("create")
    create_parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    create_parser.add_argument("--repository", required=True)
    create_parser.add_argument("--source-sha", required=True)
    create_parser.add_argument("--workflow-sha", required=True)
    create_parser.add_argument("--workflow-ref", required=True)
    create_parser.add_argument("--image-repository", required=True)
    create_parser.add_argument("--image-tag", required=True)
    create_parser.add_argument("--image-digest", required=True)
    create_parser.add_argument("--run-id", type=int, required=True)
    create_parser.add_argument("--run-attempt", type=int, required=True)
    create_parser.add_argument("--run-url", required=True)
    create_parser.add_argument("--compatibility-status", required=True)
    create_parser.add_argument("--compatibility-source-sha", required=True)
    create_parser.add_argument("--output", type=Path, required=True)
    create_parser.add_argument("--checksum-output", type=Path, required=True)

    candidate_parser = subparsers.add_parser("validate-candidate")
    candidate_parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    candidate_parser.add_argument("--candidate", type=Path, required=True)

    return parser


def main() -> int:
    args = _parser().parse_args()
    try:
        if args.command == "validate-workflow":
            validate_workflow(args.workflow)
        elif args.command == "create":
            candidate = create_candidate(
                repo_root=args.repo_root.resolve(),
                repository=args.repository,
                source_sha=args.source_sha,
                workflow_sha=args.workflow_sha,
                workflow_ref=args.workflow_ref,
                image_repository=args.image_repository,
                image_tag=args.image_tag,
                image_digest=args.image_digest,
                run_id=args.run_id,
                run_attempt=args.run_attempt,
                run_url=args.run_url,
                compatibility_status=args.compatibility_status,
                compatibility_source_sha=args.compatibility_source_sha,
            )
            _write_candidate(candidate, args.output, args.checksum_output)
        elif args.command == "validate-candidate":
            candidate = json.loads(args.candidate.read_text(encoding="utf-8"))
            validate_candidate(candidate, args.repo_root.resolve())
        else:  # pragma: no cover - argparse prevents this path.
            raise ContractError(f"unsupported command: {args.command}")
    except (ContractError, json.JSONDecodeError, OSError, subprocess.CalledProcessError) as error:
        print(f"maivrix relay candidate validation failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
