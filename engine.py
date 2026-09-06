#!/usr/bin/env python3
# Copyright (c) 2026 Bates LLC. All rights reserved.
# Licensed under PolyForm Noncommercial 1.0.0 (see LICENSE).
# Commercial use requires a separate license (see LICENSE-COMMERCIAL.md).
# Contact: help@batesai.org | batesai.org
"""ideation-engine: a continuously-running idea generator."""

import json
import os
import random
import re
import signal
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(HERE, "ideas.db")
LOG_PATH = os.path.join(HERE, "engine.log")
CORPUS_PATH = os.path.join(HERE, "CORPUS.md")
STOP_PATH = os.path.join(HERE, "STOP")
CONFIG_PATH = os.path.join(HERE, "config.json")
EXAMPLE_CONFIG_PATH = os.path.join(HERE, "config.example.json")

CLAUDE_BIN = os.environ.get("CLAUDE_BIN") or "/opt/homebrew/bin/claude"

DEFAULT_CONFIG = {
    "domain": "indie game concepts and creative software tools for Bates LLC Game Studio",
    "ideas_per_tick": 5,
    "interval_seconds": 900,
    "model": "sonnet",
}

_stop_requested = False


def _handle_signal(signum, _frame):
    global _stop_requested
    _stop_requested = True
    log(f"signal {signum} received; will exit after current tick")


def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def log(msg):
    line = f"[{now_iso()}] {msg}"
    print(line, flush=True)
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    for path in (EXAMPLE_CONFIG_PATH, CONFIG_PATH):
        if os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as fh:
                    cfg.update(json.load(fh))
            except (OSError, ValueError) as exc:
                log(f"WARN could not read {os.path.basename(path)}: {exc}")
    return cfg


def db():
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        """CREATE TABLE IF NOT EXISTS ideas (
               id INTEGER PRIMARY KEY AUTOINCREMENT,
               ts TEXT NOT NULL,
               domain TEXT NOT NULL,
               title TEXT NOT NULL,
               pitch TEXT NOT NULL,
               novelty_score REAL,
               feasibility_score REAL,
               tags TEXT,
               parent_ids TEXT,
               status TEXT DEFAULT 'new'
           )"""
    )
    conn.commit()
    return conn


def norm_title(title):
    return re.sub(r"[^a-z0-9]", "", (title or "").lower())


def tokens(text):
    return set(re.findall(r"[a-z0-9]+", (text or "").lower()))


def jaccard(a, b):
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def prior_art(conn, k=8):
    rows = conn.execute("SELECT id, title, pitch FROM ideas").fetchall()
    if len(rows) > k:
        rows = random.sample(rows, k)
    return rows


def build_prompt(cfg, priors):
    n = int(cfg.get("ideas_per_tick", 5))
    if priors:
        prior_txt = "\n".join(
            f"- [id {r[0]}] {r[1]}: {r[2]}" for r in priors
        )
        prior_block = (
            "PRIOR ART (already in the corpus — do NOT duplicate or lightly reskin these):\n"
            + prior_txt
            + "\n\nAt least one of your ideas MUST be a deliberate cross-pollination "
            "of two of the prior art ideas above, and its title should make the fusion clear.\n"
        )
    else:
        prior_block = "PRIOR ART: none yet — this is the first batch.\n"

    return (
        f"You are an idea generator for the domain: {cfg['domain']}.\n\n"
        f"{prior_block}\n"
        f"Invent {n} genuinely NEW ideas in this domain. Be specific and concrete, "
        "not generic. Each pitch should be 2-4 sentences describing the concept and "
        "why it is interesting.\n\n"
        "Respond with ONLY a strict JSON array, no prose, no markdown fences. Each element:\n"
        '{"title": string, "pitch": string, "novelty": number 1-10, '
        '"feasibility": number 1-10, "tags": [string]}\n'
    )


def call_claude(prompt, model):
    cmd = [CLAUDE_BIN, "-p", prompt, "--output-format", "text"]
    if model:
        cmd += ["--model", model]
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=600, cwd=HERE
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        log(f"ERROR claude CLI invocation failed: {exc}")
        return None
    if proc.returncode != 0:
        log(f"ERROR claude CLI exit {proc.returncode}: {proc.stderr.strip()[:400]}")
        return None
    return proc.stdout


