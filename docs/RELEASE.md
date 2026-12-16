# Release automation: GitHub → Launchpad PPA

This document is the operational contract for publishing eSword4Linux source
packages to Launchpad. The workflow is intentionally split so that the job
that builds untrusted release code never receives signing credentials.

## Current destination

- Launchpad PPA: `ppa:felotrrs/esword4linux`
- API: <https://api.launchpad.net/1.0/~felotrrs/+archive/ubuntu/esword4linux>
- Series: `noble`
- Architecture: `amd64` (Launchpad builds it; no `.deb` is uploaded)
- Published source/binaries: query Launchpad's public API or the repository
  helper instead of hard-coding a version here:
  ```bash
  python3 tools/release/launchpad.py check \
    --version <candidate-version> --series noble \
    --ppa ppa:felotrrs/esword4linux
  ```
  The JSON output lists `published_versions` and whether the candidate is
  absent, pending or published.

The PPA was checked through the public API: `publish=True`, the archive is
public, and the published source/binaries are `noble/amd64`. Do not assume
another series or architecture without a wheelhouse/runtime validation first.

`dput` uses Launchpad's official `ppa` FTP transport. FTP does not provide
confidentiality or cryptographic server authentication, so authenticity and
integrity come from the OpenPGP signatures and Debian checksums; source
packages are public. The private GPG key is never transmitted by dput. SSH/SFTP
is an optional future hardening and is not required to close this phase.

## Workflow

`.github/workflows/publish-ppa.yml` has three jobs:

| Job | Credentials | Responsibility |
|---|---|---|
| `validate` | none beyond `GITHUB_TOKEN: read` | Validate tag/event/version, run tests and QA, build the source package and offline binary, audit licenses, create the SHA-256 manifest |
| `sign` | GitHub Environment `launchpad-production` | Re-verify artifacts, check Launchpad duplicates, import a temporary GPG key, sign, upload with `dput`, clean up |
| `verify` | none | Poll Launchpad until the source, build and binary are published; report pending/failed states |

`.github/workflows/verify-ppa.yml` is a manual, secret-free verification
workflow for a publication that is still pending.

The sign job does **not** checkout or execute the release tag's application
code. It checks out the trusted infrastructure revision and only consumes the
verified source artifact.

### Immutable infrastructure and release SHAs

- `INFRA_COMMIT_SHA` is `github.workflow_sha`; every job checks out that exact
  commit, not a mutable branch name.
- `RELEASE_COMMIT_SHA` is the resolved tag commit (validated ancestor of
  `main`); it is recorded separately from the infrastructure commit.
- `workflow_dispatch` privileged execution is restricted to the default branch
  and the official repository. A `release: published` event is accepted only
  for a stable release whose tag commit is on `main`.
- The release source is built in a separate detached worktree at the tag.
  The privileged job never checks out that worktree.
- The tag commit is checked against the fetched `origin/main`; protected tags
  and required reviews are repository settings, not claims made by this file.

GitHub resolves repository/environment variables at run start. Changing
`LAUNCHPAD_AUTO_PUBLISH` does not cancel an in-flight job; cancel the run and
disable the workflow as the emergency control.

## Triggers and publication switch

- `release: published`: stable releases only. Draft and prerelease events are
  excluded structurally.
- `workflow_dispatch`: `release_tag` (required) and `publish` (boolean,
  default false).
- No `push`, `pull_request`, `pull_request_target` or isolated tag trigger.

`LAUNCHPAD_AUTO_PUBLISH` is a repository/environment variable:

- missing, empty or any value other than `true`/`1` means **publication
  disabled**;
- `false` during the initial validation phase;
- a manual `publish=true` also requires the switch to be enabled.
- The `sign` job is skipped structurally when validation outputs
  `publish=false`; it is not merely guarded inside a shell script.
- GitHub resolves the variable at run/job start. Changing
  `LAUNCHPAD_AUTO_PUBLISH` does not retroactively cancel an active run. To stop
  an in-flight publication, disable the workflow and cancel the run; then set
  the variable to `false`.

`LAUNCHPAD_PPA`, `LAUNCHPAD_SERIES` and the workflow's fixed destination are
validated against the official PPA; arbitrary PPAs are rejected.

## GitHub configuration

Create a protected environment named `launchpad-production`. Add the
environment secrets directly in the GitHub UI (or with `gh secret set` reading
from a secure local file; never paste a key into a chat or commit it):

| Secret | Purpose |
|---|---|
| `LAUNCHPAD_GPG_PRIVATE_KEY` | ASCII-armored private key dedicated to CI/CD |
| `LAUNCHPAD_GPG_PASSPHRASE` | Passphrase for that key |

`LAUNCHPAD_SSH_PRIVATE_KEY` is **not needed** for the current `dput` PPA
transport. Do not add it unless the project explicitly switches transport.

### Repository variables

These are needed by `validate`, which has no environment access:

| Variable | Required value |
|---|---|
| `LAUNCHPAD_PPA` | `ppa:felotrrs/esword4linux` |
| `LAUNCHPAD_SERIES` | `noble` |
| `LAUNCHPAD_AUTO_PUBLISH` | `false` initially; `true` only after approval |

