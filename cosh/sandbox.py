"""Running headless `claude -p` on untrusted text (SECURITY.md).

`cosh classify` feeds review comments, which anyone with a Gerrit account can
write, to Claude. The `claude -p` flags in classify.py already give the
model no tools. This module adds the layers around the process, so that a
model or CLI misbehaving on injected text still finds nothing worth taking:

  - a scrubbed environment: only PATH, the locale and a fresh HOME. The
    caller's tokens (Radar, GitHub, the parent Claude session's socket) don't
    reach it. claude's own token goes to it on a pipe
    (CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR), not in its environment;
    an ANTHROPIC_API_KEY still goes in the environment;
  - a fresh, private (0700) HOME and working directory per call, deleted
    afterwards, so no user or project settings, hooks, plugins,
    CLAUDE.md, AGENTS.md or session transcripts are loaded, and nothing
    persists between calls;
  - with bubblewrap (`bwrap`), its own mount, PID, IPC and UTS namespaces:
    a read-only root with /home, /root, /run/user (ssh-agent, gpg-agent,
    D-Bus and Claude daemon sockets), /tmp, /var/tmp and the cosh data and
    code directories replaced by empty tmpfs, and no capabilities. Where
    bwrap supports it (0.8+), the jail can't create further user namespaces,
    which removes much of the kernel attack surface an escape would need.
    The network is shared, because claude has to reach the API.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile

# Paths hidden from claude under bwrap (each replaced by an empty tmpfs).
HIDDEN = ("/home", "/root", "/run/user", "/tmp", "/var/tmp", "/mnt", "/media", "/srv")
# The only variables carried over from the caller's environment.
KEEP_ENV = ("PATH", "LANG", "LC_ALL", "TZ")
CREDENTIALS = ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY")
OAUTH = "CLAUDE_CODE_OAUTH_TOKEN"
# The account's `claude setup-token` token: argusRemote's docs/agentd.md, "Claude account".
TOKEN_FILE = "~/.secrets/claude/oauth-token"
# No nested user namespaces in the jail (bwrap 0.8+; needs an explicit --unshare-user).
NO_USERNS = ("--unshare-user", "--disable-userns")


def find_credentials(environ=None, settings_path=None, token_file=None):
    """The credential(s) claude needs: the token in ~/.secrets/claude/oauth-token,
    else from the environment, else from the `env` block of ~/.claude/settings.json
    (where tokens lived before that file). Never printed."""
    try:
        with open(os.path.expanduser(token_file or TOKEN_FILE)) as f:
            token = f.read().strip()
        if token:
            return {OAUTH: token}
    except OSError:
        pass
    environ = os.environ if environ is None else environ
    found = {k: environ[k] for k in CREDENTIALS if environ.get(k)}
    if found:
        return found
    path = settings_path or os.path.expanduser("~/.claude/settings.json")
    try:
        with open(path) as f:
            env = json.load(f).get("env") or {}
    except (OSError, ValueError):
        env = {}
    return {k: env[k] for k in CREDENTIALS if isinstance(env.get(k), str) and env[k]}


def bwrap_works(bwrap, extra=()):
    try:
        return subprocess.run([bwrap, "--ro-bind", "/", "/", "--unshare-all", *extra, "--share-net",
                               "--die-with-parent", "true"], capture_output=True, timeout=30).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def find_claude(claude="claude"):
    """The claude executable: on PATH, else in ~/.local/bin, where the native installer puts it.
    A `systemd-run --user` service gets systemd's PATH, which leaves ~/.local/bin out."""
    exe = shutil.which(claude)
    if not exe and os.sep not in claude:
        exe = shutil.which(claude, path=os.path.expanduser("~/.local/bin"))
    return exe


class Sandbox:
    """Runs claude, one call at a time per run(); safe to share across threads."""

    def __init__(self, mode="auto", hide=(), claude="claude", credentials=None):
        exe = find_claude(claude)
        if not exe:
            raise SystemExit(f"{claude} not found on PATH or in ~/.local/bin")
        self.claude = os.path.realpath(exe)
        self.credentials = find_credentials() if credentials is None else credentials
        if not self.credentials:
            raise SystemExit(f"cosh classify needs a `claude setup-token` token in {TOKEN_FILE} (argusRemote's "
                             "docs/agentd.md, \"Claude account\"), or CLAUDE_CODE_OAUTH_TOKEN or ANTHROPIC_API_KEY "
                             "in the environment or in ~/.claude/settings.json's env block. "
                             "It runs claude with a fresh HOME, not your ~/.claude (SECURITY.md).")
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
        self.root = tempfile.mkdtemp(prefix="cosh-claude-")      # 0700, ours only

    @staticmethod
    def _under(path, dirs):
        return any(path == d or path.startswith(d.rstrip("/") + "/") for d in dirs)

    def describe(self):
        return (f"bwrap (fresh HOME, scrubbed env, /home /run/user /tmp and cosh data hidden"
                f"{', no nested user namespaces' if self.no_userns else ''})" if self.bwrap
                else "none (fresh HOME and scrubbed env only; install bubblewrap for more)")

    def env(self, home, token_fd=None):
        """claude's environment. The OAuth token isn't in it: with `token_fd`, claude
        reads it from that pipe (bwrap keeps inherited fds open in the jail)."""
        env = {k: os.environ[k] for k in KEEP_ENV if k in os.environ}
        env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
        env.setdefault("LANG", "C.UTF-8")
        env.update(HOME=home, TMPDIR=home, CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1")
        env.update((k, v) for k, v in self.credentials.items() if k != OAUTH)
        if token_fd is not None:
            env["CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR"] = str(token_fd)
        return env

    def token_pipe(self):
        """The read end of a pipe holding the OAuth token (none without one). The
        token is far smaller than a pipe's buffer, so it's written before claude starts.
        os.pipe's fds aren't inheritable, so only the child run() passes it to gets it."""
        token = self.credentials.get(OAUTH)
        if not token:
            return None
        r, w = os.pipe()
        try:
            os.write(w, token.encode())
        finally:
            os.close(w)
        return r

    def command(self, args, home):
        cmd = [self.claude, *args]
        if not self.bwrap:
            return cmd
        jail = [self.bwrap, "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc"]
        for p in [*HIDDEN, *self.hide]:
            if os.path.isdir(p):
                jail += ["--tmpfs", p]
        if self._under(self.claude, [*HIDDEN, *self.hide]):
            jail += ["--ro-bind", self.claude, self.claude]   # e.g. a native install under ~/.local
        jail += ["--bind", home, home, "--chdir", home,
                 "--unshare-all", *(NO_USERNS if self.no_userns else ()), "--share-net",
                 "--die-with-parent", "--new-session", "--cap-drop", "ALL"]
        return jail + cmd

    def run(self, args, input):
        home = tempfile.mkdtemp(dir=self.root)
        fd = self.token_pipe()
        try:
            return subprocess.run(self.command(args, home), input=input, capture_output=True, text=True,
                                  cwd=home, env=self.env(home, fd), pass_fds=() if fd is None else (fd,))
        finally:
            if fd is not None:
                os.close(fd)
            shutil.rmtree(home, ignore_errors=True)

    def close(self):
        shutil.rmtree(self.root, ignore_errors=True)


if __name__ == "__main__":       # python3 -m cosh.sandbox: show the jail, run nothing
    s = Sandbox()
    print(s.describe(), file=sys.stderr)
    print(" ".join(s.command(["-p", "..."], os.path.join(s.root, "HOME"))))
    s.close()
