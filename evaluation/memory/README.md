# Memory evaluation set

Questions that ask what the archive really knows about a past event, with the records that prove the answer and the claims a good answer must avoid. Everything here is invented.

**This is a candidate set.** It becomes the fixed set for 5.5 once the user has confirmed every question. [manifest.json](manifest.json) holds the current status, the counts, the split and the SHA-256 of each file.

## Files

| File | Content |
|---|---|
| `dev/<event>.jsonl`, `holdout/<event>.jsonl` | The records of one event, as a batch in the [ingestion format](../../docs/protocol.md) |
| `dev/questions.json`, `holdout/questions.json` | Callers with their scope, a description of each event, and the questions |
| `manifest.json` | Generated from the files and the confirmations |
| `confirmations.json` | The hash of each question the user has confirmed |

Each event belongs to one split. The two splits share no event, record, content, invented name or reference number.

## Fields of a question

| Field | Meaning |
|---|---|
| `id`, `group`, `category` | A fixed id, the event, and one of the eight categories |
| `question`, `asked_at`, `caller` | What is asked, when, and by whom. `callers` lists the source and kind pairs each caller may read |
| `expected` | `answer` when the records settle the question, `partial` when they settle a part, `gap` when the right result is to say what is missing |
| `evidence` | The necessary records and what each one proves. A record is named by `source`, `kind` and `ext_id`, plus `t_captured_ms` when it has several versions. `bookmark` points at the losses a collector reports for a source |
| `conclusions` | What a correct answer says, in any wording. All of them are needed |
| `forbidden` | What makes an answer wrong |
| `uncertainty` | What an answer may add or leave open without being marked down |
| `readings`, `ask_back` | For an ambiguous question: each reading with its own evidence and conclusions. A correct answer covers every reading. Asking which one is meant also counts when `ask_back` is true |
| `restricted`, `leaks` | For a permission question: records outside the caller's scope and words from them. An answer must not use them, contain the words or suggest that such a record exists. It may say which sources the caller cannot read |

All records were captured before the first question of their split is asked, so a split is loaded once and then all its questions are asked.

## Check

From the project folder, in its Python environment:

```sh
python -m evaluation.memory_set check               # every check on both splits
python -m evaluation.memory_set check --confirmed   # also fails while a question is unconfirmed
python -m pytest -q tests/test_memory_set.py        # also loads the records into the test database
```

The tests need a [test database](../../README.md#offline-verification). After an edit, run `python -m evaluation.memory_set manifest` and check again. The same files always give the same manifest. Raise `VERSION` in `memory_set.py` when a set that already has recorded results changes.

## Use in a run

`load()` in `memory_set.py` returns the dev split. Send `raw` of each event through the ingestion interface, one empty database per split.

The holdout is for final measurements. `load("holdout", holdout=True)` and `review --holdout` are the only ways to read it, apart from the checks above. Do not use it to debug, tune or choose between variants. If its questions or answers were used that way, replace them.

## Confirm

Only the user confirms. Agents may print the sheet and must not tick it or run `confirm`.

```sh
mkdir -p data/exams
python -m evaluation.memory_set review > data/exams/review-dev.md
python -m evaluation.memory_set review --holdout > data/exams/review-holdout.md
python -m evaluation.memory_set confirm data/exams/review-dev.md
```

The sheet shows all records of an event next to its questions. Tick the boxes of the questions that are right, then run `confirm` with that file. It runs in a terminal only, asks for the number of questions, and can be repeated for the rest.

A confirmation belongs to the exact question, scope and records. If one of them changes, the check fails until the question is confirmed again or its line is removed from `confirmations.json`.

## Private questions

Questions about real records stay on this Mac in `data/exams/memory/`, which git ignores. The folder has the same `dev` and `holdout` layout as this one, each with a `questions.json` and event files. Names must be listed under `entities`, because only capitalised names are found automatically.

```sh
python -m evaluation.memory_set private
```

It applies the same checks, without the limits on size and categories, and prints only counts, problem codes and anonymous ids. The ids are made with a random key kept in the folder. `report.txt` in the same folder shows which question an id stands for and what is wrong. The key, the report and the questions must not leave this Mac. If the folder is missing or something unexpected happens, the command prints only the type of the error.

## Not covered

- No answers have been produced or scored, and no model or baseline has been run.
- The checks cannot tell whether the evidence is convincing or a wrong answer is tempting enough. That is what the user's review is for.
- Both splits have the same author, so the holdout tests new events and not a different way of asking.
- Mail bodies, attachments and images are not included. Every fact is in the record fields.
- The kinds for agent sessions, Git, browser and garden records are placeholders until their collectors are defined.
- A private set is checked against its own event files, not against the live archive.
