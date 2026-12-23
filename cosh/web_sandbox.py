"""Run third-party Node/Vite commands in `web/` inside a bubblewrap jail.

`web/node_modules/` holds third-party npm packages (`vite`, `rolldown`,
`typescript`, `chart.js`). Neither building the static site (`npm run build`,
`npx tsc --noEmit -p .`) nor serving it (`npm run serve`, `cosh-serve.service`)
needs credentials, private databases, `/protected`, `/run/user` sockets, or
other repositories under `~/projects`:

  - Build / check mode (default):
      python3 -m cosh.web_sandbox npm run build
      python3 -m cosh.web_sandbox npx tsc --noEmit -p .
    Runs with `--unshare-all` (including `--unshare-net`: no network at all),
    `--cap-drop ALL`, no nested user namespaces where supported, an empty
    tmpfs over `/home`, `/protected`, `/run/user`, `/tmp`, etc., a scrubbed
    environment with an ephemeral `HOME` in `/tmp`, read-only binds of only
    the 5 public input trees `web/` imports (`web/`, `summaries/`,
    `data/public/`, `config/`, `scripts/sentiment_prompts/`, plus the real
    `web/node_modules` target when symlinked from a worktree), and a single
    writable bind on `web/dist/`.

  - Serve mode (`--serve`, used by `web/cosh-serve.service`):
      python3 -m cosh.web_sandbox --serve /usr/bin/node serve.mjs
    Same minimal filesystem and scrubbed environment, plus `--share-net` (so
    `serve.mjs` can listen on `localhost`) and read-only binds of only the
    published R2 preview directories listed in `config/r2.json` under
    `COSH_DATA_DIR`. Raw databases, model reasons, `settings.json`, `.secrets`
    and `/protected` remain unmounted.
"""

import json
import os
import shlex
import shutil
import subprocess
import sys

from . import sandbox, store

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# The only repo directories `web/` reads (matching `server.fs.allow` in
# `web/vite.config.ts`). Everything else in the checkout (.git, .claude,
# .temp, cosh/, data/private/) is left unmounted.
WEB_INPUTS = (
    "web",
    "summaries",
    "data/public",
    "config",
    "scripts/sentiment_prompts",
)

# Environment variables safe to forward into Node/Vite. `CLAUDECODE`,
# `ANTIGRAVITY_AGENT` and `DEV_PORT` preserve `web/vite.config.ts`'s port rule
# (random agent port vs. user port 7212). Secrets are never forwarded.
KEEP_ENV = (
    "PATH",
    "LANG",
    "LC_ALL",
    "TZ",
    "CLAUDECODE",
    "ANTIGRAVITY_AGENT",
    "DEV_PORT",
    "NODE_OPTIONS",
)

JAIL_HOME = "/tmp/cosh-web-home"
EMPTY_DATA_DIR = "/tmp/cosh-web-data"


def _bwrap_netless_works(bwrap, extra=()):
    try:
        return subprocess.run(
            [bwrap, "--ro-bind", "/", "/", "--unshare-all", *extra, "--die-with-parent", "true"],
            capture_output=True, timeout=30,
        ).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def find_bwrap(serve=False):
    """Return `(bwrap_path, no_userns_bool)` or raise `SystemExit`."""
    bwrap = shutil.which("bwrap")
    if not bwrap:
        raise SystemExit("cosh.web_sandbox: bubblewrap (`bwrap`) is not installed")
    probe = sandbox.bwrap_works if serve else _bwrap_netless_works
    no_userns = probe(bwrap, sandbox.NO_USERNS)
    if not no_userns and not probe(bwrap):
        raise SystemExit("cosh.web_sandbox: bubblewrap cannot create namespaces here "
                         "(if inside another sandbox, run `cosh.web_sandbox` directly on the host)")
    return bwrap, no_userns


