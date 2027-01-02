# ADR-0023: The manuscript writers and the PDF

- Status: Accepted
- Date: 2026-12-28

## Context

Stage 6 writes the manuscript from the claim ledger (`docs/spec.md`,
section 4). The `Writer` interface is internal in v1, with the contract
`render(claims, sections, figures, refs)` and the implementations LaTeX
and Markdown (section 5). The technology stack names "LaTeX compiled with
Tectonic" as the v1 default and "Markdown through Pandoc" as also
supported, with one Docker image with LaTeX (section 6). The M3 exit
criterion asks for a reviewed PDF (section 12).

Model-written text reaches the compiler, and LaTeX can run shell commands
and read files. The sandbox is the only place model output is executed
(`docs/spec.md`, section 10; `AGENTS.md`, section 9).

Facts checked on 2026-12-28:

- **Tectonic:**
  - licence MIT (crate metadata, tectonic 0.16.8);
  - its V1 CLI has `-C, --only-cached` ("Use only resource files cached
    locally"), `--untrusted` ("Input is untrusted — disable all
    known-insecure features") and `-b, --bundle <path or url>` ("Use this
    bundle instead of the default");
  - its bundle is built from TeX Live files, which carry their own
    licences, not Tectonic's.
- **Pandoc:** licence GPL-2.0-or-later (its `COPYRIGHT` and cabal file),
  with some bundled files under other terms.

## Decision

Accepted by the maintainer on 2026-12-28, with the answers to the
questions of the M3-01 pull request:

1. **The contract.** `Writer` in `src/utux/interfaces/` with
   `render(claims, sections, figures, refs) -> RenderedManuscript`: the
   source files, the claim id of each factual sentence, and the references
   used. A conformance suite in `tests/conformance/` that both writers pass:
   - every factual sentence carries its claim id;
   - only `verified` or accepted claims appear;
   - every number comes from a result record.

   Amended by the maintainer on 2027-01-01: a number from the literature may
   stand only inside a verified claim, unchanged, with its citation. Numbers
   of the configuration and of the dataset are written by code only.
2. **Two writers, in the core, without outside tools.** The Markdown writer
   writes Markdown. The LaTeX writer writes LaTeX from a pack template
   (`template:` in the pack, section 5). Neither calls Pandoc.
3. **The PDF from LaTeX with Tectonic, in the sandbox.**
   - **Image:** the generic and bio-pilot images gain a pinned Tectonic
     release and its bundle, fetched while the image is built.
   - **Compile:** a compile is an execution run with the network off,
     `--only-cached`, `--untrusted` and the bundle in the image, so it
     fetches nothing and runs no shell command.
   - **Record:** the PDF is an output with its hash, in a sidecar built
     from the manuscript's version.
4. **No Pandoc in M3.** Pandoc is GPL-2.0-or-later, and `AGENTS.md`,
   section 10, keeps copyleft out of the core and needs approval for it
   elsewhere. A Markdown manuscript is the PDF's source only through the
   LaTeX writer. Pandoc stays possible as an optional plugin package,
   outside the core, which needs the maintainer's approval as a copyleft
   dependency (`AGENTS.md`, section 10); the specification's row says so.
5. **The Tectonic bundle in the pack images, on two conditions.** M3-15
   lists the licences of the bundle's files and the image size, and none
   of the licences forbids redistribution. The licences are checked again
   before the image is published in M5.

## Alternatives rejected

- **Pandoc for Markdown to PDF,** as the specification lists. It is one
  tool for both formats, but it is copyleft and would need the maintainer's
  approval, with no gain for M3's exit criterion.
- **A full TeX Live in the image.** It is more complete, but several
  gigabytes, with `shell-escape` to keep off by hand.
- **Compiling on the host.** Model-written LaTeX would run outside the
  sandbox; refused by `AGENTS.md`, section 9.

## Consequences

- **Licences and size:** M3-15 records the Tectonic release, the bundle's
  version and licences, and the image sizes before and after.
- **Image digests:** both pack images change digest. Projects on the old
  digest are refused until the image is rebuilt, as for any image change.
- **Coverage gap:** a LaTeX feature that needs a package missing from the
  bundle fails the compile. The run reports the failure and never writes a
  PDF from a failed compile.
- **Specification:** its "Markdown through Pandoc" row is amended to an
  optional plugin, after the maintainer's approval.

## Sources

- `docs/spec.md`, sections 4, 5, 6, 10 and 12.
- `AGENTS.md`, sections 9 and 10.
- Tectonic: the V1 CLI reference (docs.rs, tectonic 0.16.9,
  https://docs.rs/crate/tectonic/0.16.9/source/docs/src/ref/v1cli.md) and the crate metadata (0.16.8).
- Pandoc: `COPYRIGHT` and `pandoc.cabal` on Hackage (pandoc 3.8).
