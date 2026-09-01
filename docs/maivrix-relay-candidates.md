# Maivrix relay candidates

The Maivrix Phase 2 relay builder creates a staging-only, immutable image from
the protected `main` branch of `maivrix/buzz`. It is an observation and test
artifact, not a production deployment or promotion mechanism.

## Dispatch boundary

The `Maivrix relay candidate` workflow has only a manual
`workflow_dispatch` trigger. It fails closed unless all of these are true:

- the repository is exactly `maivrix/buzz`;
- `main` is the repository's default branch and the selected ref is
  `refs/heads/main`;
- GitHub reports that selected branch as protected;
- the dispatch source and workflow source are the same exact 40-character
  commit SHA;
- GitHub's current `main` SHA still equals that dispatch SHA; and
- the workflow file exists in that commit and has a valid git blob identity.

The workflow therefore becomes usable only after this workflow and its
validator have been reviewed and merged into protected `main`. It does not
accept a target-ref input and cannot build a pull request or arbitrary branch.

## Published candidate

One `linux/amd64` `runtime` image is written to the staging-only package:

```text
ghcr.io/maivrix/buzz-relay-staging:candidate-run-<run>-attempt-<attempt>-sha-<40-char-main-sha>
```

The workflow first checks that this unique run tag does not exist, then refuses
to overwrite it. Consumers must use the returned digest, not the tag:

```text
ghcr.io/maivrix/buzz-relay-staging@sha256:<64 hex characters>
```

The Docker build receives stable identity values for the whole build:

- `BUZZ_SOURCE_SHA=<exact main SHA>`
- `BUZZ_BUILD_ID=github-actions:<run>:<attempt>`
- `BUZZ_BUILD_URL=<exact GitHub Actions run-attempt URL>`

Only the ephemeral `GITHUB_TOKEN` and GitHub's OIDC identity are available.
The workflow has no deployment environment, Cloudflare/Hetzner/R2/database/SSH
credentials, DNS step, production host, or deploy command.

## Evidence

Every successful run produces two GitHub attestations for the image digest:

1. GitHub build provenance, signed with the workflow's OIDC identity.
2. A Maivrix candidate predicate using
   `https://maivrix.com/attestations/buzz-relay-candidate/v1`.

It also uploads `candidate.json` and `candidate.sha256` for 30 days. The JSON
binds the image digest to:

- the exact source SHA and `main` ref;
- the workflow commit, git blob object ID, and workflow-file SHA-256;
- the image repository, unique tag, digest, target, and `linux/amd64` platform;
- the `Cargo.lock`, `pnpm-lock.yaml`, and `Dockerfile` SHA-256 values;
- every `migrations/*.sql` filename and SHA-256 in lexical order; and
- the exact GitHub Actions run, attempt, URL, and embedded build arguments.

Before that candidate predicate is created, a required compatibility job checks
out the public upstream `block/buzz` tag `desktop-v0.5.20` and verifies that it
still resolves to the reviewed commit
`95154bee4034ca7a40b33095c2ddbde8c9aa1614`. The job extracts
`/usr/local/bin/buzz-relay` from the Maivrix image **by digest**, installs the
upstream desktop dependencies and Chromium, and runs upstream's
`scripts/run-desktop-release-smoke.sh` with `BUZZ_E2E_RELAY_BIN` set to that
candidate binary. It neither builds nor distributes a signed desktop app.

The final predicate and custom attestation are emitted only after this smoke
test passes. `candidate.json` records the upstream tag, source SHA, script,
candidate digest input, and passed status. Once binary extraction succeeds,
smoke logs plus the extracted relay binary's SHA-256 are uploaded as a separate
compatibility artifact; that upload still runs after a later smoke failure for
diagnosis.

After downloading the artifact, verify its checksum from the artifact
directory:

```bash
sha256sum --check candidate.sha256
```

Verify the registry-backed build provenance and custom predicate with GitHub's
CLI, substituting the digest and source SHA from `candidate.json`:

```bash
gh attestation verify \
  oci://ghcr.io/maivrix/buzz-relay-staging@sha256:<digest> \
  --repo maivrix/buzz \
  --signer-workflow maivrix/buzz/.github/workflows/maivrix-relay-candidate.yml \
  --source-digest <source-sha>

gh attestation verify \
  oci://ghcr.io/maivrix/buzz-relay-staging@sha256:<digest> \
  --repo maivrix/buzz \
  --signer-workflow maivrix/buzz/.github/workflows/maivrix-relay-candidate.yml \
  --predicate-type https://maivrix.com/attestations/buzz-relay-candidate/v1 \
  --source-digest <source-sha>
```

Run the offline contract locally before review:

```bash
. ./bin/activate-hermit
python3 scripts/maivrix_relay_candidate.py validate-workflow \
  --workflow .github/workflows/maivrix-relay-candidate.yml
python3 scripts/test_maivrix_relay_candidate.py
```

The mutation tests prove that the validator rejects a mutable tag, an unpinned
action, a different repository, missing provenance, any missing embedded build
identity, a production secret, and any non-manual trigger.

## Reproducibility boundary

The candidate is **immutable and provenanced**, but it is not yet claimed to be
byte-for-byte reproducible. The current Dockerfile resolves mutable
Debian/Rust/Node base-image tags and reaches network package repositories.
Those inputs can change between two clean builds even when the Buzz source is
identical.

A credible reproducibility gate requires pinning base images by digest,
capturing or pinning every apt/cargo/npm input, removing nondeterministic build
metadata, and then comparing two clean, cache-independent image digests. Until
that work is complete, Phase 2 must treat the attested digest as the sole
candidate identity and must not describe a second build as reproducible.

## Explicit non-goals

This workflow does not deploy a relay, update a server, change DNS, create a
community, promote a production image, or roll back production. Those remain
separate approval-gated operations in the infrastructure repository.