def parse_ideas(raw):
    if not raw:
        return None
    text = raw.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text).strip()
    try:
        data = json.loads(text)
    except ValueError:
        start, end = text.find("["), text.rfind("]")
        if start == -1 or end <= start:
            return None
        try:
            data = json.loads(text[start:end + 1])
        except ValueError:
            return None
    if isinstance(data, dict):
        for key in ("ideas", "results", "items"):
            if isinstance(data.get(key), list):
                data = data[key]
                break
    if not isinstance(data, list):
        return None
    out = []
    for item in data:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title", "")).strip()
        pitch = str(item.get("pitch", "")).strip()
        if not title or not pitch:
            continue
        tags = item.get("tags") or []
        if not isinstance(tags, list):
            tags = [str(tags)]
        out.append(
            {
                "title": title,
                "pitch": pitch,
                "novelty": _num(item.get("novelty")),
                "feasibility": _num(item.get("feasibility")),
                "tags": [str(t) for t in tags],
            }
        )
    return out


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def append_corpus(accepted, domain):
    if not accepted:
        return
    heading = datetime.now().strftime("%Y-%m-%d %H:%M")
    with open(CORPUS_PATH, "a", encoding="utf-8") as fh:
        fh.write(f"\n## {heading} — {domain}\n\n")
        for idea in accepted:
            fh.write(
                f"### {idea['title']}\n\n{idea['pitch']}\n\n"
                f"- novelty: {idea['novelty']} | feasibility: {idea['feasibility']}\n"
                f"- tags: {', '.join(idea['tags']) or '-'}\n\n"
            )


def tick(conn, cfg):
    priors = prior_art(conn, 8)
    parent_ids = ",".join(str(r[0]) for r in priors)
    raw = call_claude(build_prompt(cfg, priors), cfg.get("model"))
    ideas = parse_ideas(raw)
    if ideas is None:
        log("tick generated=0 accepted=0 rejected_dupe=0 -- JSON parse failure, tick skipped")
        return 0
    existing = conn.execute("SELECT title, pitch FROM ideas").fetchall()
    existing_titles = {norm_title(t) for t, _ in existing}
    existing_tokens = [tokens(p) for _, p in existing]

    accepted, dupes = [], 0
    for idea in ideas:
        nt = norm_title(idea["title"])
        if nt in existing_titles:
            dupes += 1
            continue
        tk = tokens(idea["pitch"])
        if any(jaccard(tk, e) > 0.75 for e in existing_tokens):
            dupes += 1
            continue
        existing_titles.add(nt)
        existing_tokens.append(tk)
        accepted.append(idea)

    ts = now_iso()
    for idea in accepted:
        conn.execute(
            "INSERT INTO ideas (ts, domain, title, pitch, novelty_score, "
            "feasibility_score, tags, parent_ids, status) VALUES (?,?,?,?,?,?,?,?,'new')",
            (
                ts,
                cfg["domain"],
                idea["title"],
                idea["pitch"],
                idea["novelty"],
                idea["feasibility"],
                json.dumps(idea["tags"]),
                parent_ids,
            ),
        )
    conn.commit()
    append_corpus(accepted, cfg["domain"])
    log(
        f"tick generated={len(ideas)} accepted={len(accepted)} "
        f"rejected_dupe={dupes}"
    )
    return len(accepted)


def main():
    once = "--once" in sys.argv
    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)
    cfg = load_config()
    conn = db()
    log(f"engine start domain={cfg['domain']!r} once={once} model={cfg.get('model')}")

    if once:
        tick(conn, cfg)
        conn.close()
        return 0

    while True:
        if os.path.exists(STOP_PATH):
            log("STOP file present — exiting cleanly")
            break
        if _stop_requested:
            log("stop requested — exiting cleanly")
            break
        try:
            tick(conn, cfg)
        except Exception as exc:  # keep the loop alive
            log(f"ERROR tick raised: {exc!r}")
        interval = int(cfg.get("interval_seconds", 900))
        for _ in range(interval):
            if _stop_requested or os.path.exists(STOP_PATH):
                break
            time.sleep(1)
    conn.close()
    log("engine stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
