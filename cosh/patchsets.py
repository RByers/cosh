"""Patch-set commits of reviewed CLs, fetched over git with their file contents.

Every patch set of a Gerrit change is a commit at refs/changes/NN/N/<ps>. We
fetch them into data/private/git/chromium-patchsets.git as
refs/patchsets/<N>/<ps>. That repo borrows chromium/src `main` from the shared
clone (~/cache/chromium) through git alternates, so `main`'s tip goes
out as the "have" and the server sends commits, trees and the blobs that never
landed. Measured 2026-11-07 (docs/plan.md): 72 s per 1,000 CLs.

Load rules (AGENTS.md): one fetch at a time (or the user-approved --jobs)
under the extract lock, backing off together on HTTP 429, at least
1 s between fetches, glob refspecs per CL (never ls-remote), no blob fetches
by id, GIT_NO_LAZY_FETCH=1.

The server excludes only what is in each patch set's parent tree, so it also
re-sends blobs and trees that landed on `main` later. So fetches go first
into a staging repo on the main disk (STAGING, not /protected, where nothing
written is ever freed), whose alternates are the shared clone and the
patch-set repo. `publish` then packs the staged packs into one with
`pack-objects --stdin-packs --local`, which drops every object either repo
already holds (nothing is lost: they are there), copies that one pack into
the patch-set repo, verifies it, moves the refs and deletes the staging repo.
A run publishes once at the end, or every `stage_bytes` of staged packs in
a big fetch, so the repo gains one pack per weekly run. The packs are merged
by hand once a year, in groups (scripts/patchsets_chunked_repack.sh).
"""

import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import time

from . import store
from .contact import git_config, git_env

GIT_URL = "https://chromium.googlesource.com/chromium/src.git"
SHARED_OBJECTS = os.path.expanduser("~/cache/chromium/objects")
DONE_FILE = "cosh-fetched.txt"  # CLs fetched, including any that had no refs
MERGED_FILE = "cosh-merged.txt"  # in staging: the pack merge_staged made

REPO_CONFIG = {
    "gc.auto": "0",
    "maintenance.auto": "false",
    "log.mailmap": "false",
    "core.logAllRefUpdates": "false",
    # Our own refs make no useful haves (main's tip covers each parent) and
    # with millions of them the post-fetch connectivity walk would dominate.
    # Hidden, the check still walks every new object down to main.
    "fetch.hideRefs": "refs/patchsets/",
    # Parallel fetches (--jobs) take turns appending to the reftable stack;
    # wait for the lock rather than fail the fetch.
    "reftable.lockTimeout": "60000",
    # Local unpacking threads per fetch, so 8 parallel fetches stay polite on
    # a shared machine. `repack` sets its own.
    "pack.threads": "2",
}


def default_repo():
    return os.path.join(store.DATA_DIR, "git", "chromium-patchsets.git")


def default_staging():
    """On the main disk: data/private/ is, the patch-set repo is a link into
    /protected (DATA.md)."""
    return os.path.join(store.DATA_DIR, "git", "chromium-patchsets-staging.git")


STAGING_CONFIG = {
    # Alternates' refs are the haves a fetch sends and the stopping points of
    # its connectivity check. List only branch heads: the shared clone's
    # main, as the patch-set repo sends now, never the patch-set repo's
    # millions of refs/patchsets/ (it has no heads).
    "core.alternateRefsPrefixes": "refs/heads/",
    # Keep every fetch as a pack, never loose objects, so `publish` can merge
    # them by pack name without walking history.
    "fetch.unpackLimit": "1",
    "transfer.unpackLimit": "1",
}


def git(git_dir, *args, input=None, check=True, network=False):
    extra = git_config() if network else []
    env = {**os.environ, "GIT_NO_LAZY_FETCH": "1", **(git_env() if network else {})}
    return subprocess.run(["git", "-C", git_dir, *extra, *args], input=input, text=True,
                          capture_output=True, check=check, env=env)


