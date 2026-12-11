"""Review-comment sentiment, in aggregate (docs/sentiment.md).

Every human comment written in a week, or a deterministic sample of them,
gets a score from -1 (very angry or upset) through 0 (neutral) to +1 (very
positive or grateful), plus a flag for anger or frustration about AI in code
review. Scores come from an Antigravity (AGY) Gemini model via headless `agy`
(`gemini-4-hydrogen-low`, prompt tuned against a gold sample, docs/sentiment.md)
and are stored in data/private/sentiment.sqlite, which, like addressed.sqlite,
costs quota to remake.

Nothing here names people for negative tone or gives orgs tone figures
(docs/plan.md, ground rule 5). Comment rows carry no identities; `praise`
attaches them only to comments scored as praise. `summary` writes the
public monthly trend and `praise` the praise leaderboard.

Each comment has a role (the CL owner's or a reviewer's) and a target kind:
  - "person": a reply to a human, or a reviewer's thread-starting comment
    (aimed at the CL owner);
  - "ai": a reply to an AI reviewer or to agent-written text, or a comment
    addressed "to <agent>: ...";
  - None: the owner's own thread-starting comments.

The owner's notes to self (target None: a thread starter, or a reply in a
thread nobody else has joined) are left out of every analysis
(`is_self_note`, 2026-11-10): only comments to someone else count.
"""

import hashlib
import json
import math
import os
import re
import sqlite3
import sys
import time
from collections import defaultdict
from datetime import date

from . import data_span, sandbox as _sandbox, store
from .bots import is_bot_account
from .records import record_type
from .derive import human_text, is_ai_comment, load_comments, prefetch_notedb

SENTIMENT_FILE = "sentiment.sqlite"
OUT_DIR = "comments"
CTX_CHARS, TEXT_CHARS, MAX_CTX = 500, 1500, 4


def week_bounds(week):
    """'2026-W44' -> ('2026-10-26 00:00:00', '2026-11-02 00:00:00')."""
    y, w = week.split("-W")
    mon = date.fromisocalendar(int(y), int(w), 1)
    sun_next = date.fromordinal(mon.toordinal() + 7)
    return f"{mon} 00:00:00", f"{sun_next} 00:00:00"


def weeks_in(spec):
    """'2026-W37:2026-W44' (or one week) -> ['2026-W37', ..., '2026-W44']."""
    a, _, b = spec.partition(":")
    b = b or a
    out, d = [], date.fromisocalendar(int(a[:4]), int(a[6:]), 1)
    end = date.fromisocalendar(int(b[:4]), int(b[6:]), 1)
    while d <= end:
        y, w, _ = d.isocalendar()
        out.append(f"{y}-W{w:02d}")
        d = date.fromordinal(d.toordinal() + 7)
    return out


def in_sample(cid, frac):
    """Deterministic sample of comment ids ('<cl>/<uuid>'): the same ids at any
    rate below are kept at every larger rate, and reruns pick the same ones."""
    return int(hashlib.sha256(cid.encode()).hexdigest()[:8], 16) < frac * 2 ** 32


def collect(week, data_dir=store.DATA_DIR, start=None, end=None, keep=None, annotate=None):
    """[comment dict] for every comment by a human account written in `week`
    (or in [start, end)) on a human-owned CL, with thread context, role and
    target kind. keep(id) filters comments before they are built (for
    samples). annotate(row, ids), if given, may add fields to each row; ids
    holds the host, day and account ids behind the role and target. Rows
    carry no identities otherwise."""
    if week:
        start, end = week_bounds(week)
    db = sqlite3.connect(f"file:{os.path.join(data_dir, store.DERIVED_FILE)}?mode=ro", uri=True)
    accounts = {(h, a): dict(email=e, is_bot=b) for h, a, e, b in
                db.execute("SELECT host, account_id, email, is_bot FROM accounts")}
    cls = db.execute("""SELECT host, project, change_number, owner_account, subject, status FROM changes
                        WHERE updated_at >= ? AND created_at < ? AND is_bot_owned = 0""",
                     (start, end)).fetchall()
    raw = store.open_raw_ro(data_dir)
    repos, out = {}, []
    for b in range(0, len(cls), 400):
        chunk = cls[b:b + 400]
        notes = prefetch_notedb(repos, [(h, p, n) for h, p, n, *_ in chunk], "auto")
        for host, project, number, owner, subject, status in chunk:
            comments, _ = load_comments(raw, repos, host, project, number, "auto", notes)
            out.extend(_cl_comments(host, project, number, owner, subject, status, comments or {},
                                    accounts, start, end, keep, annotate))
    return out


# Text an AI agent posted under a human account ("[Claude] nit: ...",
# "[Kaizen Chrome] Understood.", "[AI-generated] Done"): not human sentiment.
AI_WRITTEN = re.compile(r"^\s*(\[(ai|ai[- ]generated|ai experiment|claude|opus|gemini|kaizen[\w ]*|agent[\w-]*|"
                        r"jules|copilot|maestro[\w ]*)\]|maestro ai\s*:|ai\s*:)", re.I)
# A human addressing an agent: "to kaizen bot: this looks like overkill".
TO_AGENT = re.compile(r"^\s*to [\w ]{1,20}\b(bot|agent|ai)\s*:", re.I)


def _ai_text(c):
    return bool(AI_WRITTEN.match(c.get("message") or ""))


def _is_bot(accounts, host, aid, c=None):
    """A bot account, an account with no email, or AI-written text."""
    a = accounts.get((host, aid)) or {}
    return bool(a.get("is_bot")) or (c is not None and (is_ai_comment(c) or _ai_text(c))) or not a.get("email")


def _cl_comments(host, project, number, owner, subject, status, comments, accounts, start, end, keep=None,
                 annotate=None):
    flat = {}
    for path, cl in comments.items():
        for c in cl:
            aid = (c.get("author") or {}).get("_account_id")
            if aid is None or not c.get("id") or not c.get("updated"):
                continue
            flat[c["id"]] = (path, c, aid)
    out = []
    for cid, (path, c, aid) in flat.items():
        ts = c["updated"][:19]
        if not (start <= ts < end) or (keep and not keep(f"{number}/{cid}")):
            continue
        if _is_bot(accounts, host, aid, c):
            continue
        text = human_text(c.get("message"))
        if not text:
            continue
        # The chain of parents, oldest first, for context.
        chain, seen, p = [], {cid}, c.get("in_reply_to")
        while p and p in flat and p not in seen:
            seen.add(p)
            chain.append(flat[p])
            p = flat[p][1].get("in_reply_to")
        chain.reverse()
        parent = chain[-1] if chain else None
        if parent is not None:
            t_aid = parent[2]
            t_bot = _is_bot(accounts, host, t_aid, parent[1])
        elif aid != owner:
            t_aid = owner
            t_bot = _is_bot(accounts, host, owner)
        else:
            t_aid, t_bot = None, False
        if t_aid == aid:                 # a reply to oneself: aim it at the thread's other party
            t_aid, t_bot = None, False
            for _, pc, paid in reversed(chain):
                if paid != aid:
                    t_aid = paid
                    t_bot = _is_bot(accounts, host, paid, pc)
                    break
        if TO_AGENT.match(text) or (parent is not None and _ai_text(parent[1])):
            t_bot = True
            t_aid = t_aid or -1
        if aid == owner and not t_aid and not t_bot:
            continue                     # the owner's note to self (`is_self_note`)
        day = ts[:10]

        def role(x_aid, x_c=None):
            if x_c is not None and (is_ai_comment(x_c) or _ai_text(x_c)):
                return "AI"
            if x_aid == owner:
                return "AUTHOR"
            return "BOT" if _is_bot(accounts, host, x_aid) else "REVIEWER"
        ctx = [f"{role(paid, pc)}: {human_text(pc.get('message'))[:CTX_CHARS]}" for _, pc, paid in chain[-MAX_CTX:]]
        if len(chain) > MAX_CTX:
            ctx.insert(0, f"[{len(chain) - MAX_CTX} earlier comments not shown]")
        row = dict(
            id=f"{number}/{cid}", host=host, project=project, cl=number, uuid=cid, subject=subject,
            cl_status=status, path=path, written_at=ts, author_role="AUTHOR" if aid == owner else "REVIEWER",
            target_kind="ai" if t_bot else "person" if t_aid else None, text=text[:TEXT_CHARS], context=ctx,
            n_ai_in_thread=sum(1 for _, pc, _ in chain if is_ai_comment(pc)))
        if annotate:
            annotate(row, dict(host=host, day=day, owner=owner, author=aid, target=None if t_bot else t_aid))
        out.append(row)
    return out


