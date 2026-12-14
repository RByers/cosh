"""Running headless `agy` on untrusted text (SECURITY.md).

`cosh classify` and `cosh.sentiment` feed review comments, which anyone with a
Gerrit account can write, to an Antigravity (AGY) Gemini model. This module
isolates each call in layers so that a model or CLI misbehaving on injected
text can execute no tools and finds nothing worth taking:

  - no tool execution: `--mode plan`, `--disable-slash-commands`,
    `--json-schema`, and a `PreToolUse` safety hook in the ephemeral HOME that
    denies every tool except `finish` (used by `--json-schema` to return the
    validated JSON result);
  - a scrubbed environment: only PATH, the locale and a fresh HOME/TMPDIR. The
    caller's tokens (Radar, R2, GitHub, the parent agent session's socket)
    don't reach it. AGY's OAuth token is written (mode 0600) only inside the
    private ephemeral HOME, never in the environment;
  - a fresh, private (0700) HOME and working directory per call, deleted
    afterwards, so no user or project settings, permission grants, plugins,
    MCP servers, AGENTS.md or session transcripts are loaded, and nothing
    persists on disk between calls;
  - with bubblewrap (`bwrap`), its own mount, PID, IPC and UTS namespaces:
    a read-only root with /home, /protected, /root, /run/user (ssh-agent,
    gpg-agent, D-Bus and daemon sockets), /tmp, /var/tmp and the cosh data and
    code directories replaced by empty tmpfs, and no capabilities. Where bwrap
    supports it (0.8+), the jail can't create further user namespaces, which
    removes much of the kernel attack surface an escape would need. The
    network is shared, because `agy` has to reach Google's API.
"""

from datetime import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading

DEFAULT_MODEL = "gemini-4-hydrogen-low"
INVESTIGATE_MODEL = "gemini-4-neon-medium"
PRO_MODEL = "gemini-4-carbon-high"

MODEL_ALIASES = {
    "flash_lite": DEFAULT_MODEL,
    "hydrogen": DEFAULT_MODEL,
    "haiku": DEFAULT_MODEL,
    "flash": INVESTIGATE_MODEL,
    "neon": INVESTIGATE_MODEL,
    "sonnet": INVESTIGATE_MODEL,
    "pro": PRO_MODEL,
    "carbon": PRO_MODEL,
    "opus": PRO_MODEL,
}

# Approximate API-equivalent USD per 1M tokens (in, cache_read, out; AGY's
# output_tokens already includes thinking_tokens).
MODEL_PRICES = (
    ("hydrogen", (0.30, 0.03, 2.50)),
    ("neon", (2.50, 0.25, 15.00)),
    ("carbon", (1.50, 0.15, 10.00)),
    ("argon", (1.50, 0.15, 10.00)),
    ("orchestrator", (1.50, 0.15, 10.00)),
)

# Paths hidden from agy under bwrap (each replaced by an empty tmpfs).
HIDDEN = ("/home", "/root", "/run/user", "/tmp", "/var/tmp", "/mnt", "/media", "/srv", "/protected")
# The only variables carried over from the caller's environment.
KEEP_ENV = ("PATH", "LANG", "LC_ALL", "TZ")
CREDENTIALS = ("GEMINI_API_KEY",)
OAUTH = "AGY_OAUTH_TOKEN"
TOKEN_REL = os.path.join(".gemini", "antigravity-cli", "antigravity-oauth-token")
TOKEN_FILE = os.path.join("~", TOKEN_REL)
# No nested user namespaces in the jail (bwrap 0.8+; needs an explicit --unshare-user).
NO_USERNS = ("--unshare-user", "--disable-userns")

# Deny every tool call except `finish` (the internal structured-output return).
_DENY_HOOK_CMD = (
    "python3 -c 'import json,sys; d=json.load(sys.stdin); "
    "n=(d.get(\"toolCall\") or {}).get(\"name\",\"\"); "
    "print(json.dumps({\"decision\":\"allow\" if n==\"finish\" else \"deny\","
    "\"reason\":\"Tools disabled in cosh.sandbox\"}))'"
)
NO_TOOLS_HOOKS = {
    "cosh-no-tools": {
        "PreToolUse": [{"matcher": "*", "hooks": [{"type": "command", "command": _DENY_HOOK_CMD, "timeout": 5}]}]
    }
}


