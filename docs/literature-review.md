# Stage 2: the literature review

Task M3-08. The stage searches for works close to the project's idea, judges
those whose abstract it could read, and writes what they say with their
passages. It is the node `literature` of [the run](run.md), with the rules in
`utux.core.literature`. `utux run` starts there when the project has a
hypothesis, and reaches it after the ideation when it has a question.

| File | Holds |
| --- | --- |
| `sources/search/literature-search.json` | every search and work found, what was judged of each, and the score ([below](#the-search-file)) |
| `literature.md` | the result in words, the nearest works, statements with their passages, gaps, searches and works found |
| `references.bib` | the works `literature.md` cites by key; each passed the citation existence check |
| `sources/<stem>.json`, `.txt` | each work read ([Stored sources](sources.md)) |

## Which file is the idea

`inputs/hypothesis.md` is the idea until an `idea.md` is built from this very
version of it, or a person supplies or edits `idea.md`. So an older generated
idea never takes the place of a hypothesis written after it. A run that has
the review records `inputs/hypothesis.md` as an artifact, `hypothesis-v001`,
made by the person, so that approvals and staleness can name its version.

## What happens, in order

1. **Feasibility of a hypothesis.** The idea critic, with the prompt
   `hypothesis_critic`, checks whether a person's hypothesis can be tested
   here. It cannot if the tools do not allow it, if it needs a package the
   pack's image lacks, or if the data that `inputs/data.md` describes is not
   enough to run the test at all. Without `inputs/data.md` the data is "not described", which is
   reported and is not infeasible. A hypothesis that is not feasible is asked
   about in `guided` mode, and stops the run in `auto` mode
   (`idea_not_feasible`); both before any search.

   The data can also be "narrower": it can run the test, but supports only a
   narrower claim than the hypothesis states. The critic says what could be
   concluded and does not rewrite the hypothesis. `guided` mode asks the
   person before any search (`narrower_data`), and `auto` mode goes on. In both
   the limit is stated in `literature.md` and given to the methodologist.
2. **Queries.** The query writer writes one to four, each with the idea's
   specific methods or its specific question.
3. **Searches.** Each query asks OpenAlex and arXiv for ten works. Searches do
   not use the cache, so the date shown is the date of the search. A source
   tries each call up to three times, with waits, after a rate limit, a server
   error or a network failure. The searches that failed all the same are made
   once more after all the others, 30 seconds later and before the works are
   judged. The last try is the one shown; the event log has both. A search that
   still failed is recorded with its reason, and the novelty text names the
   source and the reason. If every search fails, the stage fails
   (`literature_search_failed`) and the next `utux run` searches again.
4. **Reading.** The same work found twice is one work: by DOI, by arXiv id, or
   by title and year. A retracted work or a retraction notice is left out:
   OpenAlex's answer counts, and Crossref is asked for each DOI. It is not
   read, judged, counted or cited, and is listed in `literature.md` with the
   reason `retracted` or `retraction_notice`. A work with an expression of
   concern or a partial retraction is read, and the table of the works found
   names it. Every other work is fetched, and
   its abstract stored.
5. **Judging.** The literature reviewer, with the prompt `literature_judge`,
   says for each work whether the idea's question, its approach and its data
   are `same`, `different` or `not_stated`; unsure is `not_stated`. A match,
   and any stated data, needs a quote that stands word for word in a passage
   of that work (`quote_not_found`, `match_quote_mismatch`,
   `data_quote_mismatch`, `works_mismatch`). The reviewer also gets the titles
   of the works found but not read and marks those that may be close.
6. **References.** Up to 20 works, those that share something first, go
   through the [citation existence check](citation-existence.md). Only those
   that pass may be cited.
7. **The review.** The literature reviewer, with the prompt
   `literature_review`, writes statements and gaps. Each names the passages it
   rests on; one that names none, or an unknown one, is refused
   (`unknown_passage`), as is one that claims novelty (`novelty_claimed`).
   A statement cites one work, or several that each say all of it alone
   (`literature_review@2`), because the support check later judges each cited
   work by itself against the whole statement
   ([the project's claims](run.md#the-projects-claims)).

A model has no part in the score or in what is done with it.

## The score

| Score | Verdict | When |
| --- | --- | --- |
| 0 | `close_match_same_data` | a work read shares the question and the approach, on the same data. Only this is "not novel" |
| 0 | `close_match_other_data` | the same, on other data: a known question and approach applied to other data |
| 0 | `close_match_data_not_stated` | the same, and whether the data is the same is not stated |
| 1 | `possible_close_match` | a work read shares the question or the approach, and its abstract does not state the other: a possible close match, not settled by the abstract |
| 1 | `partly_shared` | a work read shares the question or the approach, and none shares both or may share both |
| 2 | `no_match_found` | no work read is shown to share either |
| none | `search_incomplete` | a search failed, or a work found could not be fetched, and no close match was found |
| none | `too_few_works_read` | fewer than 5 works with an abstract were read, and no close match was found |
| none | `no_search_made` | the data policy `local_only` refuses searches on external sources |

**The score is only as good as the search.** utux never says that an idea is
novel. It says that no close match was found, in which sources, on which date
and with how many queries, which the file lists. The number is never shown
without its meaning, the number of works read, and that they were judged from
their abstracts.

The result also names what it does not settle, in `literature.md`, in the
output of `utux run` and in `utux status`:

- each possible close match. With one, utux does not say that no close match
  was found. It causes no pause and no route back;
- each work not read whose title suggests a close match. It never changes the
  score;
- how many works have an abstract that settles neither the question nor the
  approach.

## What is done with it

| Idea | Close match | `guided` | `auto` |
| --- | --- | --- | --- |
| generated | on the same data | back to stage 1, with the works and their quotes, within the retry cap | the same |
| generated | on other or unstated data | the person decides | the run goes on |
| a person's: the hypothesis, or a supplied or edited `idea.md` | any | the person decides | the run goes on |

When the run goes on, `literature.md` and `utux status` state the match.

**The person decides** through an approval request of kind `idea_finding`
([Approval request](contracts.md#approval-request-and-response)), whose text
says what was found and what each answer does:

- `approve` keeps the idea and continues.
- `reject`, with feedback, goes back to stage 1, which proposes ideas from the
  person's files, the finding and the feedback. `inputs/hypothesis.md` is not
  changed.
- `edit` takes the idea as the person changed it; it is checked and searched
  again.

An approval holds for that version of the idea and that finding, in every run
of the project, and is not asked again.

## The search file

`sources/search/literature-search.json` (`utux.schemas.literature_search`) is
the artifact `search-vNNN`, built from the idea. Every field is required:

| Field | Form | Meaning |
| --- | --- | --- |
| `schema_version` | integer | Currently `1` |
| `idea_path`, `idea_artifact` | path, artifact id | The file and version searched for |
| `feasibility` | `feasible`, `reason`, `data`, `data_reason`, `supported_claim`; or null | The check of a hypothesis; null for `idea.md`. `data` is `sufficient`, `narrower`, `insufficient` or `not_described`; `supported_claim` is given exactly for `narrower` (`required_with_narrower`, `not_allowed_unless_narrower`) |
| `searches` | list of `source`, `query`, `searched_at`, `outcome` (`ok` or `failed`), `reason`, `results` | Every search, in order |
| `works` | list of `identifiers`, `title`, `year`, `source_id`, `not_read_reason`, `judgement`, `may_be_close`, `concerns` | Every work found. One not read has the reason `no_abstract`, `not_found`, `fetch_failed`, `retracted` or `retraction_notice`, and `may_be_close` says whether its title suggests a close match (null without a title, and for the last two reasons). `concerns` lists `expression_of_concern` and `partial_retraction`, if Crossref reports them. `judgement` has `question`, `approach` and `data`, each `same`, `different` or `not_stated`, and `question_quote`, `approach_quote` and `data_quote` |
| `score`, `verdict` | 0, 1, 2 or null; a verdict of the table above | A file whose score or verdict does not follow from its searches and works is refused (`does_not_follow`) |

## Stale sources

The record of each source read names the idea and search versions it was
found from, in `found_from`. When one of them is stale, the source backs no
`verified` claim until the stage runs again or a person re-accepts the
version ([Checking claims](support-check.md), ADR-0026). A source that was
stored because a bibliography cites it rests on no search, and stays as it is.