### Environment variables (`launchpad-production`)

These are needed only by the privileged `sign` job:

| Variable | Required value |
|---|---|
| `LAUNCHPAD_GPG_FINGERPRINT` | Full fingerprint of the CI/CD key registered in Launchpad |
| `DEBFULLNAME` | Maintainer name for the signed upload |
| `DEBEMAIL` | Maintainer email for the signed upload |

Example setup commands (the secret value is read from a local, permission-
restricted file and is never printed):

```bash
gh secret set LAUNCHPAD_GPG_PRIVATE_KEY --env launchpad-production \
  < /secure/ci-key.asc
gh secret set LAUNCHPAD_GPG_PASSPHRASE --env launchpad-production
gh variable set LAUNCHPAD_GPG_FINGERPRINT --env launchpad-production \
  --body "FULL_FINGERPRINT"
gh variable set DEBFULLNAME --env launchpad-production --body "Felipe"
gh variable set DEBEMAIL --env launchpad-production --body "felotrrs@gmail.com"

gh variable set LAUNCHPAD_PPA --body "ppa:felotrrs/esword4linux"
gh variable set LAUNCHPAD_SERIES --body "noble"
gh variable set LAUNCHPAD_AUTO_PUBLISH --body "false"
```

Enable required reviewers on the environment for the first publication if the
repository plan supports it. Once the owner accepts automation, the environment
can allow the job without per-run approval; the publication switch remains an
independent control.

## Key requirements

- Use a dedicated CI/CD OpenPGP key, separate from any personal signing key.
- Register the public key in Launchpad and confirm upload permission.
- The private key and passphrase live only in the protected environment
  secrets. Never commit them, print them, put them in artifacts or pass them
  as command-line arguments.
- The sign job imports the key into a fresh `GNUPGHOME` with mode 700, checks
  the exact fingerprint, expiry and signing capability, signs with
  `debsign`, verifies `.dsc`, `_source.changes` and `_source.buildinfo`, and
  deletes the temporary key material in an `always()` cleanup step.
- Rotate the key before expiry or after any suspected exposure. Update the
  Launchpad key, GitHub secret and fingerprint variable. Never move the
  existing `v0.7.0` tag.

## Ordinary release procedure

1. Update all version sources according to `docs/RELEASING.md`; keep
   `__version__ == tag == manifest app_version` and the Debian version
   `<version>-<revision>`.
2. Run the local release checks:
   ```bash
   make test
   ESWORD4LINUX_NATIVE_CRYPTO=required .venv/bin/python -m pytest -q
   python3 qa/generate.py --output qa/modules
   .venv/bin/python qa/audit.py --modules qa/modules --out /tmp/qa.json
   ```
3. Commit, merge to `main`, and create the annotated tag from the release
   commit.
4. Run the manual dry-run first:
   ```
   Workflow: publish-ppa
   release_tag: vX.Y.Z
   publish: false
   ```
   Confirm the tag commit, `X.Y.Z-1`, `noble`, source artifacts, hashes,
   license audit, tests and duplicate-check summary.
5. Authorize the first real upload by setting `LAUNCHPAD_AUTO_PUBLISH=true`
   (or keeping it false and accepting that `publish=true` is intentionally
   downgraded to dry-run). Run `publish=true` manually.
6. Verify the `verify` job or run `verify-ppa` later. Do not tell users to
   update until the binary is actually published.

## First publication of v0.7.0

`v0.7.0` predates this workflow. After this workflow is merged to `main`, run
it manually:

- `release_tag: v0.7.0`
- `publish: false` for the dry-run; expected commit
  `4cb684f235a4cb5105781b34a20021e14aa8b4f5`.
- Verify the source package is `0.7.0-1`, series `noble`, PPA
  `ppa:felotrrs/esword4linux`, and that Launchpad reports `0.7.0-1` absent.
- After owner approval and switch enablement, repeat with `publish: true`.
- If the GitHub Release for v0.7.0 is published later, the API duplicate check
  must detect the existing version and skip a second upload.

Do not move or recreate the tag, and do not create `v0.7.1` merely to work
around this workflow.

## Duplicate and failure behaviour

- Version absent: upload is allowed after all checks.
- Version published or pending: no second upload; verification resumes.
- Version superseded: no upload; report it.
- Version removed, failed build or conflicting signer: block and require
  manual diagnosis.
- `dput` exit 0 is **not** publication. Only the Launchpad API state counts.
- Pending after timeout: the job reports pending and the independent
  `verify-ppa` workflow can be run later. Do not re-upload the same version.
- A failed or rejected build requires a new Debian revision/version and a
  normal release decision; do not silently reuse a version or force an upload.

## Recovery and emergency controls

Immediately disable automation:

1. Set the repository variable `LAUNCHPAD_AUTO_PUBLISH=false` and cancel any
   active `publish-ppa` run; the variable change does not retroactively cancel
   a job that already started.