def render(c):
    """The text the model sees for one comment."""
    me = "AUTHOR" if c["author_role"] == "AUTHOR" else "REVIEWER"
    lines = [f"File: {c['path']}"]
    if c["context"]:
        lines.append("Earlier in the thread:")
        lines += ["  " + x.replace("\n", "\n  ") for x in c["context"]]
    lines.append(f">>> {me} (the comment to score): {c['text']}")
    return "\n".join(lines)


# Bare acknowledgements and requests score 0 without a model call.
TRIVIAL = re.compile(r"^\W*(done|ack(nowledged)?|lgtm|ptal|fixed|resolved|marked as resolved|thanks?( you)?|"
                     r"ok(ay)?|sgtm|nit|\+1|will do|updated|lgtm,? thanks?( you)?|done,? thanks?( you)?|"
                     r"thanks?( you)?,? done)\W*$", re.I)

PROMPT_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                          "scripts", "sentiment_prompts")
PROMPT_VERSION = "v3"          # the prompt `score` uses; tuning: docs/sentiment.md
SYSTEM_PROMPT = "You rate the tone of code-review comments precisely and consistently."
WHY_CHARS = 80
SCHEMA = {"type": "object", "properties": {"scores": {"type": "array", "items": {
    "type": "object", "properties": {"id": {"type": "string"}, "s": {"type": "number", "minimum": -1, "maximum": 1},
                                     "ai": {"type": "boolean"},
                                     "why": {"type": "string", "maxLength": WHY_CHARS}},
    "required": ["id", "s", "ai"]}}}, "required": ["scores"]}
# The model's short reason is the one free-text field it can return
# (SECURITY.md, "Where untrusted text goes"): keep it to plain words and
# punctuation, no markup, URLs or control characters, and short.
_WHY_DROP = re.compile(r"[^\w\s.,;:'\"!?()/+%\-–—]")


def clean_why(why):
    if not isinstance(why, str):
        return ""
    why = re.sub(r"\S*://\S*", "", why)              # no URLs
    why = " ".join(_WHY_DROP.sub("", why).split())   # no markup, control chars or newlines
    return why[:WHY_CHARS]
OUTPUT_SPEC = ('Score every item below. Return JSON only: {"scores": [{"id": "C0", "s": 0.0, "ai": false}, ...]}, '
               'one entry per item, s rounded to one decimal. Add "why" (at most 8 words) only when |s| >= 0.5 '
               'or ai is true.')


def load_prompt(version=None):
    with open(os.path.join(PROMPT_DIR, f"{version or PROMPT_VERSION}.txt")) as f:
        return f.read().strip()


def prompt_sha(definition):
    return hashlib.sha256((SYSTEM_PROMPT + "\n" + definition + "\n" + OUTPUT_SPEC).encode()).hexdigest()


def input_hash(text):
    d = hashlib.sha256(text.encode()).digest()[:8]
    return int.from_bytes(d, "big", signed=True)


def agy_args(model, schema=None, system=None):
    """Headless `agy` flags for untrusted comment text (SECURITY.md, layer 1)."""
    return _sandbox.agy_args(model, schema or SCHEMA)


claude_args = agy_args

CRASH_EXITS = (134, 139)   # SIGABRT, SIGSEGV as shell-style exit codes
CRASH_RETRIES = 2


def agy_scores(model, definition, items, sandbox):
    """Score [(key, text)] in one headless `agy` call: ({key: (s, ai, why)}, cost).

    The comment text is untrusted (SECURITY.md): `agy` runs in plan mode with
    a no-tools PreToolUse hook, reply bound to SCHEMA, and `sandbox`
    (cosh.sandbox.Sandbox) runs it with a fresh HOME, a scrubbed env and, with
    bwrap, /home and the data hidden. Only ids that were sent are kept, scores
    are clamped to [-1, 1], and the short reason is reduced to plain text
    (clean_why)."""
    body = "\n\n".join(f"### {k}\n{t}" for k, t in items)
    prompt = definition + "\n\n" + OUTPUT_SPEC + "\n\n" + body
    sent = {k for k, _ in items}
    t0 = time.time()
    for attempt in range(CRASH_RETRIES + 1):
        try:
            p = sandbox.run(agy_args(model), prompt, system=SYSTEM_PROMPT)
        except TypeError:   # test FakeSandbox with 2-arg run(args, input)
            p = sandbox.run(agy_args(model), prompt)
        # Retry process aborts/segfaults with empty stdout; anything else fails.
        if p.stdout.strip() or (p.returncode not in CRASH_EXITS and p.returncode >= 0) or attempt == CRASH_RETRIES:
            break
        print(f"  agy crashed (exit {p.returncode}); retrying", file=sys.stderr)
        time.sleep(5)
    wall = time.time() - t0
    try:
        d, _ = _sandbox.parse_output(p.stdout, default_model=model)
    except ValueError:
        raise RuntimeError(f"agy failed (exit {p.returncode}): {(p.stderr or p.stdout)[:500]}")
    if d.get("is_error"):
        raise RuntimeError(f"agy error: {str(d.get('error'))[:500]}")
    out = d.get("structured_output") or {}
    got = {}
    for x in out.get("scores", []):
        if isinstance(x, dict) and x.get("id") in sent and isinstance(x.get("s"), (int, float)) \
                and not isinstance(x.get("s"), bool) and math.isfinite(x["s"]):
            got[x["id"]] = (max(-1.0, min(1.0, float(x["s"]))), x.get("ai") is True, clean_why(x.get("why")))
    return got, dict(wall=wall, model=d["model"], usd=d["usd"], tokens=d["tokens"])


claude_scores = agy_scores


def make_sandbox(mode="auto", data_dir=store.DATA_DIR):
    """A cosh.sandbox.Sandbox hiding the data and the code (SECURITY.md)."""
    from .sandbox import Sandbox
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    box = Sandbox(mode, hide=[data_dir, repo])
    print(f"sandbox: {box.describe()}", file=sys.stderr)
    return box


def score_items(rows, definition, model=_sandbox.DEFAULT_MODEL, batch=50, jobs=4, on_batch=None, sandbox="auto"):
    """{id: (s, ai, why)} for comment rows (TRIVIAL ones get (0, False, '')
    without a call). on_batch(got_by_id, cost) is called as batches finish.
    sandbox: a Sandbox, or a mode ('auto', 'bwrap', 'none') to make one."""
    from .classify import run_batches
    res = {r["id"]: (0.0, False, "") for r in rows if TRIVIAL.match(r["text"])}
    todo = [r for r in rows if r["id"] not in res]
    st = dict(calls=0, tokens=0, usd=0.0, n=0)
    if not todo:
        return res, st
    own = isinstance(sandbox, str)
    box = make_sandbox(sandbox) if own else sandbox

    def batches():
        for b in range(0, len(todo), batch):
            chunk = todo[b:b + batch]
            keys = {f"C{i}": r["id"] for i, r in enumerate(chunk)}
            yield [(k, render(r)) for k, r in zip(keys, chunk)], keys

    def save(keys, got, cost):
        mine = {keys[k]: v for k, v in got.items() if k in keys}
        res.update(mine)
        st["calls"] += 1
        st["tokens"] += cost["tokens"]
        st["usd"] += cost["usd"]
        st["n"] += len(mine)
        print(f"  batch {st['calls']}: {len(mine)}/{len(keys)} scored, {cost['wall']:.0f}s "
              f"({st['n']}/{len(todo)}, {st['tokens']} tokens, ${st['usd']:.2f})", file=sys.stderr)
        if on_batch:
            on_batch(mine, cost)

    try:
        run_batches(batches(), lambda items: agy_scores(model, definition, items, box), jobs, save)
    finally:
        if own:
            box.close()
    return res, st