def r2_local_folders(repo_root=ROOT):
    """Sorted local folder names under `data/private` from `config/r2.json`."""
    cfg_path = os.path.join(repo_root, "config", "r2.json")
    try:
        with open(cfg_path, encoding="utf-8") as f:
            prefixes = (json.load(f).get("prefixes") or {})
    except OSError:
        return []
    out = []
    for folder in sorted(set(prefixes.values())):
        norm = os.path.normpath(folder)
        if norm and not norm.startswith("..") and os.sep not in norm:
            out.append(norm)
    return out


def resolve_data_dir(repo_root=ROOT, environ=None):
    """Host `data/private` directory (for `--serve`'s local R2 preview folders)."""
    environ = os.environ if environ is None else environ
    if environ.get("COSH_DATA_DIR"):
        return os.path.abspath(os.path.expanduser(environ["COSH_DATA_DIR"]))
    try:
        common = subprocess.run(
            ["git", "-C", repo_root, "rev-parse", "--path-format=absolute", "--git-common-dir"],
            capture_output=True, text=True, check=True,
        ).stdout.strip()
        if os.path.basename(common) == ".git":
            return os.path.join(os.path.dirname(common), "data", "private")
    except (OSError, subprocess.SubprocessError):
        pass
    return os.path.abspath(store.DATA_DIR)


def build_env(serve=False, data_dir=None, environ=None):
    """Scrubbed environment for the jailed Node/Vite process."""
    src = os.environ if environ is None else environ
    env = {k: src[k] for k in KEEP_ENV if k in src}
    env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
    env.setdefault("LANG", "C.UTF-8")
    env.update(
        HOME=JAIL_HOME,
        TMPDIR="/tmp",
        XDG_CACHE_HOME=f"{JAIL_HOME}/.cache",
        XDG_CONFIG_HOME=f"{JAIL_HOME}/.config",
        NPM_CONFIG_CACHE=f"{JAIL_HOME}/.npm",
        COSH_DATA_DIR=data_dir if (serve and data_dir) else EMPTY_DATA_DIR,
    )
    return env


def build_command(cmd, repo_root=ROOT, serve=False, data_dir=None, bwrap=None, no_userns=None):
    """Full `bwrap` argv running `cmd` inside `<repo_root>/web`."""
    if not cmd:
        raise SystemExit("cosh.web_sandbox: missing command (e.g. `npm run build`)")
    repo_root = os.path.abspath(repo_root)
    web_dir = os.path.join(repo_root, "web")
    if not os.path.isdir(web_dir):
        raise SystemExit(f"cosh.web_sandbox: no web/ directory under {repo_root}")
    nm_link = os.path.join(web_dir, "node_modules")
    if not os.path.exists(nm_link):
        raise SystemExit(f"cosh.web_sandbox: {nm_link} is missing (in a worktree, symlink the main checkout's)")
    if bwrap is None or no_userns is None:
        bwrap, no_userns = find_bwrap(serve=serve)

    dist_dir = os.path.join(web_dir, "dist")
    os.makedirs(dist_dir, exist_ok=True)

    jail = [bwrap, "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc"]
    for p in sandbox.HIDDEN:
        if os.path.isdir(p):
            jail += ["--tmpfs", p]

    jail += [
        "--dir", JAIL_HOME,
        "--dir", EMPTY_DATA_DIR,
        "--dir", repo_root,
    ]
    for rel in WEB_INPUTS:
        host_path = os.path.join(repo_root, rel)
        if os.path.exists(host_path):
            jail += ["--ro-bind", host_path, host_path]

    # In a worktree, web/node_modules is a symlink to the main checkout's
    # web/node_modules (outside repo_root): mount the real target read-only so
    # the symlink resolves inside the jail without exposing anything else there.
    # Vite writes a temporary bundled vite.config.ts into node_modules/.vite-temp:
    # overlay .vite-temp and .vite with private tmpfs so node_modules stays
    # immutable on the host and concurrent builds never collide.
    real_nm = os.path.realpath(nm_link)
    for scratch in (".vite-temp", ".vite"):
        sp = os.path.join(real_nm, scratch)
        if not os.path.isdir(sp):
            try:
                os.makedirs(sp, exist_ok=True)
            except OSError:
                pass
    if not (real_nm == web_dir or real_nm.startswith(web_dir + os.sep)):
        jail += ["--ro-bind", real_nm, real_nm]
    for scratch in (".vite-temp", ".vite"):
        sp = os.path.join(real_nm, scratch)
        if os.path.isdir(sp):
            jail += ["--tmpfs", sp]

    # web/dist is the only writable host path.
    jail += ["--bind", dist_dir, dist_dir]

    if serve and data_dir:
        data_dir = os.path.abspath(data_dir)
        jail += ["--dir", data_dir]
        for folder in r2_local_folders(repo_root):
            src = os.path.join(data_dir, folder)
            real_src = os.path.realpath(src)
            if os.path.isdir(real_src):
                dst = os.path.join(data_dir, folder)
                jail += ["--ro-bind", real_src, dst]

    jail += [
        "--chdir", web_dir,
        "--unshare-all",
        *(sandbox.NO_USERNS if no_userns else ()),
        *(("--share-net",) if serve else ()),
        "--die-with-parent",
        "--new-session",
        "--cap-drop", "ALL",
        "--",
        *cmd,
    ]
    return jail


