---
phase: 06-inbox-inventory-classification-and-report
plan: 02
subsystem: inbox-inventory
tags: [subjects, classifier, differential-oracle, order-references, fail-closed]

requires:
  - phase: 06-01
    provides: "vicmap_acquire/subjects.py with MessageKind, SubjectMatch, classify_subject and the two ready templates; D-105 confirmed templates"
provides:
  - "Complete closed subject template set: ready x2, confirmation, order_issue (D-105 a, b, c1, c2)"
  - "INFORMATIONAL_REFERENCE_TEMPLATES with deeca_cancellation (two ID groups) and extract_order_references -> tuple[str, ...] (display only)"
  - "tests/test_subject_classifier.py: hand-written template, near-miss, reference and disjointness tests"
  - "tests/test_subject_classifier_differential.py: 5000-subject regex-free token oracle for both functions, plus purity and import-independence self-checks"
affects: [06-05, 06-06]

actuals:
  tokens: 8500
  tasks: 2
  commits: 2
plan_head_before: 691fc9dbb4ed7e9392c1e699238cdc29568fce85
plan_head_after: b601fcc612ed10e6a9f770dd60f342d276a5cb33
commits: 2

tech-stack:
  added: []
  patterns:
    - "Closed template set: re.ASCII + literal-words-only (?i:...) scope + case-sensitive ID class + fullmatch + single literal spaces"
    - "Regex-free token oracle (str.split on single space, A-Z-only fold) as the independent check on a regex classifier"
    - "Oracle teeth check: weaken the implementation (drop re.ASCII, global (?i)) and confirm the corpus reports leaks"

key-files:
  created:
    - tests/test_subject_classifier.py
    - tests/test_subject_classifier_differential.py
  modified:
    - vicmap_acquire/subjects.py

key-decisions:
  - "extract_order_references returns a tuple, de-duplicated in subject order, because the DEECA notice names two orders (D-105(d))"
  - "The differential generator carries a targeted look-alike mutation (s->U+017F, k->U+212A, i->U+0131, Cyrillic, fullwidth) because the untargeted random swap missed the re.ASCII class entirely"

patterns-established:
  - "Verify an oracle can fail before trusting a zero-leak result"

requirements-completed: []
# INV-01, INV-02, INV-05 are deliberately WITHHELD; see "Requirements Status".

duration: 12min
completed: 2026-11-02
status: complete
---

# Phase 6 Plan 02: Subject Classifier Templates and Differential Oracle Summary

**`classify_subject` now recognises all four operator-confirmed DataShare templates and fails closed on everything else, `extract_order_references` returns a display-only ID tuple (two IDs for the DEECA cancellation), and a regex-free token oracle agrees with both on 5000 seeded adversarial subjects with 0 leaks and 0 strands.**

## Performance

- **Duration:** about 12 min
- **Tasks:** 2 of 2, both `type="auto"` with `tdd="true"`
- **Files:** 1 modified, 2 created
- **Tests:** 29 new (20 hand-written, 9 differential/purity/independence). Full suite `python -m unittest discover -s tests -p 'test_*.py'` ran 755 tests, OK (726 before this plan).

## Accomplishments

- `SUBJECT_TEMPLATES` gained `confirmation` and `order_issue`, built the way 06-01 built the ready entries. `_ORDER_ID_PATTERN` is unchanged (D-105(f)), `Your verification code` has no template (D-105(e)).
- `INFORMATIONAL_REFERENCE_TEMPLATES` holds `deeca_cancellation` with two bounded ID groups. `extract_order_references` checks `classify_subject` first (so an untrusted sender reusing a DataShare template still yields its one ID), then the informational template, else `()`. Its docstring states the result is display-only (D-95, INV-05, T-06-07).
- The oracle in `tests/test_subject_classifier_differential.py` uses no `re` at all: `str.split(" ")`, its own re-typed templates, and an A-Z-only `_ascii_lower`. It is exercised by `ImportIndependenceTest`, which pins the import to exactly `classify_subject` and `extract_order_references` and fails if the test module imports `re`.
- `subjects.py` purity is asserted by AST: imports limited to `__future__`, `re`, `dataclasses`, `enum`, `typing`; no `global`; no module-level list, dict or set display. The corpus classifies identically twice (INV-02 concurrency edge).
- `candidates.py` was not touched; the `_subject_order_id` AST is identical to commit `9e47b20` (D-99).

## Task Commits

1. **Task 1: Encode every confirmed template and add informational order-reference extraction** - `669c5e3` (feat)
2. **Task 2: Differential oracle, purity check and import independence** - `b601fcc` (test)

**Plan metadata:** the final `docs(06-02)` commit that adds this file, STATE.md and ROADMAP.md.

## Differential Results

Seed 20260930, 5000 subjects, measured at authorship:

| Measure | classify_subject | extract_order_references |
|---------|------------------|--------------------------|
| Leak-direction disagreements | 0 | 0 |
| Strand-direction disagreements | 0 (baseline 0) | 0 (baseline 0) |