2. Disable the workflow in GitHub Actions if necessary.
3. If a key may be compromised: revoke/disable it in Launchpad and GitHub,
   remove both environment secrets, rotate the key and fingerprint, and
   investigate the run logs/artifacts.
4. If a bad package was published, do not delete it as the sole rollback:
   prepare a higher Debian revision with the fix, validate and publish through
   the same workflow. Deleting a PPA package does not roll back users who
   already installed it.

Common failures:

| Symptom | Action |
|---|---|
| Missing secret/variable | Fix GitHub environment configuration; rerun dry-run |
| Fingerprint mismatch | Verify Launchpad key and `LAUNCHPAD_GPG_FINGERPRINT`; do not bypass |
| Signature invalid | Check key expiry, passphrase and wrapper; never upload unsigned |
| dput rejected | Read Launchpad upload log; fix the source package; do not force |
| Build failed | Inspect Launchpad build log; fix and publish a higher revision |
| Verification pending | Run `verify-ppa` later; do not upload again |
| Duplicate detected | Let verification confirm it; do not force |

## Security boundaries

- Workflow permissions are `contents: read`; no write permissions are granted.
- Actions are pinned to full commit SHAs; the human version is in a comment.
- Event/input values reach scripts only through environment variables and are
  validated with Python; no `eval`, no command interpolation and no release
  notes execution.
- The sign job runs from the trusted default branch, not the release tag.
- Artifacts are transferred within the same workflow run, with a SHA-256
  manifest and Debian control-file checksum verification.
- `.github/CODEOWNERS` names the release/packaging owners. Branch protection,
  tag protection and required reviews must be configured in GitHub; this
  repository file does not enforce them by itself.
- The project keeps the existing LGPL/source-correspondence and license
  evidence. A successful Launchpad build is not a legal certification.

## Local validation policy for future releases

A release candidate must run at least:

- default test suite;
- `required` crypto test suite (proves native path);
- QA core and UI where the runner supports offscreen Qt;
- compileall, JSON/YAML and manifests;
- source package build + offline binary rebuild;
- license audit and package dependency checks.

The full four-policy local matrix remains the maintainer release gate; CI does
not need to repeat all four on every future release if the same evidence is
already produced. Never reduce coverage to make a publication pass.

## Redistribution and LGPL sources

The release workflow does not publish binaries itself; Launchpad builds them.
Before enabling publication, the existing evidence must remain valid:

- the pinned wheels and versions in `packaging/runtime-requirements.txt`;
- the corresponding Qt/PySide6 source archives published in the project-
  controlled `v0.5.0-lgpl-sources` GitHub Release, hash-checked against
  `docs/licensing/source-archives.sha256`;
- `debian/copyright`, `THIRD_PARTY_NOTICES.md`, `packaging/licenses/` and the
  installed license texts;
- `packaging/audit_licensing.py` in CI.

The private runtime is dynamically linked and can be replaced as a whole via
`ESWORD4LINUX_ROOT`; its RPATHs are `$ORIGIN`-relative, not an immutable
absolute path. This preserves the practical LGPL substitution mechanism.
Exact wheel-build attestation remains a documented `PARTIAL` item (see
`docs/licensing/third-party-sources.md`); do not describe it as fully verified.
A successful Launchpad build is not a legal certification.

## Remote validation and current state

The infrastructure is merged to `main`. A real `workflow_dispatch` dry-run was
executed on 2026-12-12:

- Run: `48924239843`
- URL: <https://github.com/felotrrs/esword4linux/actions/runs/48924239843>
- Infrastructure commit: `1caea3fc3083b80a81558a25b6f65db5b33a00d4`
- Release commit: `4cb684f235a4cb5105781b34a20021e14aa8b4f5`
- Result: `validate` succeeded, tag/version/Launchpad checks succeeded, source
  artifact uploaded; `sign` and `verify` were skipped because
  `publish=false` / `LAUNCHPAD_AUTO_PUBLISH=false`.

The owner then added the environment secrets and fingerprint and authorized the
first publication. Run
[`48927304455`](https://github.com/felotrrs/esword4linux/actions/runs/48927304455)
published `esword4linux 0.7.0-1` for `noble/amd64`:

- Source: <https://launchpad.net/~felotrrs/+archive/ubuntu/esword4linux/+sourcepub/19035231>
- Build: <https://launchpad.net/~felotrrs/+archive/ubuntu/esword4linux/+build/34111431>
- Binary: <https://launchpad.net/~felotrrs/+archive/ubuntu/esword4linux/+binarypub/255917469>
- GitHub Release: <https://github.com/felotrrs/esword4linux/releases/tag/v0.7.0>

`validate`, `sign and upload` and `verify` all succeeded. A clean install and an
upgrade from `0.6.0-1` were verified in an isolated Ubuntu 24.04 container from
the official PPA. Earlier run `48926251900` failed at `debsign` with a bad
passphrase and performed no upload; it is retained as evidence.

The `release: published` trigger is configured for future tags, but publishing
the `v0.7.0` release did not start a run because the tag predates the
infrastructure. A legitimate future release must validate that trigger.