def init_repo(git_dir, shared=SHARED_OBJECTS):
    if not os.path.isdir(git_dir):
        os.makedirs(os.path.dirname(git_dir), exist_ok=True)
        subprocess.run(["git", "init", "-q", "--bare", "--ref-format=reftable", git_dir], check=True)
    alt = os.path.join(git_dir, "objects", "info", "alternates")
    if not os.path.exists(alt):
        with open(alt, "w") as f:
            f.write(shared + "\n")
    for k, v in REPO_CONFIG.items():
        git(git_dir, "config", k, v)
    return git_dir


def init_staging(staging, git_dir, shared=SHARED_OBJECTS):
    """The staging repo: like the patch-set repo, borrowing from both the
    shared clone and the patch-set repo."""
    if not os.path.isdir(staging):
        os.makedirs(os.path.dirname(staging), exist_ok=True)
        subprocess.run(["git", "init", "-q", "--bare", "--ref-format=reftable", staging], check=True)
    with open(os.path.join(staging, "objects", "info", "alternates"), "w") as f:
        f.write(shared + "\n" + os.path.join(os.path.abspath(git_dir), "objects") + "\n")
    for k, v in {**REPO_CONFIG, **STAGING_CONFIG}.items():
        git(staging, "config", k, v)
    return staging


def refspecs(n):
    nn = f"{n % 100:02d}"
    return f"+refs/changes/{nn}/{n}/*:refs/patchsets/{n}/*\n^refs/changes/{nn}/{n}/meta\n"


# The approved range is config/approved.json's "patchsets" (cosh/approved.py):
# reviewed CLs closed (or, if open, last updated) in [since, until).
# reviews.sqlite reaches back to 2017, and patch sets of older CLs are not
# approved, so a plain rerun must not select them.
APPROVED_SINCE = "2023-06-26"   # the default for callers that pass none


def reviewed_cls(derived_path, project="chromium/src", branch="main", since=APPROVED_SINCE, until="9999"):
    """[(change_number, patchsets)] for CLs with a comment from a human other
    than the owner, closed (else last updated) on or after `since` and
    before `until`, newest first."""
    db = sqlite3.connect(f"file:{derived_path}?mode=ro", uri=True)
    return db.execute(
        """SELECT ch.change_number, coalesce(ch.patchsets, 1) FROM changes ch
           WHERE ch.project = ? AND ch.branch = ? AND coalesce(ch.closed_at, ch.updated_at) >= ?
             AND coalesce(ch.closed_at, ch.updated_at) < ? AND EXISTS (
             SELECT 1 FROM comments cm
             LEFT JOIN accounts a ON a.host = cm.host AND a.account_id = cm.account_id
             WHERE cm.host = ch.host AND cm.change_number = ch.change_number
               AND cm.account_id != ch.owner_account AND coalesce(a.is_bot, 0) = 0)
           ORDER BY coalesce(ch.closed_at, ch.updated_at) DESC, ch.change_number DESC""",
        (project, branch, since, until)).fetchall()


def batches(cls, max_cls=1000, max_ps=5000):
    """Split [(n, patchsets)] into fetches of at most max_cls CLs and max_ps
    patch sets (a CL bigger than max_ps goes alone)."""
    out, cur, ps = [], [], 0
    for n, p in cls:
        if cur and (len(cur) >= max_cls or ps + p > max_ps):
            out.append(cur)
            cur, ps = [], 0
        cur.append((n, p))
        ps += p
    if cur:
        out.append(cur)
    return out


def fetched(git_dir):
    """{CL: patch sets fetched}. DONE_FILE lines are "N P" (fetched when the
    CL had P patch sets) or, from before 2026-11-13, a bare "N"; a CL's refs
    count too (its highest patch-set number). A bare line with no refs (a CL
    that had none to fetch) counts as fully fetched."""
    done = {}
    path = os.path.join(git_dir, DONE_FILE)
    if os.path.exists(path):
        with open(path) as lines:
            for line in lines:
                f = line.split()
                if f:
                    n = int(f[0])
                    done[n] = max(done.get(n, 0), int(f[1]) if len(f) > 1 else 0)
    bare = {n for n, p in done.items() if p == 0}
    refs = git(git_dir, "for-each-ref", "--format=%(refname)", "refs/patchsets/").stdout
    for r in refs.split():
        _, _, n, ps = r.split("/")[:4]
        n = int(n)
        bare.discard(n)
        if ps.isdigit():
            done[n] = max(done.get(n, 0), int(ps))
    for n in bare:
        done[n] = float("inf")
    return done