Corpus composition (oracle side): 871 subjects recognised by `classify_subject`, 156 two-ID DEECA subjects extracted, 3922 subjects rejected by both functions. Every one of the four classifiable templates was recognised by both sides at least once, the verification-code subject was rejected by both, and no corpus subject matched two templates.

No real leak was found, so `subjects.py` needed no fix from Task 2.

### Oracle teeth (measured, not asserted)

A zero-leak result only means something if the corpus can produce leaks. I ran the corpus against two deliberately weakened copies of the template set, in a scratch interpreter (not committed):

| Mutant | Leaks reported against the oracle |
|--------|-----------------------------------|
| `re.ASCII` dropped | 19 |
| global `(?i)` instead of scoped `(?i:...)` | 155 |

The first draft of the generator reported **0** leaks for the dropped-`re.ASCII` mutant: its Unicode swaps were uniformly random over the whole string, so they almost never put U+017F on an `s`. That was a blind spot in the test, not in the code. I added `_mut_targeted_look_alike` (s to U+017F, k to U+212A, i to U+0131, Cyrillic a/o/e, fullwidth letters and digits), which raised the dropped-`re.ASCII` figure from 0 to 19 while the real implementation stays at 0. This change was made before the first commit of the file, so no commit carries the weaker generator.

## Decisions Made

- `extract_order_references` returns a de-duplicated tuple in subject order (D-105(d) two-ID shape), and the DataShare templates take priority over the informational template so a spoofed DataShare subject yields exactly its one ID.
- The generator keeps untargeted random swaps as well as the targeted ones, so unanticipated look-alikes can still surface.

## Deviations from Plan

### Auto-fixed Issues

**1. [Rule 1 - Bug] Test-generator blind spot for Unicode case-fold look-alikes**
- **Found during:** Task 2, while checking that the oracle can fail
- **Issue:** The planned mutation list ("swap a character for U+212A, U+017F, ...") as first implemented chose the replaced position uniformly, so a dropped `re.ASCII` produced 0 leaks and the T-06-06 mitigation was effectively unenforced by the corpus.
- **Fix:** Added `_mut_targeted_look_alike`, which picks a position holding a character that has a known look-alike and substitutes it.
- **Files modified:** `tests/test_subject_classifier_differential.py`
- **Commit:** `b601fcc`

### Plan wording that did not hold exactly

- Task 1 acceptance says `grep -c 'MessageKind.CONFIRMATION\|MessageKind.ORDER_ISSUE' vicmap_acquire/subjects.py` prints at least 3 ("the enum members plus one template entry for each kind"). It prints 2: the enum members are written `CONFIRMATION = "confirmation"` without the `MessageKind.` prefix, so only the two template entries match. The intent (a template entry for each of the two kinds) is satisfied; the count in the criterion was miscounted. No code change.
- Task 1 is marked `tdd="true"`; the implementation and its tests were written together and committed together, so there is no separate RED commit. The differential tests are what actually exercise the behaviour; this is a process deviation only.

## Requirements Status

`requirements mark-complete` was NOT run. Each of INV-01, INV-02 and INV-05 is withheld, consistent with 06-01:

| Requirement | Reason withheld |
|-------------|-----------------|
| INV-01 | The classifier recognises every confirmed template, but "every order ID from trusted, authenticated mail" depends on Plan 06-05 wiring it into the inventory and on the origin fix in 06-07 (D-106). |
| INV-02 | Kind recognition is done and proven, but "never treated as deliveries" is enforced where 06-05 gates on sender allowlist and authenticated origin. |
| INV-05 | `extract_order_references` exists and is display-only by contract, but the informational report section that consumes it is Plan 06-05; T-06-07 is only fully closed with 06-05's `InformationalPathTest`. |

## Deferred Issues

None from this plan. The `./` path-component question on the v0.1 `output_dir` check is already logged in the phase `deferred-items.md` from 06-01.

## Known Stubs

None.

## Threat Flags

None. No new endpoint, auth path or file access. T-06-06 (Unicode case-fold and whitespace look-alikes) is mitigated by `re.ASCII`, scoped `(?i:...)`, case-sensitive ASCII ID class, `fullmatch`, and enforced by the differential oracle with a demonstrated ability to fail. T-06-07 is mitigated at this layer by the display-only docstring and fixed fullmatch template; the consumer side is 06-05. T-06-SC accepted (stdlib only).

## Self-Check: PASSED

- `669c5e3` and `b601fcc` reachable from HEAD.
- Created files present: `tests/test_subject_classifier.py`, `tests/test_subject_classifier_differential.py`; modified: `vicmap_acquire/subjects.py`.
- `grep -n 'def extract_order_references'` prints one line; `grep -n '"deeca_cancellation"'` prints one line; the three differential-file greps (SEED, SUBJECT_COUNT, import line) each print one line.
- `_subject_order_id` AST identical to `9e47b20` ("subject path unchanged").
- Full suite: 755 tests, OK.