# ---------------------------------------------------------------- sentiment.sqlite

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS prompts (
  prompt_id INTEGER PRIMARY KEY, version TEXT NOT NULL, sha256 TEXT NOT NULL, model TEXT NOT NULL,
  text TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE (sha256, model)) STRICT;
CREATE TABLE IF NOT EXISTS scores (
  id         TEXT NOT NULL,      -- '<change number>/<comment uuid>'
  prompt_id  INTEGER NOT NULL,   -- 0: TRIVIAL regex, no model
  input_hash INTEGER NOT NULL,
  score      REAL NOT NULL,
  ai         INTEGER NOT NULL,
  why        TEXT,
  PRIMARY KEY (id, prompt_id, input_hash)) STRICT, WITHOUT ROWID;
-- Verdicts of the identifying-detail screen (screen_identifying), so a rerun
-- of samples or sentiment_recent screens nothing twice. Keyed by the
-- screen's prompt; comment text never changes in Gerrit.
CREATE TABLE IF NOT EXISTS screens (
  id         TEXT NOT NULL,      -- '<change number>/<comment uuid>'
  screen_sha TEXT NOT NULL,      -- sha256 of SCREEN_SYSTEM + SCREEN_PROMPT
  flagged    INTEGER NOT NULL,
  PRIMARY KEY (id, screen_sha)) STRICT, WITHOUT ROWID;
"""


def open_scores(data_dir=store.DATA_DIR):
    return store.connect(os.path.join(data_dir, SENTIMENT_FILE), SCHEMA_SQL)


def _prompt_ids(db, sha, model=None):
    """Matching prompt_ids for `sha`, oldest first. When `model` is None,
    returns every prompt_id for `sha` so paid Haiku scores and new AGY scores
    are read together."""
    if model is not None:
        return [r[0] for r in db.execute(
            "SELECT prompt_id FROM prompts WHERE sha256=? AND model=? ORDER BY prompt_id ASC", (sha, model))]
    return [r[0] for r in db.execute(
        "SELECT prompt_id FROM prompts WHERE sha256=? ORDER BY prompt_id ASC", (sha,))]


def _active_prompt_model(db, sha):
    row = db.execute("SELECT model FROM prompts WHERE sha256=? ORDER BY prompt_id DESC LIMIT 1", (sha,)).fetchone()
    return row[0] if row else _sandbox.DEFAULT_MODEL


def score_week(week, data_dir=store.DATA_DIR, version=None, model=_sandbox.DEFAULT_MODEL, batch=50, jobs=4, limit=None,
               sandbox="auto"):
    """Score every comment of `week` not yet scored with the current prompt,
    saving each batch as it lands (so a stopped run resumes)."""
    model = _sandbox.resolve_model(model)
    rows = comment_rows(os.path.join(out_dir(data_dir), f"comments-{week}.jsonl"))
    definition = load_prompt(version)
    sha = prompt_sha(definition)
    db = open_scores(data_dir)
    hashes = {r["id"]: input_hash(render(r)) for r in rows}
    pids = [0, *_prompt_ids(db, sha)]
    have = {i for (i,) in db.execute(f"SELECT id FROM scores WHERE prompt_id IN ({','.join('?' * len(pids))})", pids)}
    todo = [r for r in rows if r["id"] not in have]
    if limit:
        todo = todo[:limit]
    triv = [r for r in todo if TRIVIAL.match(r["text"])]
    with db:
        db.executemany("INSERT OR REPLACE INTO scores VALUES (?,0,?,0,0,NULL)", [(r["id"], hashes[r["id"]]) for r in triv])
    todo = [r for r in todo if not TRIVIAL.match(r["text"])]
    print(f"{week}: {len(rows)} comments, {len(have)} already scored, {len(triv)} trivial, "
          f"{len(todo)} to score ({-(-len(todo) // batch)} calls, {jobs} at a time)", file=sys.stderr)
    pid = None
    if todo:
        with db:
            db.execute("INSERT OR IGNORE INTO prompts(version, sha256, model, text, created_at) VALUES (?,?,?,?,?)",
                       (version or PROMPT_VERSION, sha, model, definition, store.now_iso()))
        pid = db.execute("SELECT prompt_id FROM prompts WHERE sha256=? AND model=?", (sha, model)).fetchone()[0]

    def save(got, cost):
        with db:
            db.executemany("INSERT OR REPLACE INTO scores VALUES (?,?,?,?,?,?)",
                           [(i, pid, hashes[i], s, int(ai), why or None) for i, (s, ai, why) in got.items()])
    box = make_sandbox(sandbox, data_dir) if isinstance(sandbox, str) and todo else sandbox
    try:
        _, st = score_items(todo, definition, model, batch, jobs, save, sandbox=box)
    finally:
        if box is not sandbox:
            box.close()
    return st


def load_scores(week, data_dir=store.DATA_DIR, version=None, model=None, why=True):
    """{id: (score, ai, why)} for comments under the given prompt (across all
    models that scored this prompt hash unless `model` is set; newer prompt_id
    wins on ties). Without `why`, every tuple has '' for it and equal tuples
    are shared: scores have one decimal, so a million comments need a few dozen
    tuples (the published files never show the reason)."""
    definition = load_prompt(version)
    db = open_scores(data_dir)
    pids = [0, *_prompt_ids(db, prompt_sha(definition), model)]
    ph = ",".join("?" * len(pids))
    if why:
        return {i: (s, bool(ai), w) for i, s, ai, w in
                db.execute(f"SELECT id, score, ai, why FROM scores WHERE prompt_id IN ({ph}) ORDER BY prompt_id ASC",
                           pids)}
    shared = {}
    return {i: shared.setdefault((s, ai), (s, bool(ai), "")) for i, s, ai in
            db.execute(f"SELECT id, score, ai FROM scores WHERE prompt_id IN ({ph}) ORDER BY prompt_id ASC",
                       pids)}


def write_jsonl(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def read_jsonl(path):
    with open(path) as f:
        return [json.loads(l) for l in f if l.strip()]


def is_self_note(r):
    """The CL owner's comment that answers nobody else (a thread starter, or
    a reply in a thread only the owner has written in). Not part of any
    analysis: `collect` skips them, and `comment_rows` drops those in comment
    files collected before 2026-11-10."""
    return r.get("author_role") == "AUTHOR" and _target_kind(r) is None


def comment_rows(path, slim=False):
    """A comments-*.jsonl file's rows, without the owner's notes to self.
    `slim` drops the fields only scoring uses (`UNPUBLISHED`) and returns
    each row as a `Row`, read like the dict, with names and other repeated
    strings shared: a year of rows (800k) took 2.2 GB as dicts."""
    if not slim:
        return [r for r in read_jsonl(path) if not is_self_note(r)]
    rows = []
    with open(path) as f:
        for line in f:
            if not line.strip():
                continue
            d = json.loads(line)
            if is_self_note(d):
                continue
            r = Row()
            for k, v in d.items():
                if k in UNPUBLISHED:
                    continue
                if k in _SHARED_FIELDS and isinstance(v, str):
                    v = sys.intern(v)
                r[k] = v
            rows.append(r)
    return rows


def out_dir(data_dir=store.DATA_DIR):
    return os.path.join(data_dir, OUT_DIR)


# Row fields that no published file uses: the model's context, and details
# of the CL that only the scoring prompt shows.
UNPUBLISHED = ("context", "subject", "path", "cl_status", "author_org", "target_org", "n_ai_in_thread")
# A slimmed row (comment_rows): a slot per field collect writes and `week`;
# any other key still works (records.Record keeps it in a dict). Only set
# fields exist: "k" in row and row.get("k") behave as for the dict.
Row = record_type("Row", (), ("id", "host", "project", "cl", "uuid", "written_at", "author_role", "target_kind",
                              "text", "owner", "author", "author_name", "author_email", "target", "target_name",
                              "target_email", "target_is_ai", "week"))
_SHARED_FIELDS = frozenset(("host", "project", "author_role", "target_kind", "author_name", "author_email",
                            "target_name", "target_email"))


def week_rows(weeks, data_dir=store.DATA_DIR, cache=None):
    """Every row of the weeks' comment files (comments-<week>.jsonl), oldest
    week first, each with its `week`, slimmed (`comment_rows`). `cache`, a
    dict, keeps each week's rows so that steps sharing it read each file
    once (`publish`)."""
    out = []
    for w in weeks:
        if cache is not None and w in cache:
            rows = cache[w]
        else:
            rows = comment_rows(os.path.join(out_dir(data_dir), f"comments-{w}.jsonl"), slim=True)
            for r in rows:
                r["week"] = w
            if cache is not None:
                cache[w] = rows
        out.extend(rows)
    return out


# ---------------------------------------------------------------- whose comments

# Every public output comes in three versions, by the writer of each comment:
# Chromium committers (the default, which the page shows first), everyone, or
# everyone else. Spam and drive-by comments come from non-committers.
AUTHORS = ("committers", "everyone", "noncommitters")
DEFAULT_AUTHORS = "committers"


def authors_path(path, authors):
    """x.json for the default writers (committers), else x.<authors>.json."""
    if authors == DEFAULT_AUTHORS:
        return path
    base, ext = os.path.splitext(path)
    return f"{base}.{authors}{ext}"


def committer_accounts(data_dir=store.DATA_DIR):
    """{(host, account id)} of committers: accounts Gerrit let vote Code-Review
    when the listings were fetched (reviews.sqlite `committers`,
    docs/committers.md). Today's status stands in for the status when a
    comment was written."""
    db = sqlite3.connect(f"file:{os.path.join(data_dir, store.DERIVED_FILE)}?mode=ro", uri=True)
    try:
        if not store.has_table(db, "committers"):
            raise SystemExit("reviews.sqlite has no committers table: rerun `python3 -m cosh derive`")
        return {(h, a) for h, a in db.execute("SELECT host, account_id FROM committers WHERE is_committer = 1")}
    finally:
        db.close()


def committer_rows(rows, data_dir=store.DATA_DIR, committers=None):
    """The ids of the rows written by a committer. The writer is the row's
    `author` (rows collected with identities) or is looked up in
    reviews.sqlite: the CL owner for the owner's comments, else the
    comment's own account. A writer we can't place isn't a committer."""
    committers = committer_accounts(data_dir) if committers is None else committers
    out, need = set(), []
    for r in rows:
        if r.get("author") is not None:
            if (r["host"], r["author"]) in committers:
                out.add(r["id"])
        else:
            need.append(r)
    if need:
        db = sqlite3.connect(f"file:{os.path.join(data_dir, store.DERIVED_FILE)}?mode=ro", uri=True)
        cls = {(r["host"], r["cl"]) for r in need}
        owners = {(h, n): o for h, n, o in db.execute("SELECT host, change_number, owner_account FROM changes")
                  if (h, n) in cls}
        lo, hi = min(r["written_at"] for r in need), max(r["written_at"] for r in need)
        writers = {(h, n, c): a for h, n, c, a in db.execute(
            "SELECT host, change_number, comment_id, account_id FROM comments WHERE written_at BETWEEN ? AND ?",
            (lo, hi)) if (h, n) in cls}
        db.close()
        for r in need:
            a = owners.get((r["host"], r["cl"])) if r["author_role"] == "AUTHOR" else \
                writers.get((r["host"], r["cl"], r["uuid"]))
            if a is not None and (r["host"], a) in committers:
                out.add(r["id"])
    return out