def fetched_all(git_dir, staging):
    """fetched() of the patch-set repo, plus what sits in staging unpublished."""
    done = fetched(git_dir) if os.path.isdir(git_dir) else {}
    if os.path.isdir(staging):
        for n, p in fetched(staging).items():
            done[n] = max(done.get(n, 0), p)
    return done


def todo_cls(cls, done):
    """The CLs of [(n, patch sets)] with more patch sets than were fetched:
    new CLs, and fetched ones that gained patch sets since."""
    return [c for c in cls if done.get(c[0], 0) < c[1]]


_done_lock = threading.Lock()


def _pack_bytes(git_dir):
    d = os.path.join(git_dir, "objects", "pack")
    total = 0
    for f in os.listdir(d):
        if f.endswith(".pack"):
            try:
                total += os.path.getsize(os.path.join(d, f))
            except FileNotFoundError:  # renamed or removed meanwhile
                pass
    return total


def is_rate_limited(stderr):
    """googlesource's quota answer: HTTP 429, or RESOURCE_EXHAUSTED in-band."""
    return "HTTP 429" in stderr or "RESOURCE_EXHAUSTED" in stderr


class Throttle:
    """Shared by all workers, so the run as a whole backs off when
    googlesource rate-limits us, not just the worker that was refused.

    At most `limit` fetches run at once. A 429 drops `limit` by one and
    pauses every new fetch for `backoff` s (doubling while 429s keep coming,
    up to `max_backoff`). After `grow_after` s with no 429, `limit` grows by
    one again, up to `max_jobs`. So the run settles just under the server's
    limit."""

    def __init__(self, max_jobs, backoff=60.0, max_backoff=900.0, grow_after=600.0,
                 clock=time.monotonic):
        self.max_jobs = self.limit = max(1, max_jobs)
        self.backoff, self.max_backoff, self.grow_after = backoff, max_backoff, grow_after
        self.clock = clock
        self.active = 0
        self.pause_until = 0.0
        self.strikes = 0  # 429s since the last success
        self.last_change = clock()
        self.cond = threading.Condition()

    def acquire(self):
        with self.cond:
            while True:
                wait = self.pause_until - self.clock()
                if wait <= 0 and self.active < self.limit:
                    self.active += 1
                    return
                self.cond.wait(timeout=wait if wait > 0 else None)

    def release(self, rate_limited):
        with self.cond:
            self.active -= 1
            now = self.clock()
            if rate_limited:
                delay = min(self.max_backoff, self.backoff * 2 ** self.strikes)
                self.strikes += 1
                # One 429 often arrives for several fetches at once; drop the
                # limit once per pause, not once per refused fetch.
                if now >= self.pause_until:
                    self.limit = max(1, self.limit - 1)
                    self.last_change = now
                self.pause_until = max(self.pause_until, now + delay)
                print(f"  rate-limited; all workers pause {delay:.0f}s, "
                      f"now {self.limit} at once", file=sys.stderr, flush=True)
            else:
                self.strikes = 0
                if self.limit < self.max_jobs and now - self.last_change >= self.grow_after:
                    self.limit += 1
                    self.last_change = now
                    print(f"  no rate limits for {self.grow_after / 60:.0f} min; "
                          f"now {self.limit} at once", file=sys.stderr, flush=True)
            self.cond.notify_all()


class DeadlineThrottle(Throttle):
    """A Throttle whose ceiling drops to `after_jobs` once `deadline` (unix
    seconds) passes: e.g. the user's "6 at once until Monday, then 1"."""

    def __init__(self, max_jobs, deadline, after_jobs=1, wall=time.time, **kw):
        super().__init__(max_jobs, **kw)
        self.deadline, self.after_jobs, self.wall = deadline, max(1, after_jobs), wall

    def acquire(self):
        with self.cond:
            if self.deadline and self.wall() >= self.deadline and self.max_jobs > self.after_jobs:
                self.max_jobs = self.after_jobs
                self.limit = min(self.limit, self.after_jobs)
                print(f"  past the parallel deadline; now {self.limit} at once",
                      file=sys.stderr, flush=True)
        super().acquire()


