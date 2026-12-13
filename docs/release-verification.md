<!--
SPDX-FileCopyrightText: 2026 Marek Cingel
SPDX-License-Identifier: MIT
-->

# Verify a Workspace release

The public GitHub Release provides the source archives generated from the
release tag. The two snapshot JSON files and six Full integration report
sets are retained as Actions artifacts in the publishing run, subject to
the artifact expiration dates. Download and retain that evidence before it
expires. Attestations cover the two snapshot JSON files. The snapshot
contents bind the candidate commit and all its managed pins to the aggregated
Full integration reports by SHA-256. [Release snapshot format](integration.md#release-snapshot)

Run the commands in the same Bash session from a clean Workspace checkout
at the reviewed candidate commit. Use an authenticated GitHub CLI session
with read access to Actions, and have GnuPG, Python, jq, curl, unzip, and
`sha256sum` available.
Set `version`, `candidate`, and `run_id` from the release record.
Releases before 0.2 name the existing scenario `sibling` in their
artifacts and snapshots; set `existing=sibling` for them. Their checkout at
the candidate commit holds the 0.1 tools that read that evidence.
The [maintainer procedure](releasing.md#rehearse-with-the-published-releases)
lists these values for both published releases. Set `public_key` to the independently retained
Workspace public key and `fingerprint` to its approved signing fingerprint.

## Verify the tag and release metadata

```bash
set -euo pipefail
repo=OpenTLV/opentlv-workspace
: "${version:?Set the version without v}" "${candidate:?Set the candidate SHA}" "${run_id:?Set the run ID}"
tag="v$version"
ref="refs/tags/$tag"
test "$(git rev-parse HEAD)" = "$candidate"
mkdir -p build
evidence=$(mktemp -d "$PWD/build/release-verification.XXXXXX")

git fetch --no-tags "https://github.com/$repo.git" "$ref:$ref"
test "$(git cat-file -t "$ref")" = tag
git rev-parse "$ref" | tee "$evidence/tag-object.txt"
test "$(git cat-file tag "$ref" | sed -n '1,3p')" = \
  "$(printf 'object %s\ntype commit\ntag %s\n' "$candidate" "$tag")"
(
  export GNUPGHOME="$(mktemp -d "$evidence/gpg.XXXXXX")"
  # Git for Windows must preserve the GnuPG home path when starting gpg.
  export MSYS2_ENV_CONV_EXCL=GNUPGHOME
  gpg --import "${public_key:?Set the path to the approved public key}"
  git -c gpg.format=openpgp -c gpg.program=gpg verify-tag --raw "$ref" \
    2>&1 | tee "$evidence/tag-signature.txt"
  grep -F "[GNUPG:] VALIDSIG ${fingerprint:?Set the approved signing fingerprint} " \
    "$evidence/tag-signature.txt"
)
```

In the tag's `.github/workflows/release.yml`, find the pinned OpenTLV/.github
checkout SHA and assign it to `tools_sha`. Run the pinned CLI against the
tagged checkout and compare the expected metadata with the published Release.
Review the active [tag rulesets](ci.md#release-publication) and their bypass
actors when you record the signature and tag object.

```bash
curl -fsSL "https://raw.githubusercontent.com/OpenTLV/.github/${tools_sha:?Set the release tools SHA}/scripts/release_notes.py" \
  -o "$evidence/release_notes.py"
GITHUB_REPOSITORY="$repo" python -B "$evidence/release_notes.py" \
  --changelog CHANGELOG.md --version "$version" --output "$evidence/expected-notes.md"
gh api "repos/$repo/releases/tags/$tag" > "$evidence/release.json"
case "${version%%+*}" in
  *-*) prerelease=true ;;
  *) prerelease=false ;;
esac
jq -e --arg tag "$tag" --arg title "OpenTLV Workspace $version" \
  --argjson prerelease "$prerelease" --rawfile notes "$evidence/expected-notes.md" '
  .tag_name == $tag and .name == $title and .draft == false
  and .prerelease == $prerelease and .body == $notes and (.assets | length) == 0
' "$evidence/release.json"
```

## Verify the Actions artifacts

Use the publishing run's REST records to check the run identity and download
the original ZIPs by artifact ID. Compare each ZIP to its API digest before
extracting it. Each snapshot is checked against the three corresponding
reports and the managed pins of the checkout.

From the job listing, verify and retain links to the successful candidate,
six platform jobs, two Full integration aggregate jobs, release gate,
publication, and attestation (for workflows that include it). Each must
record the reviewed candidate SHA. [Release workflow checks](ci.md#release-gate)

```bash
api="repos/$repo/actions/runs/$run_id"
gh api "$api" > "$evidence/run.json"
jq -e --arg sha "$candidate" --arg repo "$repo" '
  .repository.full_name == $repo and .head_repository.full_name == $repo
  and .path == ".github/workflows/release.yml" and .event == "workflow_dispatch"
  and .head_branch == "main" and .head_sha == $sha and .conclusion == "success"
' "$evidence/run.json"
gh api "$api/jobs?filter=latest&per_page=100" > "$evidence/jobs.json"
jq -e --arg sha "$candidate" '
  .total_count == (.jobs | length) and .total_count > 0
  and all(.jobs[]; .head_sha == $sha and .status == "completed" and .conclusion == "success")
' "$evidence/jobs.json"
jq -r '.jobs[] | [.name, .head_sha, .conclusion, .html_url] | @tsv' "$evidence/jobs.json"
gh api --paginate --slurp "$api/artifacts?per_page=100" > "$evidence/artifacts.json"

download_artifact() {
  local name=$1 record artifact_id digest
  record=$(jq -er --arg name "$name" --arg sha "$candidate" --argjson run "$run_id" '
    [.[] | .artifacts[] | select(.name == $name)] | select(length == 1) | .[0]
    | select(.expired == false and .workflow_run.id == $run and .workflow_run.head_sha == $sha)
    | select((.digest // "") | test("^sha256:[0-9a-f]{64}$"))
    | [.id, .digest] | @tsv
  ' "$evidence/artifacts.json")
  IFS=$'\t' read -r artifact_id digest <<< "$record"
  gh api "repos/$repo/actions/artifacts/$artifact_id/zip" > "$evidence/$name.zip"
  printf '%s  %s\n' "${digest#sha256:}" "$evidence/$name.zip" | sha256sum --check
  unzip -q "$evidence/$name.zip" -d "$evidence/$name"
}

download_artifact release-snapshots
for scenario in remote "${existing:-existing}"; do
  reports=()
  for platform in ubuntu-24.04 windows-2022 macos-15; do
    name="full-integration-$scenario-$platform"
    download_artifact "$name"
    reports+=(--evidence "$evidence/$name/full-integration.json")
  done
  python scripts/release_snapshot.py verify \
    "$evidence/release-snapshots/snapshot-$scenario.json" \
    --revision "$candidate" "${reports[@]}"
done
```

For runs with the `attest` job, verify both files against the public GitHub
attestation store. The verification policy binds each file to the Workspace
Release workflow, the `main` ref, and the reviewed source commit on a
GitHub-hosted runner. The [RC run] predates the attestation job and has ZIP
digests and the signed tag as evidence. [GitHub attestation verification]

```bash
for scenario in remote "${existing:-existing}"; do
  gh attestation verify "$evidence/release-snapshots/snapshot-$scenario.json" \
    --repo "$repo" --signer-workflow "$repo/.github/workflows/release.yml" \
    --source-ref refs/heads/main --source-digest "$candidate" --deny-self-hosted-runners \
    --format json > "$evidence/attestation-$scenario.json"
done
```

## Verify the public source ZIP

Record the download URL with its observed SHA-256. The public tag archive
and the Release API's `zipball_url` can use different top-level directory
names and have different ZIP digests. Compare file paths and bytes to
`git archive` of the verified commit after removing the top-level
directory. GitHub generates these archives separately from the workflow.

From 0.2, the source archives hold only the host repository. GitHub, like
`git archive`, leaves out the content of submodules, so `repos/` holds no
files of the managed repositories, and the comparison below covers the
host files only. The release snapshot records the pin of each managed
repository. To get their sources, clone the tag and initialize the
submodules with `git submodule update --init`.

```bash
source_url="https://github.com/$repo/archive/refs/tags/$tag.zip"
# To verify the archive URL from the Release API instead:
# source_url=$(jq -er .zipball_url "$evidence/release.json")
printf '%s\n' "$source_url" > "$evidence/source-url.txt"
curl -fsSL "$source_url" -o "$evidence/source.zip"
sha256sum "$evidence/source.zip" | tee "$evidence/source.sha256"
git archive --format=zip --prefix=source/ "$candidate" > "$evidence/git-source.zip"
python - "$evidence/source.zip" "$evidence/git-source.zip" <<'PY'
import sys
from zipfile import ZipFile


def files(path):
    with ZipFile(path) as archive:
        return sorted(
            (entry.filename.split("/", 1)[1], archive.read(entry))
            for entry in archive.infolist()
            if not entry.is_dir()
        )


public, expected = (files(path) for path in sys.argv[1:])
if public != expected:
    raise SystemExit("Public source ZIP differs from git archive")
print(f"Verified {len(expected)} source files")
PY
```

## Retry and conflict evidence

Record the release and successful run links, the candidate SHA, tag object
ID, signing fingerprint, artifact digests, and attestation results. Use the
[publisher retry procedure](ci.md#release-publication) if a release attempt
is interrupted. For a live retry, compare the remote tag object ID before
and after with `git ls-remote --refs "https://github.com/$repo.git" "$ref"`
and repeat the metadata check above.

The [shared publisher tests] use isolated Git remotes and a simulated
Releases API. They confirm that an interrupted run resumes from the
original tag object, a completed run can be retried with the same object,
and conflicting tags or Release metadata stop publication. The
[RC verification record] contains the real prerelease evidence. Repeat
the download, tag, and metadata checks for `v0.1.0` and require
`prerelease=false` for the final release.

[GitHub attestation verification]: https://cli.github.com/manual/gh_attestation_verify
[RC run]: https://github.com/OpenTLV/opentlv-workspace/actions/runs/48776148969
[shared publisher tests]: https://github.com/OpenTLV/.github/blob/c46a3e394f1537e3b0ce28b75b1a599c8e0a8ff6/tests/test_publish_release.py
[RC verification record]: https://github.com/OpenTLV/opentlv-workspace/issues/99#issuecomment-7619794516