def by_authors(rows, authors, data_dir=store.DATA_DIR, committers=None):
    """The rows written by `authors` (one of AUTHORS)."""
    if authors == "everyone":
        return list(rows)
    if authors not in AUTHORS:
        raise ValueError(f"authors must be one of {AUTHORS}, not {authors!r}")
    ids = committer_rows(rows, data_dir, committers)
    want = authors == "committers"
    return [r for r in rows if (r["id"] in ids) == want]


# ---------------------------------------------------------------- the public aggregate

GLOWING, ANGRY = 0.4, -0.3   # thresholds for "glowing" / "angry" comments
ROLL = 3                     # months pooled per trend point (centred rolling window)
MIN_MONTH = 0.5              # share of the median month's sampled comments to keep a month (drops partial months)
SUMMARY = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "summaries",
                       "sentiment_monthly.json")


def _wilson(k, n, z=1.96):
    if not n:
        return [0, 0]
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return [round(max(0, c - h), 5), round(c + h, 5)]


def _point(v):
    """Mean (95% CI) and shares glowing, angry and AI friction (Wilson 95%
    CIs) of [(score, ai, weight), ...]. A sampled comment weighs 1/rate, so
    a window that pools sampled and complete months counts each month at its
    true size; the intervals use the effective size (sum w)^2 / sum w^2,
    which is just n when the weights are equal."""
    n = len(v)
    tw = sum(x[2] for x in v)
    n_eff = tw * tw / sum(x[2] * x[2] for x in v)
    mean = sum(x[0] * x[2] for x in v) / tw
    sd = math.sqrt(sum(x[2] * (x[0] - mean) ** 2 for x in v) / tw * n_eff / max(1, n_eff - 1))
    share = lambda f: sum(x[2] for x in v if f(x)) / tw
    g, a, ai = share(lambda x: x[0] >= GLOWING), share(lambda x: x[0] <= ANGRY), share(lambda x: x[1])
    h = 1.96 * sd / math.sqrt(n_eff)
    return dict(n=n, mean=round(mean, 4), lo=round(mean - h, 4), hi=round(mean + h, 4),
                glowing=round(g, 4), glowing_ci=_wilson(g * n_eff, n_eff), angry=round(a, 4),
                angry_ci=_wilson(a * n_eff, n_eff), ai=round(ai, 4), ai_ci=_wilson(ai * n_eff, n_eff))


def full_months(weeks):
    """The calendar months ('2026-10') that lie wholly inside `weeks` (ISO
    weeks, oldest first)."""
    if not weeks:
        return set()
    start, end = week_bounds(weeks[0])[0], week_bounds(weeks[-1])[1]
    out, y, m = set(), int(start[:4]), int(start[5:7])
    while f"{y:04d}-{m:02d}" <= end[:7]:
        nxt = f"{y + m // 12:04d}-{m % 12 + 1:02d}-01 00:00:00"
        if f"{y:04d}-{m:02d}-01 00:00:00" >= start and nxt <= end:
            out.add(f"{y:04d}-{m:02d}")
        y, m = y + m // 12, m % 12 + 1
    return out