def fetch_batch(git_dir, cls, retries=4, throttle=None, max_rate_limited=20):
    """One git fetch for the batch. A rate-limited fetch goes back through
    the throttle (shared pause) and is retried as is. Other failures back
    off and retry; after two of those the batch is split in half. Returns
    seconds taken."""
    throttle = throttle or Throttle(1, backoff=60.0)
    t0 = time.time()
    attempt = limited = 0
    while True:
        throttle.acquire()
        p = None
        try:
            p = git(git_dir, "-c", "protocol.version=2", "fetch", "--quiet", "--no-tags",
                    "--no-write-fetch-head", "--stdin", GIT_URL,
                    input="".join(refspecs(n) for n, _ in cls), check=False, network=True)
        finally:
            throttle.release(p is not None and p.returncode != 0 and is_rate_limited(p.stderr))
        if p.returncode == 0:
            with _done_lock, open(os.path.join(git_dir, DONE_FILE), "a") as f:
                f.write("".join(f"{n} {ps}\n" for n, ps in cls))
            return time.time() - t0
        err = p.stderr.strip().replace("\n", " | ")[:300]
        if is_rate_limited(p.stderr):
            limited += 1
            if limited > max_rate_limited:
                raise RuntimeError(f"git fetch rate-limited {limited} times: {err}")
            continue
        if attempt == retries:
            raise RuntimeError(f"git fetch failed: {err}")
        if attempt >= 1 and len(cls) > 1:
            print(f"  fetch failed twice ({err}); splitting the batch", file=sys.stderr, flush=True)
            h = len(cls) // 2
            fetch_batch(git_dir, cls[:h], retries, throttle, max_rate_limited)
            time.sleep(2)
            fetch_batch(git_dir, cls[h:], retries, throttle, max_rate_limited)
            return time.time() - t0
        delay = 60 * 2 ** attempt
        print(f"  fetch failed ({err}); backing off {delay}s", file=sys.stderr, flush=True)
        time.sleep(delay)
        attempt += 1


# A big fetch publishes whenever the staged packs pass this size, so the
# merge's memory stays bounded: a geometric repack of 18 GB of packs grew
# to 7 GB and was OOM-killed (2026-11-15); 2 GB took about 1 GB.
STAGE_BYTES = 2e9
# Past this many packs the run reminds you of the yearly repack by hand.
YEARLY_REPACK_PACKS = 60


def _packs(git_dir):
    """(size, file name) of each pack, smallest first."""
    d = os.path.join(git_dir, "objects", "pack")
    out = []
    for f in os.listdir(d):
        if f.endswith(".pack"):
            try:
                out.append((os.path.getsize(os.path.join(d, f)), f))
            except FileNotFoundError:
                pass
    return sorted(out)


def _loose_ids(git_dir):
    d = os.path.join(git_dir, "objects")
    return [x + f for x in os.listdir(d) if len(x) == 2 and os.path.isdir(os.path.join(d, x))
            for f in os.listdir(os.path.join(d, x))]