def run_web(cmd, repo_root=ROOT, serve=False, data_dir=None, environ=None, capture_output=False):
    """Execute `cmd` in `web/` inside the bubblewrap jail."""
    if serve and data_dir is None:
        data_dir = resolve_data_dir(repo_root, environ=environ)
    full_cmd = build_command(cmd, repo_root=repo_root, serve=serve, data_dir=data_dir)
    env = build_env(serve=serve, data_dir=data_dir, environ=environ)
    return subprocess.run(full_cmd, cwd=os.path.join(os.path.abspath(repo_root), "web"),
                          env=env, capture_output=capture_output, text=bool(capture_output))


def parse_args(argv):
    """Parse leading `web_sandbox` flags without consuming flags meant for `CMD`."""
    serve = False
    dry_run = False
    repo = ROOT
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--":
            i += 1
            break
        if a == "--serve":
            serve = True
            i += 1
        elif a == "--dry-run":
            dry_run = True
            i += 1
        elif a == "--repo" and i + 1 < len(argv):
            repo = argv[i + 1]
            i += 2
        elif a.startswith("--repo="):
            repo = a.split("=", 1)[1]
            i += 1
        elif a in ("-h", "--help"):
            print(__doc__.strip())
            raise SystemExit(0)
        elif a.startswith("-"):
            raise SystemExit(f"cosh.web_sandbox: unknown option {a!r} (use `--` before command flags)")
        else:
            break
    cmd = list(argv[i:])
    if not cmd:
        raise SystemExit("usage: python3 -m cosh.web_sandbox [--serve] [--repo DIR] [--dry-run] [--] CMD [ARGS...]")
    return dict(serve=serve, dry_run=dry_run, repo=repo, cmd=cmd)


def main(argv=None):
    opts = parse_args(sys.argv[1:] if argv is None else argv)
    repo = os.path.abspath(opts["repo"])
    data_dir = resolve_data_dir(repo) if opts["serve"] else None
    if opts["dry_run"]:
        bwrap = shutil.which("bwrap") or "/usr/bin/bwrap"
        full = build_command(opts["cmd"], repo_root=repo, serve=opts["serve"],
                             data_dir=data_dir, bwrap=bwrap, no_userns=True)
        print(" ".join(shlex.quote(x) for x in full))
        return 0
    full = build_command(opts["cmd"], repo_root=repo, serve=opts["serve"], data_dir=data_dir)
    env = build_env(serve=opts["serve"], data_dir=data_dir)
    # Replace this Python process with bwrap so long-lived services (cosh-serve)
    # don't keep a resident Python wrapper in RAM.
    os.execvpe(full[0], full, env)


if __name__ == "__main__":
    sys.exit(main())