def resolve_model(model):
    """Canonical AGY Gemini model id; refuses Claude/3P model names."""
    m = MODEL_ALIASES.get((model or "").strip().lower(), (model or DEFAULT_MODEL).strip())
    low = m.lower()
    if low.startswith(("claude-", "gpt-", "agy.")):
        raise ValueError(f"3P model {model!r} is disabled; use an AGY Gemini model (e.g. {DEFAULT_MODEL})")
    return m


def estimate_usd(model, usage):
    """Approximate API-equivalent USD for an AGY `usage` dict."""
    if not isinstance(usage, dict):
        return 0.0
    m = (model or "").lower()
    pin, pcache, pout = next((p for k, p in MODEL_PRICES if k in m), (1.25, 0.125, 10.0))
    inp = usage.get("input_tokens") or 0
    cache = (usage.get("cache_read_tokens") or 0) + (usage.get("cache_read_input_tokens") or 0)
    out = usage.get("output_tokens") or 0
    return (inp * pin + cache * pcache + out * pout) / 1e6


def agy_args(model, schema):
    """Headless `agy` flags for untrusted text: stream-json stdin/stdout, plan
    mode, no slash commands or skills, reply constrained to `schema`."""
    return [
        "--model", resolve_model(model),
        "--mode", "plan",
        "--input-format", "stream-json",
        "--output-format", "stream-json",
        "--disable-slash-commands",
        "--json-schema", json.dumps(schema),
    ]


