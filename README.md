# ideation-engine

A continuously-running idea generator. Every tick it invents new ideas in a
configured domain, cross-pollinates them with ideas already in the corpus,
dedupes, scores, and appends the survivors to a growing store. It runs forever
until you stop it.

Built for Bates LLC. Python 3 standard library + the `claude` CLI. No pip
dependencies.

## Quickstart

```bash
cp config.example.json config.json   # edit if you want a different domain
python3 engine.py --once             # single tick, for testing
./ideate start                       # run forever in the background
./ideate status
./ideate report                      # top 15 unreported ideas
./ideate stop
```

Requirements: Python 3.9+, `sqlite3` on PATH, and the `claude` CLI. The engine
defaults to `/opt/homebrew/bin/claude`; override with `CLAUDE_BIN=/path/to/claude`.

## Config (`config.json`)

| key | default | meaning |
| --- | --- | --- |
| `domain` | `indie game concepts and creative software tools for Bates LLC Game Studio` | the idea space to explore |
| `ideas_per_tick` | `5` | how many ideas to request per tick |
| `interval_seconds` | `900` | seconds to sleep between ticks |
| `model` | `sonnet` | model passed to `claude --model` |

`config.json` is gitignored; `config.example.json` is the shipped template.

## How stopping works

Two mechanisms, both graceful:

1. **STOP file.** `./ideate stop` runs `touch STOP`. The engine checks for
   `STOP` before every tick and during its sleep loop (once per second), so it
   exits cleanly at the next boundary — never mid-write. The wrapper waits up to
   60 seconds, then escalates to `SIGTERM`.
2. **Signals.** `SIGINT` (Ctrl-C) and `SIGTERM` set a stop flag rather than
   killing the process outright; the current tick finishes, the SQLite
   connection is closed, and a final log line is written.

`./ideate start` removes any stale `STOP` file and refuses to launch if a live
PID is already recorded in `.engine.pid` (verified with `kill -0`).

## Architecture

```
config.json ──► engine.py ──► claude CLI ──► JSON array of ideas
                    │                              │
                    │            ┌── parse (fence-stripping, tolerant) ──┐
                    │            └── dedupe (title + pitch Jaccard) ─────┘
                    ▼                              ▼
              ideas.db (SQLite)             CORPUS.md (human-readable)
                    ▲                              
                 engine.log                   ./ideate (control surface)
```

**Per tick:**

1. Sample 8 random existing ideas as prior art.
2. Prompt Claude for `ideas_per_tick` new ideas, explicitly instructing it to
   avoid the prior art and to produce at least one deliberate cross-pollination
   of two prior ideas. The sampled prior-art IDs are recorded as `parent_ids`.
3. Parse the response as strict JSON (code fences stripped, bracket-slice
   fallback). A parse failure logs the failure and skips the tick — it never
   crashes the loop.
4. Dedupe: reject any idea whose normalized title (lowercase, alphanumerics
   only) already exists, or whose pitch has a token Jaccard overlap above 0.75
   with an existing pitch. Deduping is also applied within the batch.
5. Insert survivors into `ideas.db` and append them to `CORPUS.md` under a
   dated heading.
6. Log `generated=N accepted=N rejected_dupe=N`.

**Schema:** `ideas(id, ts, domain, title, pitch, novelty_score,
feasibility_score, tags, parent_ids, status)`. `status` is `new` until
`./ideate report` promotes it to `reported`, so each report surfaces only ideas
you have not seen before.

## FUTURE DIRECTIONS

- **Embedding-based dedupe.** Jaccard overlap catches restatements but misses
  semantic twins with different vocabulary. Swap in sentence embeddings and a
  cosine threshold, with the current lexical check as a cheap prefilter.
- **Idea lineage graph.** `parent_ids` is already recorded per tick. Render it
  as a DAG to see which prior ideas are the most generative ancestors, and bias
  prior-art sampling toward high-yield lineages.
- **Human feedback loop.** A `./ideate vote <id> up|down` command storing
  thumbs-up/down, then feeding the highest-rated ideas back into the prompt as
  positive exemplars and the rejected ones as explicit anti-patterns —
  reweighting the generator toward Daniel's actual taste over time.
- **Multi-domain parallel engines.** One process per domain with separate DBs
  and a shared cross-domain pollination pass that deliberately fuses ideas from
  unrelated domains.
- **Auto-promotion to `BACKLOG.md`.** Ideas that clear a combined score
  threshold and survive N reports without a thumbs-down get automatically
  promoted into a build backlog with a generated one-page spec.
- **Cost and drift telemetry.** Track tokens per tick and measure novelty drift
  over time so the engine can detect when it has exhausted a domain and should
  either widen the prompt or halt.

## License

Dual-licensed.

- **Noncommercial use:** [PolyForm Noncommercial License 1.0.0](LICENSE).
- **Commercial / downstream use:** requires a separate license with a 10%
  revenue share — see [LICENSE-COMMERCIAL.md](LICENSE-COMMERCIAL.md).

Copyright (c) 2026 Bates LLC. All rights reserved. Contact help@batesai.org ·
[batesai.org](https://batesai.org)
