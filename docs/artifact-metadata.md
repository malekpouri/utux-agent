# Artifact metadata and content hashes

Every stage output has a metadata sidecar, so the system always knows what an
output was built from (specification, section 7). The schema is
`utux.schemas.artifact_metadata.ArtifactMetadata`. It follows the
[schema conventions](schema-conventions.md).

## Sidecar

A sidecar is a JSON file. Every field is required.

| Field | Form | Meaning |
| --- | --- | --- |
| `schema_version` | integer | Version of this schema. Currently `1` |
| `artifact_id` | name, `-v`, and at least three digits, for example `method-v003` | The artifact version the sidecar describes |
| `path` | a path relative to the project directory, with `/` as separator and without `.` or `..` parts (`not_relative_path`), for example `method.md` or `code` | Where the artifact is: a file, or a directory hashed as project content. The current version of a path is the sidecar with the highest version number for it, and `utux validate` compares its `content_hash` with the file ([Validating a project](validate.md)) |
| `stage` | `ideation`, `literature`, `methodology`, `implementation`, `experiment` or `writing` | The stage that owns the artifact |
| `created_by` | `agent:<role>`, `human:<id>` or `system:<component>`, for example `system:utux` | Who produced the artifact |
| `created_at` | UTC timestamp, ISO 8601, ending in `Z` | When it was produced |
| `input_artifacts` | list of artifact ids; may be empty | The exact versions it was built from. An entry may not be the artifact itself (`self_reference`) or be repeated (`duplicate_input`); each such entry is reported on its own position, for example `input_artifacts.2` |
| `content_hash` | `sha256:` and 64 lower-case hexadecimal digits | Hash of the content |
| `state` | `valid` or `stale` | Whether the artifact may still be used. See [Stale artifacts](#stale-artifacts) |

A complete sidecar, `.utux/meta/method-v003.json`:

```json
{
  "artifact_id": "method-v003",
  "path": "method.md",
  "stage": "methodology",
  "schema_version": 1,
  "created_by": "agent:methodologist",
  "created_at": "2026-11-15T10:00:00Z",
  "input_artifacts": ["idea-v002", "literature-v004"],
  "content_hash": "sha256:3ee9b44b3924f2b73b8a8dddf4500a0982b82c237fc5235036252fe2a641eb41",
  "state": "valid"
}
```

Timestamps are kept as text, so a sidecar that is read and written again
keeps the exact timestamp it had.

## Content hashes

`utux.workspace.hashing` provides `hash_bytes`, `hash_file` and
`hash_directory`. Each returns `sha256:` followed by 64 hexadecimal digits.

- **File.** The SHA-256 of the file's bytes. Nothing is translated, so the
  result is the same on every platform.
- **Directory.** The SHA-256 of one entry per regular file below the
  directory. An entry is the path relative to the directory, with `/` as
  separator, normalised to Unicode NFC and encoded as UTF-8, then a zero
  byte, then the 64 hexadecimal digits of the file's SHA-256, then a newline.
  Entries are sorted by the bytes of the path, so the order in which the file
  system lists files has no effect.

Directories that contain no file do not change a directory hash. Symbolic
links and special files are refused with a `HashingError`, so a hash never
depends on content outside the directory.

### File names

One file name can be stored in two Unicode forms, depending on the platform.
Names are normalised to NFC before hashing, so both forms give the same hash.
Two files in one directory whose names are the same after normalisation are
refused with a `HashingError` that names both.

### Exclusions

`hash_directory(directory, exclude=[...])` leaves out what the patterns
match. Nothing is excluded by default. For project content, the workspace
layer supplies a fixed list through `hash_project_directory`; see
[Creating a project](project.md).

- A pattern is a shell-style glob: `*`, `?` and `[...]`.
- It must match the whole relative path, normalised and with `/` as
  separator, of a file or a directory. `sub/b.txt` matches that file;
  `b.txt` does not.
- `*` also matches `/`, so `*.log` matches log files at every depth.
- Matching is case-sensitive.
- An excluded directory is left out with everything below it, and it is not
  read. A symbolic link below it is therefore not an error.

### Changing the format

The directory hash format is part of the sidecar contract. Any change to it
changes every directory hash, so it requires a new `schema_version` of the
sidecar.

A directory hash can be checked without utux. For a directory with `a.txt`
and `sub/b.txt`:

```bash
printf 'a.txt\0%s\nsub/b.txt\0%s\n' \
  "$(sha256sum < a.txt | cut -d' ' -f1)" \
  "$(sha256sum < sub/b.txt | cut -d' ' -f1)" | sha256sum
```

## Stale artifacts

An artifact is `stale` when a version it was built from, directly or not,
has been replaced (ADR-0026, M3-05). A later version of the same path is the
replacement, not something built from the old one, so it is never marked.
A version is replaced in four ways:

- **A hand edit before a command.** When a run starts, and first in
  `utux approve`, `review`, `verify` and `accept`, under the project lock,
  every artifact whose file no longer matches its current sidecar becomes a
  new version, made by `human:unknown` from the old one. The file of an
  open approval request, one no run has taken an answer to, is left alone:
  an edit saved at a gate is recorded from its answer, as the person's. A file
  in doubt, which an interrupted stage may have written, is left alone too
  ([Where a run starts](run.md#where-a-run-starts)). A missing file is
  not a change: a file kept out of git is missing in a fresh clone. A run
  `--from` a later stage is then refused if a file it needs has gone stale.
- **A hand edit while a run is paused**, of a file a finished node wrote:
  recorded when the run resumes ([How a run works](run.md)).
- **An edit at a gate:** the person's version.
- **A route back:** a stage that runs again writes a new version, such as new
  code. The metrics and results of the replaced one are marked when the
  project's claims are checked (M3-10), except one a person re-accepted.
- **A claim or the verification switch changes.** The ledger and `utux.yaml` have
  no versions, so the manuscript is marked directly when a claim's text, status,
  evidence or relation changes, or `verification.enabled` does (M3-12).

Each artifact newly marked gets one `artifact_stale` event naming it, its
path and the version that changed ([The event log](event-log.md)). Re-running
a stage rebuilds its artifacts as new versions; the stale ones stay as they
were, as a record.

**Stale evidence.** A result record whose source file's current version is
stale backs no verified claim: `utux verify` makes such a number
`unverified` with the reason `stale_evidence`
([utux verify](verify.md#numbers-in-the-ledger)).

**`utux status`** lists the current versions that are stale, and
**`utux validate`** warns about each (`stale_artifact`, on its sidecar); the
project stays valid.

### utux accept

```text
utux accept ARTIFACT_ID [DIR] [--by ID]
```

Re-accepts one stale artifact version as a person: its sidecar's state
becomes `valid`, and an `artifact_reaccepted` event names the version, its
path and the person as its actor, `human:<id>` (`--by`, default the login
name, as for `utux review`). Nothing built from it changes: each is accepted
on its own, so no result is accepted that the person did not look at. It
takes the project lock, and refuses an artifact that does not exist or is
not stale (`ArtifactAcceptError`, exit status 1).