def trend(rows, scores, window=ROLL, rate=1.0, full_rows=(), full=frozenset()):
    """The monthly trend: for each whole month, its own figures and those of
    a centred `window` of months (two at the ends), substantive comments
    only. `rows` are a sample at `rate`; the months in `full` use every
    comment (`full_rows`) instead, and are marked `full`. Aggregate only:
    nothing is broken down by person or org."""
    by = defaultdict(list)
    n_trivial = missing = 0
    used = [(r, 1 / rate) for r in rows if r["written_at"][:7] not in full] + \
           [(r, 1.0) for r in full_rows if r["written_at"][:7] in full]
    for r, w in used:
        if r["id"] not in scores:
            missing += 1
            continue
        if TRIVIAL.match(r["text"]):
            n_trivial += 1
            continue
        s = scores[r["id"]]
        by[r["written_at"][:7]].append((s[0], s[1], w))
    sizes = sorted(sum(x[2] for x in v) for v in by.values())
    cut = MIN_MONTH * sizes[len(sizes) // 2] if sizes else 0
    months = [m for m in sorted(by) if sum(x[2] for x in by[m]) >= cut]
    h = window // 2
    out = []
    for i, m in enumerate(months):
        span = months[max(0, i - h):i + h + 1]
        out.append(dict(m=m, full=m in full, month=_point(by[m]), span=[span[0], span[-1]],
                        rolling=dict(_point([x for k in span for x in by[k]]), full=all(k in full for k in span))))
    return dict(window=window, months=out, n=sum(len(by[m]) for m in months), n_trivial=n_trivial,
                missing=missing)


def trend_rows(name, weeks=(), data_dir=store.DATA_DIR, cache=None):
    """The rows behind the trend: the sample set `name`, and every comment
    of `weeks` (fully scored weeks) for the months they wholly cover.
    `cache`: as for `week_rows`."""
    sample = comment_rows(os.path.join(out_dir(data_dir), f"comments-{name}.jsonl"), slim=True)
    months = full_months(list(weeks))
    rows = [r for r in week_rows(weeks, data_dir, cache) if r["written_at"][:7] in months]
    return sample, rows, months


def trend_span(t, weeks, data_dir):
    """The page's data span (cosh.data_span): from the trend's first
    month to the end of the newest fully scored week (or of the trend's
    last month, with no such week)."""
    months = [x["m"] for x in t["months"]]
    if not months and not weeks:
        return None
    first = f"{months[0]}-01" if months else week_bounds(weeks[0])[0]
    if weeks:
        end = week_bounds(weeks[-1])[1]
    else:
        y, m = map(int, months[-1].split("-"))
        end = f"{y + m // 12}-{m % 12 + 1:02d}-01"
    return data_span.of_data(first, end, sources=("gerrit",), data_dir=data_dir)


def write_summary(name, data_dir=store.DATA_DIR, version=None, out=None, authors=DEFAULT_AUTHORS,
                  weeks=(), loaded=None, scores=None, committers=None):
    """summaries/sentiment_monthly.json (or its .<authors> version) from a
    scored sample set, with every comment for the months that `weeks` (fully
    scored) wholly cover, counting only comments written by `authors`."""
    sample, rows, months = loaded or trend_rows(name, weeks, data_dir)
    m = re.search(r"(\d+(?:\.\d+)?)pct", name)
    rate = float(m.group(1)) / 100 if m else None
    if committers is None and authors != "everyone":
        committers = committer_accounts(data_dir)
    t = trend(by_authors(sample, authors, data_dir, committers), scores or load_scores(None, data_dir, version),
              rate=rate or 1.0, full_rows=by_authors(rows, authors, data_dir, committers), full=months)
    model_name = _active_prompt_model(open_scores(data_dir), prompt_sha(load_prompt(version)))
    doc = dict(generated_at=store.now_iso(), prompt=version or PROMPT_VERSION, model=model_name, sample=name,
               rate=rate, full_weeks=[weeks[0], weeks[-1]] if weeks else None, authors=authors,
               thresholds=dict(glowing=GLOWING, angry=ANGRY), **t, data_span=trend_span(t, weeks, data_dir))
    out = out or authors_path(SUMMARY, authors)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w") as f:
        json.dump(doc, f, indent=1)
        f.write("\n")
    return out, doc


# ---------------------------------------------------------------- the praise leaderboard

PRAISE_SUMMARY = os.path.join(os.path.dirname(SUMMARY), "sentiment_praise.json")


def is_praise(row, scores):
    """A glowing comment (score >= GLOWING, specific appreciation or
    stronger). The model's score alone decides: a word list missed about 8%
    of glowing comments ("I really like this", "Nifty!", emoji), so it was
    dropped on 2026-11-07."""
    s = scores.get(row["id"])
    return s is not None and s[0] >= GLOWING


NET_SCALE = 5.0      # a net praise total this large gets the full pill colour on the page


def periods(weeks):
    """The page's date choices over `weeks` (ISO weeks, oldest first): "all",
    each calendar year ("2026") and each calendar month ("2026-10"). A week
    belongs to the month and year of its Thursday, as on the page. Each maps to
    its weeks, oldest first."""
    out = {"all": list(weeks)}
    for w in weeks:
        y, n = w.split("-W")
        t = date.fromisocalendar(int(y), int(n), 4)
        out.setdefault(f"{t.year}", []).append(w)
        out.setdefault(f"{t.year}-{t.month:02d}", []).append(w)
    return out


class ScreenCache:
    """A `screen_first` cache kept in sentiment.sqlite's `screens` table:
    reads every verdict for the current screen prompt once, writes new ones
    as they come."""

    def __init__(self, data_dir=store.DATA_DIR):
        self.db = open_scores(data_dir)
        self.sha = hashlib.sha256((SCREEN_SYSTEM + "\n" + SCREEN_PROMPT).encode()).hexdigest()
        self.seen = {i: bool(f) for i, f in self.db.execute(
            "SELECT id, flagged FROM screens WHERE screen_sha = ?", (self.sha,))}

    def __contains__(self, i):
        return i in self.seen

    def __getitem__(self, i):
        return self.seen[i]

    def __setitem__(self, i, flagged):
        self.seen[i] = bool(flagged)
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO screens VALUES (?,?,?)", (i, self.sha, int(bool(flagged))))

    def __len__(self):
        return len(self.seen)


def screen_first(pool, n, text, sandbox, cache, batch=30):
    """The first `n` ids of `pool` (in order) that `screen_identifying` passes.
    Ids not yet in `cache` are screened `batch` at a time, ahead of need;
    cache[id] is True when flagged, so a run can share it across periods and
    groups and never screen a comment twice. Returns (kept, how many of the
    ids looked at were flagged)."""
    kept, flagged = [], 0
    for k, i in enumerate(pool):
        if i not in cache:
            chunk = [x for x in pool[k:] if x not in cache][:batch]
            keys = {f"C{j}": x for j, x in enumerate(chunk)}
            hit = screen_identifying([(key, text(x)) for key, x in keys.items()], sandbox)
            for key, x in keys.items():
                cache[x] = key in hit
        if cache[i]:
            flagged += 1
        else:
            kept.append(i)
            if len(kept) >= n:
                break
    return kept, flagged


def _need_identities(rows):
    if rows and "author" not in rows[0]:
        raise SystemExit("these comment files have no identities: collect them with "
                         "`python3 -m cosh.sentiment collect`")


def net_praise(weeks, scores, data_dir=store.DATA_DIR, authors=DEFAULT_AUTHORS, rows=None, committers=None):
    """Net praise per person, over all `weeks`, each calendar year and each
    calendar month (`periods`): the
    scores of the praise comments they gave (or received), plus the scores of
    the grumpy ones (score <= ANGRY, so these subtract); neutral comments
    count for nothing. Human to human, written by `authors`. `rows`: the
    weeks' rows (`week_rows`), already read.

    Ground rule 5 (2026-11-07): grumpiness may lower a net total, but only
    positive totals are published, summed per period, so no figure shows
    anyone's negative tone on its own. Each entry: email, name, score (the
    net total) and praise (how many praise comments)."""
    rows = week_rows(weeks, data_dir) if rows is None else rows
    _need_identities(rows)
    # Only the comments that count for someone: praise or grumpy, human to human.
    used = []
    for r in by_authors(rows, authors, data_dir, committers):
        s = scores.get(r["id"])
        if s is None or _target_kind(r) != "person":
            continue
        writer, recipient = r.get("author_email"), r.get("target_email")
        if not writer or not recipient:
            continue
        praised = s[0] >= GLOWING                # is_praise
        if not praised and s[0] > ANGRY:
            continue                             # neutral: counts for nothing
        used.append((r["week"], writer, r.get("author_name") or writer, recipient,
                     r.get("target_name") or recipient, s[0], praised))
    out = {}
    for period, ws in periods(weeks).items():
        ws = set(ws)
        total = {k: defaultdict(float) for k in ("given", "received")}
        count = {k: defaultdict(int) for k in ("given", "received")}
        names = {}
        for week, writer, wname, recipient, rname, sc, praised in used:
            if week not in ws:
                continue
            names[writer] = wname
            names[recipient] = rname
            for k, e in (("given", writer), ("received", recipient)):
                total[k][e] += sc
                count[k][e] += praised
        out[period] = {k: sorted((dict(email=e, name=names[e], score=round(v, 2), praise=count[k][e])
                                  for e, v in total[k].items() if round(v, 2) > 0),
                                 key=lambda x: (-x["score"], x["name"])) for k in total}
    return out


def praise(weeks, data_dir=store.DATA_DIR, version=None, authors=DEFAULT_AUTHORS, rows=None, scores=None,
           committers=None):
    """Praise given and received per person and week, from human to human,
    counting only praise written by `authors`, plus the net praise boards
    (`net_praise`). `rows` (`week_rows`), `scores` (`load_scores`) and
    `committers` (`committer_accounts`) may be passed in when already loaded.

    Ground rule 5 allows naming people for praise, never for negative tone:
    the names come from the comment files' identities (`cosh.sentiment
    collect`), and only praise comments are counted here. Until 2026-11-15
    this collected every week from NoteDb again to attach names to praise
    only; the files have carried identities since 2026-11-12."""
    scores = load_scores(None, data_dir, version) if scores is None else scores
    if rows is None:
        for w in weeks:
            p = os.path.join(out_dir(data_dir), f"comments-{w}.jsonl")
            if not os.path.exists(p):
                raise SystemExit(f"{w}: collect and score the week first ({p} is missing)")
        rows = week_rows(weeks, data_dir)
    _need_identities(rows)
    if committers is None and authors != "everyone":
        committers = committer_accounts(data_dir)
    unscored = defaultdict(int)
    for r in rows:
        if r["id"] not in scores and not TRIVIAL.match(r["text"]):
            unscored[r["week"]] += 1
    counts, people = defaultdict(lambda: [0, 0]), {}
    for r in by_authors(rows, authors, data_dir, committers):
        if _target_kind(r) != "person" or not is_praise(r, scores):
            continue                     # praise for an AI, an owner's own note, or not praise
        for email, name, k in ((r.get("author_email"), r.get("author_name"), 0),
                               (r.get("target_email"), r.get("target_name"), 1)):
            if not email:
                continue
            people[email] = name or email
            counts[(r["week"], email)][k] += 1
    model_name = _active_prompt_model(open_scores(data_dir), prompt_sha(load_prompt(version)))
    return dict(generated_at=store.now_iso(), prompt=version or PROMPT_VERSION, model=model_name,
                weeks=[weeks[0], weeks[-1]], authors=authors, threshold=GLOWING, angry=ANGRY, net_scale=NET_SCALE,
                coverage=[dict(week=w, unscored=unscored[w]) for w in weeks], people=dict(sorted(people.items())),
                weekly=[dict(week=w, email=e, given=g, received=r) for (w, e), (g, r) in sorted(counts.items())],
                net=net_praise(weeks, scores, data_dir, authors, rows, committers))


# ---------------------------------------------------------------- sample comments

SAMPLES_SUMMARY = os.path.join(os.path.dirname(SUMMARY), "sentiment_samples.json")
GERRIT = "https://chromium-review.googlesource.com"
PRAISE_SAMPLE, GRUMPY_SAMPLE = 0.5, -0.6   # score bounds for sample comments (+0.8 is rare: 3 in 8 weeks)
SAMPLE_CHARS = 400                          # longer comments aren't sampled
_LINKY = re.compile(r"https?://|www\.|@\w|\b\w+@\w")


def comment_url(project, number, uuid):
    """Gerrit link to a praise comment. Always https on GERRIT; the parts are
    percent-encoded, since the uuid comes from NoteDb (SECURITY.md)."""
    from urllib.parse import quote
    return f"{GERRIT}/c/{quote(project, safe='/')}/+/{int(number)}/comment/{quote(uuid, safe='')}/"


SCREEN_SYSTEM = "You check code-review comments for anything that identifies a person."
SCREEN_PROMPT = """Each item below is a code-review comment. List the ids of the items that
identify a person: a name or first name, a username, handle or email, or a
detail that points to who wrote or received the comment (a team, a company, a
named product owned by one person, a CL or bug number). Also list items that
accuse anyone of misconduct, dishonesty, fraud or bad faith, or that point at
a specific ticket, bug or report. Code identifiers (function, class, file and
flag names) don't count. When unsure, list it.
Return JSON only: {"flagged": ["C0", ...]}."""
SCREEN_SCHEMA = {"type": "object", "properties": {"flagged": {"type": "array", "items": {"type": "string"}}},
                 "required": ["flagged"]}


def screen_identifying(items, sandbox, model=_sandbox.DEFAULT_MODEL):
    """The keys of [(key, text)] that identify a person, from one sandboxed,
    tool-less call (SECURITY.md). Only keys that were sent count; a reply that
    doesn't parse flags everything."""
    sent = {k for k, _ in items}
    prompt = SCREEN_PROMPT + "\n\n" + "\n\n".join(f"### {k}\n{t}" for k, t in items)
    args = agy_args(model, SCREEN_SCHEMA, SCREEN_SYSTEM)
    try:
        p = sandbox.run(args, prompt, system=SCREEN_SYSTEM)
    except TypeError:   # test FakeSandbox / ScreenSandbox with 2-arg run(args, prompt)
        p = sandbox.run(args, prompt)
    try:
        d, _ = _sandbox.parse_output(p.stdout, default_model=model)
        if d.get("is_error"):
            return set(sent)
        out = d.get("structured_output") or {}
        return {k for k in out.get("flagged", []) if k in sent}
    except (ValueError, AttributeError, TypeError):
        return set(sent)


def _target_kind(r):
    """Rows written before target_kind existed (2026-11-05) have target_is_ai."""
    if "target_kind" in r:
        return r["target_kind"]
    return "ai" if r.get("target_is_ai") else "person" if r.get("target") else None


def _draw(ids, seed):
    """Deterministic shuffle of comment ids."""
    return sorted(ids, key=lambda i: hashlib.sha256(f"{seed}/{i}".encode()).hexdigest())


def samples(weeks, data_dir=store.DATA_DIR, version=None, n=10, seed="2026-11", sandbox="auto",
            authors=DEFAULT_AUTHORS, screened=None, rows=None, scores=None, committers=None):
    """The most extreme praise (highest scores) and grumpy comments (lowest
    scores, not flagged as AI friction) written by `authors` in fully scored
    weeks, for each of the page's periods (`periods`). Ties are broken by a
    deterministic shuffle (`seed`), so reruns pick the same comments.
    `screened` is a `screen_first` cache to share between calls; `rows`,
    `scores` and `committers` may be passed in when already loaded (`praise`).

    Ground rule 5: praise comes with names and a Gerrit link; grumpy comments
    come with their text, score and month only, and only when a sandboxed
    screen finds nothing in them that identifies anyone."""
    scores = load_scores(None, data_dir, version) if scores is None else scores
    rows = week_rows(weeks, data_dir) if rows is None else rows
    rows = {r["id"]: r for r in rows if r["id"] in scores and len(r["text"]) <= SAMPLE_CHARS}
    rows = {r["id"]: r for r in by_authors(rows.values(), authors, data_dir, committers)}
    praise_all = sorted(_draw([i for i, r in rows.items() if scores[i][0] >= PRAISE_SAMPLE and is_praise(r, scores)
                               and _target_kind(r) == "person"], seed), key=lambda i: -scores[i][0])
    # AI-friction comments have their own section (cosh.sentiment_recent), so
    # the grumpy samples are the rest.
    grumpy_all = sorted(_draw([i for i, r in rows.items() if scores[i][0] <= GRUMPY_SAMPLE and not scores[i][1]
                               and not _LINKY.search(r["text"])], seed), key=lambda i: scores[i][0])
    cache = {} if screened is None else screened
    box = make_sandbox(sandbox, data_dir) if isinstance(sandbox, str) else sandbox
    picked = {}
    try:
        for key, ws in periods(weeks).items():
            ws = set(ws)
            grumpy, _ = screen_first([i for i in grumpy_all if rows[i]["week"] in ws], n,
                                     lambda i: rows[i]["text"], box, cache, 3 * n)
            picked[key] = ([i for i in praise_all if rows[i]["week"] in ws][:n], grumpy)
    finally:
        if box is not sandbox:
            box.close()

    # Names: from the week files' identities (`cosh.sentiment collect`),
    # else by collecting the praise comments' weeks again with only them kept.
    want = {i for p, _ in picked.values() for i in p}
    who = {i: rows[i] for i in want if rows[i].get("author_email")}
    if len(who) < len(want):
        db = sqlite3.connect(f"file:{os.path.join(data_dir, store.DERIVED_FILE)}?mode=ro", uri=True)
        names = {(h, a): (e, nm) for h, a, e, nm in db.execute("SELECT host, account_id, email, name FROM accounts")}
        ids = {}
        for w in sorted({rows[i]["week"] for i in want - set(who)}):
            collect(w, data_dir, keep=(want - set(who)).__contains__,
                    annotate=lambda row, x: ids.__setitem__(row["id"], x))
        for i, x in ids.items():
            a = names.get((x["host"], x["author"]), (None, None))
            t = names.get((x["host"], x["target"]), (None, None))
            who[i] = dict(author_email=a[0], author_name=a[1], target_email=t[0], target_name=t[1])

    def praise_item(i):
        r, x = rows[i], who[i]
        return dict(text=r["text"], score=scores[i][0], date=r["written_at"][:10],
                    writer=x.get("author_name") or x.get("author_email"),
                    recipient=x.get("target_name") or x.get("target_email"),
                    url=comment_url(r["project"], r["cl"], r["uuid"]))
    out = {key: dict(praise=[praise_item(i) for i in p if i in who],
                     grumpy=[dict(text=rows[i]["text"], score=scores[i][0], month=rows[i]["written_at"][:7]) for i in g])
           for key, (p, g) in picked.items()}
    return dict(generated_at=store.now_iso(), prompt=version or PROMPT_VERSION, weeks=[weeks[0], weeks[-1]],
                authors=authors, praise_min=PRAISE_SAMPLE, grumpy_max=GRUMPY_SAMPLE, periods=out)


# What the Review Tone page shows: the newest year of fully scored weeks
# (scored_weeks), and the scored sample behind the long trend. `publish`
# writes every file from these, so new scored weeks reach the page by
# themselves (D3, docs/data-architecture.md).
PUBLISHED_YEAR = 52
PUBLISHED_SAMPLE = "sample-5pct"


def missing_weeks(data_dir=store.DATA_DIR):
    """Fetched weeks (reviews.sqlite's meta) from the oldest comments-<week>
    file on that have no file yet."""
    have = sorted(f[len("comments-"):-len(".jsonl")] for f in os.listdir(out_dir(data_dir))
                  if re.fullmatch(r"comments-\d{4}-W\d{2}\.jsonl", f))
    db = sqlite3.connect(f"file:{os.path.join(data_dir, store.DERIVED_FILE)}?mode=ro", uri=True)
    fetched = {w for (v,) in db.execute("SELECT v FROM meta WHERE k = 'fetched_weeks'") for w in json.loads(v or "[]")}
    return sorted(w for w in fetched if have and w > have[0] and w not in have)


def scored_weeks(n=PUBLISHED_YEAR, data_dir=store.DATA_DIR, version=None, model=None, cache=None, scores=None):
    """'<first>:<last>': the newest run of up to `n` consecutive weeks whose
    comment files (comments-<week>.jsonl) are fully scored with the current
    prompt. Raises if no week is. `cache` keeps the rows read of the weeks
    in the run (`week_rows`); `scores` (`load_scores`) saves reading them."""
    names = sorted(f[len("comments-"):-len(".jsonl")] for f in os.listdir(out_dir(data_dir))
                   if re.fullmatch(r"comments-\d{4}-W\d{2}\.jsonl", f))
    if not names:
        raise SystemExit("no scored weeks: run `cosh.sentiment collect` and `score` first")
    if scores is not None:
        have = scores
    else:
        db = open_scores(data_dir)
        pids = [0, *_prompt_ids(db, prompt_sha(load_prompt(version)), model)]
        have = {i for (i,) in db.execute(
            f"SELECT id FROM scores WHERE prompt_id IN ({','.join('?' * len(pids))})", pids)}
    run = []
    for w in reversed(names):
        if run and weeks_in(f"{w}:{run[-1]}") != [w, run[-1]]:
            break                       # a gap: the run ends
        if not all(r["id"] in have for r in week_rows([w], data_dir, cache)):
            if cache is not None:
                cache.pop(w, None)      # not published: don't hold it
            if run:
                break
            continue                    # the newest weeks may not be scored yet
        run.append(w)
        if len(run) == n:
            break
    if not run:
        raise SystemExit("no fully scored week")
    return f"{run[-1]}:{run[0]}"


def _dump(path, doc, compact=False):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        if compact:
            json.dump(doc, f, ensure_ascii=False, separators=(",", ":"))
        else:
            json.dump(doc, f, indent=1, ensure_ascii=False)
        f.write("\n")


class Loaded:
    """What the publishing steps read, loaded once and shared by every step
    and writer group: the scores, the committers and each week's rows."""

    def __init__(self, data_dir=store.DATA_DIR, version=None):
        self.data_dir, self.version = data_dir, version
        self.scores = load_scores(None, data_dir, version, why=False)
        self.weeks = {}               # week -> rows (`week_rows`)
        self._committers = None

    def rows(self, weeks):
        return week_rows(weeks, self.data_dir, self.weeks)

    @property
    def committers(self):
        if self._committers is None:
            self._committers = committer_accounts(self.data_dir)
        return self._committers


def step_summary(name, weeks, groups=AUTHORS, out=None, ld=None, version=None):
    ld = ld or Loaded(version=version)
    loaded = trend_rows(name, weeks, ld.data_dir, ld.weeks)
    for g in groups:
        p, doc = write_summary(name, ld.data_dir, version=version, out=out, authors=g, weeks=weeks,
                               loaded=loaded, scores=ld.scores,
                               committers=None if g == "everyone" else ld.committers)
        print(f"{g}: {len(doc['months'])} months, {doc['n']} substantive comments, {doc['missing']} unscored "
              f"-> {p}", file=sys.stderr)


def step_praise(weeks, groups=AUTHORS, out=None, ld=None, version=None):
    ld = ld or Loaded(version=version)
    for w in weeks:
        p = os.path.join(out_dir(ld.data_dir), f"comments-{w}.jsonl")
        if w not in ld.weeks and not os.path.exists(p):
            raise SystemExit(f"{w}: collect and score the week first ({p} is missing)")
    rows = ld.rows(weeks)
    for g in groups:
        doc = praise(weeks, ld.data_dir, version, authors=g, rows=rows, scores=ld.scores,
                     committers=None if g == "everyone" else ld.committers)
        path = out or authors_path(PRAISE_SUMMARY, g)
        _dump(path, doc)
        gaps = [c for c in doc["coverage"] if c["unscored"]]
        print(f"{g}: {len(doc['people'])} people, {sum(r['given'] for r in doc['weekly'])} praise comments "
              f"-> {path}" + (f"; NOT fully scored: {gaps}" if gaps else ""), file=sys.stderr)


def step_samples(weeks, groups=AUTHORS, out=None, ld=None, version=None, sandbox="auto", screened=None):
    ld = ld or Loaded(version=version)
    screened = ScreenCache(ld.data_dir) if screened is None else screened
    rows = ld.rows(weeks)
    box = make_sandbox(sandbox, ld.data_dir) if isinstance(sandbox, str) else sandbox
    try:
        for g in groups:
            doc = samples(weeks, ld.data_dir, version, sandbox=box, authors=g, screened=screened, rows=rows,
                          scores=ld.scores, committers=None if g == "everyone" else ld.committers)
            path = out or authors_path(SAMPLES_SUMMARY, g)
            _dump(path, doc)
            print(f"{g}: {len(doc['periods'])} periods, {len(screened)} comments screened so far -> {path}",
                  file=sys.stderr)
    finally:
        if box is not sandbox:
            box.close()


def publish(weeks, sample, prompt=None, sandbox="auto"):
    """Every published Review Tone file, from one range of fully scored
    weeks: the trend (sample plus those weeks), praise boards, samples, the
    per-period detail and the lookup list. Screening verdicts are cached in
    sentiment.sqlite, so a rerun costs no model calls for comments already
    screened. `weeks` is a range ('<first>:<last>') or None for the newest
    year of fully scored weeks (`scored_weeks`).

    Every step and writer group shares one load of the scores and of each
    week's rows (`Loaded`), so each comment file is read once."""
    from . import memcap, sentiment_people, sentiment_recent
    memcap.join()                     # about 1 GB: share the cap (AGENTS.md)
    t0 = time.time()
    ld = Loaded(version=prompt)
    if weeks is None:
        weeks = scored_weeks(version=prompt, data_dir=ld.data_dir, cache=ld.weeks, scores=ld.scores)
    print(f"publish: weeks {weeks}", file=sys.stderr)
    ws = weeks_in(weeks)
    lap = lambda what: print(f"  {what}: {time.time() - t0:.0f}s", file=sys.stderr)
    step_summary(sample, ws, ld=ld, version=prompt)
    lap("summary")
    step_praise(ws, ld=ld, version=prompt)
    lap("praise")
    screened = ScreenCache(ld.data_dir)
    box = make_sandbox(sandbox, ld.data_dir)
    try:
        step_samples(ws, ld=ld, version=prompt, sandbox=box, screened=screened)
        lap("samples")
        sentiment_recent.write_all(ws, ld=ld, version=prompt, sandbox=box, screened=screened)
        lap("recent")
    finally:
        box.close()
    sentiment_people.write_lookup(ws, ld.rows(ws))
    lap("lookup")


def main(argv):
    import argparse
    ap = argparse.ArgumentParser(prog="python3 -m cosh.sentiment")
    ap.add_argument("step", choices=["collect", "score", "summary", "praise", "samples", "publish"])
    ap.add_argument("--week", default=None,
                    help="a week or a range, e.g. 2026-W37:2026-W44 (default 2026-W44; publish: "
                         "the newest year of fully scored weeks)")
    ap.add_argument("--sample", type=float, default=None,
                    help="collect: a deterministic sample at this rate over --week's range, written as "
                         "comments-<name>.jsonl; score/summary: use with --name")
    ap.add_argument("--name", default=None, help="name of a sample set, e.g. sample-5pct")
    ap.add_argument("--full-weeks", default=None,
                    help="summary: fully scored weeks, e.g. 2025-W45:2026-W44; the months they wholly cover "
                         "use every comment instead of the sample")
    ap.add_argument("--prompt", default=None, help=f"prompt version (default {PROMPT_VERSION})")
    ap.add_argument("--model", default=_sandbox.DEFAULT_MODEL,
                    help=f"AGY Gemini model for scoring (default {_sandbox.DEFAULT_MODEL})")
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--sandbox", choices=["auto", "bwrap", "none"], default="auto",
                    help="jail for headless agy (SECURITY.md): auto = bubblewrap if it works here")
    ap.add_argument("--batch", type=int, default=50)
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--authors", choices=AUTHORS + ("all",), default="all",
                    help="summary, praise, samples: whose comments count; 'all' writes one file for each")
    ap.add_argument("--out", default=None)
    ap.add_argument("--missing", action="store_true",
                    help="collect: every fetched week (reviews.sqlite) since the oldest week file that has no "
                         "comments-<week>.jsonl yet; what `cosh update` runs")
    a = ap.parse_args(argv)
    if a.out and a.authors == "all":
        ap.error("--out needs one --authors group")
    groups = AUTHORS if a.authors == "all" else (a.authors,)
    t0 = time.time()
    if a.step == "publish":
        return publish(a.week, a.name or PUBLISHED_SAMPLE, a.prompt, a.sandbox)
    weeks = weeks_in(a.week or "2026-W44")
    if a.step == "collect" and a.missing:
        weeks = missing_weeks()
        print(f"collect: {len(weeks)} new weeks {weeks[:1]}..{weeks[-1:]}", file=sys.stderr)
    if a.step == "collect":
        # Always with identities, so comments-<name>.jsonl has one writer and
        # one format: per-person steps need them, the others ignore them.
        from .sentiment_people import Identities
        ann = Identities()
        if a.sample:
            start, end = week_bounds(weeks[0])[0], week_bounds(weeks[-1])[1]
            rows = collect(None, start=start, end=end, keep=lambda i: in_sample(i, a.sample), annotate=ann)
            sets = [(a.name or f"sample-{a.sample:g}", rows)]
        else:
            sets = [(w, collect(w, annotate=ann)) for w in weeks]
        for name, rows in sets:
            p = os.path.join(out_dir(), f"comments-{name}.jsonl")
            write_jsonl(p, rows)
            print(f"{len(rows)} comments -> {p} ({time.time() - t0:.0f}s)", file=sys.stderr)
    elif a.step == "score":
        for name in ([a.name] if a.name else weeks):
            st = score_week(name, version=a.prompt, model=a.model, jobs=a.jobs, batch=a.batch, limit=a.limit,
                            sandbox=a.sandbox)
            print(f"{name}: scored {st['n']} in {st['calls']} calls, {st['tokens']} tokens, ${st['usd']:.2f} "
                  f"API-equivalent, {time.time() - t0:.0f}s", file=sys.stderr)
    elif a.step == "samples":
        step_samples(weeks, groups, a.out, version=a.prompt, sandbox=a.sandbox)
    elif a.step == "praise":
        step_praise(weeks, groups, a.out, version=a.prompt)
    else:
        if not a.name:
            ap.error("summary needs --name (a scored sample set)")
        step_summary(a.name, weeks_in(a.full_weeks) if a.full_weeks else [], groups, a.out, version=a.prompt)


if __name__ == "__main__":
    main(sys.argv[1:])