def parse_usage_limits(stdout):
    """{window: {utilization (0..1), resets_at (epoch s), status}} for the
    Gemini Models quota group from `agy usage --json` output, or {}."""
    for line in reversed((stdout or "").splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            d = json.loads(line)
        except ValueError:
            continue
        groups = ((d.get("command") or {}).get("data") or {}).get("groups") or []
        for g in groups:
            if "gemini" not in str(g.get("name") or "").lower():
                continue
            out = {}
            for b in g.get("buckets") or []:
                rem = b.get("remaining_fraction")
                if not isinstance(rem, (int, float)):
                    continue
                util = max(0.0, min(1.0, 1.0 - float(rem)))
                rst = None
                ts = b.get("reset_time")
                if isinstance(ts, str) and ts:
                    try:
                        epoch = int(datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp())
                        if epoch > 86400:
                            rst = epoch
                    except ValueError:
                        pass
                name = "five_hour" if b.get("window") == "5h" else "seven_day" if b.get("window") == "weekly" else None
                if name:
                    out[name] = dict(utilization=util, resets_at=rst,
                                     status="rejected" if util >= 1.0 else "allowed")
            return out
    return {}


def parse_output(stdout, default_model=DEFAULT_MODEL):
    """(result_dict, limits_dict) from `agy`'s json or stream-json output (also
    accepts canned test dicts with `structured_output` / `result`)."""
    limits = {}
    init_model = None
    result = None
    stripped = (stdout or "").strip()
    if stripped:
        try:
            d = json.loads(stripped)
            if isinstance(d, dict) and "event" not in d:
                result = d
        except ValueError:
            pass
    if result is None:
        for line in (stdout or "").splitlines():
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if not isinstance(ev, dict):
                continue
            if ev.get("event") == "init" and isinstance(ev.get("init"), dict):
                init_model = ev["init"].get("model")
            elif ev.get("event") == "result" and isinstance(ev.get("result"), dict):
                result = ev["result"]
            elif ev.get("type") == "rate_limit_event":
                info = ev.get("rate_limit_info") or {}
                for name, w in (info.get("unifiedWindows") or {}).items():
                    if isinstance(w, dict) and isinstance(w.get("utilization"), (int, float)):
                        limits[name] = dict(utilization=float(w["utilization"]), resets_at=w.get("resetsAt"),
                                            status=w.get("status"))
                kind = info.get("rateLimitType")
                if info.get("status") == "rejected" and kind:
                    w = limits.setdefault(kind, dict(utilization=1.0, resets_at=info.get("resetsAt")))
                    w["status"] = "rejected"
            elif ev.get("type") == "result":
                result = ev
    if result is None:
        raise ValueError("no result event")
    status = result.get("status")
    is_error = bool(result.get("is_error")) or (status is not None and status != "SUCCESS")
    err_msg = str(result.get("error") or result.get("result") or "")
    if is_error and re.search(r"quota|rate[_ -]?limit|resource_exhausted|429", err_msg, re.I) and not limits:
        limits["quota"] = dict(utilization=1.0, resets_at=None, status="rejected")
    out = result.get("structured_output")
    if not isinstance(out, dict) or not out:
        raw_text = result.get("response") if isinstance(result.get("response"), str) else result.get("result")
        m = re.search(r"\{.*\}", raw_text or "", re.S)
        out = json.loads(m.group(0)) if m else {}
    u = result.get("usage") or {}
    models = sorted(result.get("modelUsage") or {})
    used_model = models[0] if models else (init_model or resolve_model(default_model))
    tokens = u.get("total_tokens")
    if not tokens:
        tokens = sum(u.get(k, 0) or 0 for k in ("input_tokens", "cache_creation_input_tokens",
                                                 "cache_read_input_tokens", "cache_read_tokens", "output_tokens"))
    usd = result.get("total_cost_usd")
    if not usd:
        usd = estimate_usd(used_model, u)
    norm = dict(
        is_error=is_error,
        error=err_msg,
        structured_output=out,
        model=used_model,
        tokens=int(tokens or 0),
        usd=float(usd or 0.0),
        usage=u,
    )
    return norm, limits


def find_credentials(environ=None, token_file=None):
    """The credential(s) `agy` needs: the OAuth token file in
    ~/.gemini/antigravity-cli/antigravity-oauth-token, else GEMINI_API_KEY
    from the environment. Never printed."""
    try:
        with open(os.path.expanduser(token_file or TOKEN_FILE)) as f:
            token = f.read().strip()
        if token:
            return {OAUTH: token}
    except OSError:
        pass
    environ = os.environ if environ is None else environ
    return {k: environ[k] for k in CREDENTIALS if environ.get(k)}


def bwrap_works(bwrap, extra=()):
    try:
        return subprocess.run([bwrap, "--ro-bind", "/", "/", "--unshare-all", *extra, "--share-net",
                               "--die-with-parent", "true"], capture_output=True, timeout=30).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def find_agy(agy="agy"):
    """The `agy` executable: on PATH, else in ~/.local/bin. A `systemd-run
    --user` service gets systemd's PATH, which leaves ~/.local/bin out."""
    exe = shutil.which(agy)
    if not exe and os.sep not in agy:
        exe = shutil.which(agy, path=os.path.expanduser("~/.local/bin"))
    return exe


class Sandbox:
    """Runs `agy`, one call at a time per run(); safe to share across threads."""

    def __init__(self, mode="auto", hide=(), agy="agy", credentials=None):
        exe = find_agy(agy)
        if not exe:
            raise SystemExit(f"{agy} not found on PATH or in ~/.local/bin")
        self.agy = os.path.realpath(exe)
        self.credentials = dict(find_credentials() if credentials is None else credentials)
        if not self.credentials:
            raise SystemExit(f"cosh sandbox needs an `agy login` token in {TOKEN_FILE}, or GEMINI_API_KEY "
                             "in the environment. It runs agy with a fresh HOME, not your ~/.gemini (SECURITY.md).")
        self._cred_lock = threading.Lock()
        self.bwrap = shutil.which("bwrap") if mode in ("auto", "bwrap") else None
        self.no_userns = bool(self.bwrap) and bwrap_works(self.bwrap, NO_USERNS)
        if self.bwrap and not self.no_userns and not bwrap_works(self.bwrap):
            self.bwrap = None
        if mode == "bwrap" and not self.bwrap:
            raise SystemExit("--sandbox bwrap: bubblewrap is missing or can't create namespaces here")
        if mode not in ("auto", "bwrap", "none"):
            raise SystemExit(f"unknown sandbox mode {mode!r}")
        self.mode = "bwrap" if self.bwrap else "none"
        # Extra paths to hide, unless already under a HIDDEN one.
        self.hide = [p for p in (os.path.realpath(h) for h in hide if h) if not self._under(p, HIDDEN)]
        self.root = tempfile.mkdtemp(prefix="cosh-agy-")      # 0700, ours only

    @staticmethod
    def _under(path, dirs):
        return any(path == d or path.startswith(d.rstrip("/") + "/") for d in dirs)

    def describe(self):
        return (f"bwrap (fresh HOME, scrubbed env, no-tools hook, /home /protected /run/user /tmp and cosh data hidden"
                f"{', no nested user namespaces' if self.no_userns else ''})" if self.bwrap
                else "none (fresh HOME, scrubbed env and no-tools hook only; install bubblewrap for more)")

    def env(self, home):
        """`agy`'s scrubbed environment. The OAuth token is never in it."""
        env = {k: os.environ[k] for k in KEEP_ENV if k in os.environ}
        env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
        env.setdefault("LANG", "C.UTF-8")
        env.update(HOME=home, TMPDIR=home)
        with self._cred_lock:
            env.update((k, v) for k, v in self.credentials.items() if k != OAUTH)
        return env

    def _prepare_home(self, home, system=None):
        """Populate the private 0700 `home` with the OAuth token (if any), the
        no-tools PreToolUse hook, and optional system instructions."""
        with self._cred_lock:
            token = self.credentials.get(OAUTH)
        token_path = None
        if token:
            token_path = os.path.join(home, TOKEN_REL)
            os.makedirs(os.path.dirname(token_path), mode=0o700, exist_ok=True)
            fd = os.open(token_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                os.write(fd, (token + "\n").encode())
            finally:
                os.close(fd)
        for hdir in (os.path.join(home, ".agents"), os.path.join(home, ".gemini", "config")):
            os.makedirs(hdir, mode=0o700, exist_ok=True)
            with open(os.path.join(hdir, "hooks.json"), "w") as f:
                json.dump(NO_TOOLS_HOOKS, f)
        if system:
            with open(os.path.join(home, "GEMINI.md"), "w") as f:
                f.write(system.strip() + "\n")
        return token_path

    def _refresh_cached_token(self, token_path):
        if not token_path or not os.path.isfile(token_path):
            return
        try:
            with open(token_path) as f:
                new_tok = f.read().strip()
            if new_tok:
                with self._cred_lock:
                    if new_tok != self.credentials.get(OAUTH):
                        self.credentials[OAUTH] = new_tok
        except OSError:
            pass

    def command(self, args, home):
        cmd = [self.agy, *args]
        if not self.bwrap:
            return cmd
        jail = [self.bwrap, "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc"]
        for p in [*HIDDEN, *self.hide]:
            if os.path.isdir(p):
                jail += ["--tmpfs", p]
        if self._under(self.agy, [*HIDDEN, *self.hide]):
            jail += ["--ro-bind", self.agy, self.agy]   # e.g. ~/.local/bin/agy
        jail += ["--bind", home, home, "--chdir", home,
                 "--unshare-all", *(NO_USERNS if self.no_userns else ()), "--share-net",
                 "--die-with-parent", "--new-session", "--cap-drop", "ALL"]
        return jail + cmd

    @staticmethod
    def _wrap_stdin(args, text):
        if not text:
            return text
        if "--input-format" in args:
            i = args.index("--input-format")
            if i + 1 < len(args) and args[i + 1] == "stream-json" and not text.lstrip().startswith('{"event"'):
                return json.dumps({"event": "user", "message": {"content": text}}) + "\n"
        return text

    def probe_limits(self):
        """Current AGY Gemini quota windows from `agy usage --json`."""
        p = self.run(["usage", "--json"], "")
        return parse_usage_limits(p.stdout) if p.returncode == 0 else {}

    def run(self, args, input, system=None):
        home = tempfile.mkdtemp(dir=self.root)
        token_path = self._prepare_home(home, system=system)
        try:
            p = subprocess.run(self.command(args, home), input=self._wrap_stdin(args, input),
                               capture_output=True, text=True, cwd=home, env=self.env(home))
            self._refresh_cached_token(token_path)
            return p
        finally:
            shutil.rmtree(home, ignore_errors=True)

    def close(self):
        shutil.rmtree(self.root, ignore_errors=True)


if __name__ == "__main__":       # python3 -m cosh.sandbox: show the jail, run nothing
    s = Sandbox()
    print(s.describe(), file=sys.stderr)
    print(" ".join(s.command(agy_args(DEFAULT_MODEL, {"type": "object"}), os.path.join(s.root, "HOME"))))
    s.close()