def _capped_git(git_dir, *args, input=None):
    """git in the shared memory cap (cosh.memcap) at nice 5, one thread
    (with 4, pack-objects reached 8 GB on 65 GB of packs, 2026-11-07)."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = {**os.environ, "GIT_NO_LAZY_FETCH": "1",
           "PYTHONPATH": os.pathsep.join(filter(None, [root, os.environ.get("PYTHONPATH")]))}
    p = subprocess.run(
        [sys.executable, "-m", "cosh.memcap", "nice", "-n", "5",
         "git", "-C", git_dir, "-c", "pack.threads=1", "-c", "pack.windowMemory=512m",
         "-c", "pack.deltaCacheSize=128m", *args],
        input=input, text=True, capture_output=True, env=env)
    if p.returncode != 0:
        raise SystemExit(f"git {args[0]} failed (exit {p.returncode}) in {git_dir}; the "
                         f"patch-set repo is untouched:\n{p.stderr.strip()[-2000:]}")
    return p.stdout


def merge_staged(staging):
    """Pack everything staged into one pack, leaving out objects the
    alternates (the shared clone, the patch-set repo) hold. Returns the new
    pack's file name, or None when nothing new was staged. Idempotent: a
    rerun after a stop finds the one pack and keeps it."""
    loose = _loose_ids(staging)
    if loose:
        _capped_git(staging, "pack-objects", "-q", "--local", "--delta-base-offset",
                    "objects/pack/pack", input="\n".join(loose) + "\n")
        git(staging, "prune-packed")
    packs = [name for _, name in _packs(staging)]
    marker = os.path.join(staging, MERGED_FILE)
    merged = None
    if os.path.exists(marker):
        with open(marker) as f:
            merged = f.read().strip()
    if not packs or packs == [merged]:
        return merged if packs else None
    h = _capped_git(staging, "pack-objects", "-q", "--stdin-packs", "--local",
                    "--delta-base-offset", "objects/pack/pack",
                    input="\n".join(packs) + "\n").strip()
    new = f"pack-{h}.pack"
    d = os.path.join(staging, "objects", "pack")
    if not os.path.exists(os.path.join(d, new)):  # everything was in the alternates
        new = None
    with open(marker, "w") as f:
        f.write(f"{new or ''}\n")
    # The old staged packs are now redundant; .idx first so git stops using
    # a pack before its data goes.
    for name in packs:
        if name == new:
            continue
        stem = name[:-len(".pack")]
        for ext in (".idx", ".rev", ".bitmap", ".pack"):
            try:
                os.remove(os.path.join(d, stem + ext))
            except FileNotFoundError:
                pass
    return new


def _copy_pack(staging, git_dir, name):
    """Copy one pack into the patch-set repo: each file under a temporary
    name, then renamed into place, .idx last, since git finds packs by
    their index."""
    src = os.path.join(staging, "objects", "pack")
    dst = os.path.join(git_dir, "objects", "pack")
    stem = name[:-len(".pack")]
    for ext in (".pack", ".rev", ".idx"):
        f = os.path.join(src, stem + ext)
        if not os.path.exists(f):
            continue
        tmp = os.path.join(dst, f"tmp_cosh_{stem}{ext}")
        shutil.copyfile(f, tmp)
        with open(tmp, "rb") as fh:
            os.fsync(fh.fileno())
        os.replace(tmp, os.path.join(dst, stem + ext))


def publish(staging, git_dir):
    """Move what is staged into the patch-set repo: one merged pack, checked
    complete there, then the refs, then the fetched-CL record; then delete
    the staging repo. Safe to rerun after a stop at any point. Returns
    (refs moved, bytes of the new pack)."""
    if not os.path.isdir(staging):
        return 0, 0
    name = merge_staged(staging)
    size = os.path.getsize(os.path.join(staging, "objects", "pack", name)) if name else 0
    if name:
        _copy_pack(staging, git_dir, name)
    refs = git(staging, "for-each-ref", "--format=%(objectname) %(refname)", "refs/").stdout.split("\n")
    refs = [r.split(" ", 1) for r in refs if r]
    if refs:
        tips = "".join(f"{oid}\n" for oid, _ in refs)
        # Every object the new refs reach must now be in the patch-set repo
        # (or the shared clone), before any ref points at it.
        p = git(git_dir, "rev-list", "--objects", "--quiet", "--stdin", "--not", "--alternate-refs",
                input=tips, check=False)
        if p.returncode != 0:
            raise SystemExit(f"publish: the patch-set repo lacks objects the staged refs need; "
                             f"refs not moved, staging kept at {staging}:\n{p.stderr.strip()[-2000:]}")
        git(git_dir, "update-ref", "--stdin", input="".join(f"update {r} {oid}\n" for oid, r in refs))
    done = os.path.join(staging, DONE_FILE)
    if os.path.exists(done):
        with open(done) as f, open(os.path.join(git_dir, DONE_FILE), "a") as out:
            out.write(f.read())
    shutil.rmtree(staging)
    return len(refs), size


def run(go=False, derived_path=None, git_dir=None, staging=None, interval=2.0, max_cls=1000,
        max_ps=5000, stage_bytes=STAGE_BYTES, min_free=25e9, max_batches=None, jobs=1,
        since=APPROVED_SINCE, until="9999", shared=SHARED_OBJECTS):
    """Fetch the plan into the staging repo with up to `jobs` workers (each
    waits `interval` between its own fetches; a shared Throttle lowers how
    many run at once when the server rate-limits us), then publish it as one
    pack. When the staged packs pass `stage_bytes` or free space drops under
    `min_free`, workers finish their fetch and stop, the staging repo is
    published, and fetching continues into a new one."""
    derived_path = derived_path or os.path.join(store.DATA_DIR, "reviews.sqlite")
    git_dir = git_dir or default_repo()
    staging = staging or default_staging()
    cls = reviewed_cls(derived_path, since=since, until=until)
    todo = todo_cls(cls, fetched_all(git_dir, staging))
    plan = batches(todo, max_cls, max_ps)
    print(f"reviewed CLs {len(cls):,} ({sum(p for _, p in cls):,} patch sets); "
          f"already fetched {len(cls) - len(todo):,}; to fetch {len(todo):,} CLs "
          f"({sum(p for _, p in todo):,} patch sets) in {len(plan):,} fetches"
          f"{f', {jobs} at a time' if jobs > 1 else ''}", flush=True)
    if not go:
        return
    init_repo(git_dir, shared)

    def do_publish():
        if not os.path.isdir(staging):
            return
        t0 = time.time()
        n, size = publish(staging, git_dir)
        print(f"  published {n:,} refs in one pack of {size / 1e9:.2f} GB in {time.time() - t0:.0f}s",
              flush=True)

    do_publish()  # what a stopped run left staged
    work = plan[:max_batches] if max_batches else plan
    ps_total = sum(p for b in work for _, p in b)
    lock = threading.Lock()
    st = dict(next=0, ps=0, stop=None, error=None)
    throttle = Throttle(jobs)
    t_start = time.time()

    def worker():
        first = True
        while True:
            with lock:
                if st["stop"] or st["next"] >= len(work):
                    return
                i = st["next"]
                st["next"] += 1
            if not first:
                time.sleep(interval)
            first = False
            b = work[i]
            try:
                secs = fetch_batch(staging, b, throttle=throttle)
            except Exception as e:  # leave the batch unfetched; a rerun retries it
                with lock:
                    st["error"] = st["error"] or f"fetch {i + 1} failed: {e}"
                    st["stop"] = "error"
                return
            with lock:
                st["ps"] += sum(p for _, p in b)
                rate = st["ps"] / (time.time() - t_start)
                staged = _pack_bytes(staging)
                free = min(shutil.disk_usage(staging).free, shutil.disk_usage(git_dir).free)
                print(f"{time.strftime('%H:%M:%S')} fetch {i + 1}/{len(work)}: {len(b)} CLs, "
                      f"{sum(p for _, p in b)} patch sets, {secs:.0f}s (CLs {b[0][0]}..{b[-1][0]}); "
                      f"{staged / 1e9:.1f} GB staged, {free / 1e9:.0f} GB free; "
                      f"~{(ps_total - st['ps']) / rate / 3600:.1f} h left", flush=True)
                if (staged >= stage_bytes or free < min_free) and not st["stop"]:
                    st["stop"] = "publish"

    while st["next"] < len(work):
        init_staging(staging, git_dir, shared)
        threads = [threading.Thread(target=worker) for _ in range(max(1, jobs))]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        if st["error"]:
            # Publish what did arrive, so a rerun starts from it.
            do_publish()
            raise SystemExit(st["error"])
        do_publish()
        free = min(shutil.disk_usage(os.path.dirname(staging)).free, shutil.disk_usage(git_dir).free)
        if st["stop"] == "publish" and free < min_free:
            raise SystemExit(f"stopping: only {free / 1e9:.0f} GB free")
        st["stop"] = None
    n = len(_packs(git_dir))
    print(f"done; {n} packs, {_pack_bytes(git_dir) / 1e9:.2f} GB", flush=True)
    if n >= YEARLY_REPACK_PACKS:
        print(f"note: {n} packs; time for the yearly repack in groups "
              "(scripts/patchsets_chunked_repack.sh, docs/fetching.md)", flush=True)
