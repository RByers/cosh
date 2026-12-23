"""Unit tests for cosh.web_sandbox (third-party Node/Vite bubblewrap jail)."""

import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from cosh import web_sandbox


class WebSandboxTest(unittest.TestCase):
    def _make_repo(self, root, external_nm=None):
        repo = os.path.join(root, "repo")
        for rel in ("web/src", "summaries", "data/public", "config", "scripts/sentiment_prompts", "cosh", ".git"):
            os.makedirs(os.path.join(repo, rel), exist_ok=True)
        with open(os.path.join(repo, "config", "r2.json"), "w", encoding="utf-8") as f:
            json.dump({
                "public_base": "https://cosh-data.rbyers.ca/",
                "prefixes": {
                    "review-feedback/threads/v4": "review-threads",
                    "review-feedback/people/v2": "feedback-people",
                },
            }, f)
        if external_nm:
            os.makedirs(external_nm, exist_ok=True)
            os.symlink(external_nm, os.path.join(repo, "web", "node_modules"))
        else:
            os.makedirs(os.path.join(repo, "web", "node_modules"), exist_ok=True)
        return repo

    def test_parse_args_preserves_command_flags(self):
        p = web_sandbox.parse_args(["npx", "tsc", "--noEmit", "-p", "."])
        self.assertFalse(p["serve"])
        self.assertEqual(p["cmd"], ["npx", "tsc", "--noEmit", "-p", "."])

        p2 = web_sandbox.parse_args(["--serve", "--repo=/tmp/r", "--", "npm", "run", "serve", "--port", "7212"])
        self.assertTrue(p2["serve"])
        self.assertEqual(p2["repo"], "/tmp/r")
        self.assertEqual(p2["cmd"], ["npm", "run", "serve", "--port", "7212"])

        with self.assertRaises(SystemExit):
            web_sandbox.parse_args(["--unknown-flag", "npm", "run", "build"])
        with self.assertRaises(SystemExit):
            web_sandbox.parse_args(["--serve"])

    def test_build_env_scrubs_secrets_and_preserves_port_vars(self):
        caller = {
            "PATH": "/usr/bin:/bin",
            "LANG": "en_CA.UTF-8",
            "CLAUDECODE": "1",
            "ANTIGRAVITY_AGENT": "1",
            "DEV_PORT": "user",
            "CLOUDFLARE_API_TOKEN": "secret-radar",
            "AGY_OAUTH_TOKEN": "secret-agy",
            "GEMINI_API_KEY": "secret-gemini",
            "SSH_AUTH_SOCK": "/run/user/1002/ssh",
        }
        env_build = web_sandbox.build_env(serve=False, data_dir="/data/priv", environ=caller)
        for secret in ("CLOUDFLARE_API_TOKEN", "AGY_OAUTH_TOKEN", "GEMINI_API_KEY", "SSH_AUTH_SOCK"):
            self.assertNotIn(secret, env_build)
        self.assertEqual(env_build["CLAUDECODE"], "1")
        self.assertEqual(env_build["DEV_PORT"], "user")
        self.assertEqual(env_build["HOME"], web_sandbox.JAIL_HOME)
        self.assertEqual(env_build["COSH_DATA_DIR"], web_sandbox.EMPTY_DATA_DIR)

        env_serve = web_sandbox.build_env(serve=True, data_dir="/data/priv", environ=caller)
        self.assertEqual(env_serve["COSH_DATA_DIR"], "/data/priv")

    def test_build_command_build_mode_is_netless_and_mounts_only_public_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            ext_nm = os.path.join(tmp, "main-checkout", "web", "node_modules")
            repo = self._make_repo(tmp, external_nm=ext_nm)
            with mock.patch("os.path.isdir", return_value=True):
                cmd = web_sandbox.build_command(
                    ["npm", "run", "build"],
                    repo_root=repo,
                    serve=False,
                    bwrap="/usr/bin/bwrap",
                    no_userns=True,
                )

            self.assertEqual(cmd[0], "/usr/bin/bwrap")
            self.assertIn("--unshare-all", cmd)
            self.assertNotIn("--share-net", cmd)
            self.assertIn("--disable-userns", cmd)
            self.assertEqual(cmd[cmd.index("--cap-drop") + 1], "ALL")

            tmpfs = {cmd[i + 1] for i, a in enumerate(cmd) if a == "--tmpfs"}
            self.assertLessEqual({"/home", "/protected", "/run/user", "/tmp"}, tmpfs)
            self.assertIn(os.path.join(os.path.realpath(ext_nm), ".vite-temp"), tmpfs)
            self.assertIn(os.path.join(os.path.realpath(ext_nm), ".vite"), tmpfs)

            ro_binds = [cmd[i + 2] for i, a in enumerate(cmd) if a == "--ro-bind"]
            for allowed in ("web", "summaries", "data/public", "config", "scripts/sentiment_prompts"):
                self.assertIn(os.path.join(repo, allowed), ro_binds)
            self.assertIn(os.path.realpath(ext_nm), ro_binds)
            for forbidden in ("cosh", ".git", "data/private"):
                self.assertNotIn(os.path.join(repo, forbidden), ro_binds)

            rw_binds = [cmd[i + 2] for i, a in enumerate(cmd) if a == "--bind"]
            self.assertEqual(rw_binds, [os.path.join(repo, "web", "dist")])
            self.assertEqual(cmd[-3:], ["npm", "run", "build"])

    def test_build_command_serve_mode_shares_net_and_mounts_only_r2_folders(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._make_repo(tmp)
            data_dir = os.path.join(tmp, "data", "private")
            os.makedirs(os.path.join(data_dir, "review-threads"))
            os.makedirs(os.path.join(data_dir, "feedback-people"))
            os.makedirs(os.path.join(data_dir, "comments"))
            for secret_or_raw in ("gerrit.sqlite", "sentiment.sqlite", "settings.json"):
                with open(os.path.join(data_dir, secret_or_raw), "w", encoding="utf-8") as f:
                    f.write("private")

            cmd = web_sandbox.build_command(
                ["npm", "run", "serve"],
                repo_root=repo,
                serve=True,
                data_dir=data_dir,
                bwrap="/usr/bin/bwrap",
                no_userns=True,
            )
            self.assertIn("--share-net", cmd)
            ro_targets = [cmd[i + 2] for i, a in enumerate(cmd) if a == "--ro-bind"]
            self.assertIn(os.path.join(data_dir, "review-threads"), ro_targets)
            self.assertIn(os.path.join(data_dir, "feedback-people"), ro_targets)
            self.assertNotIn(os.path.join(data_dir, "comments"), ro_targets)
            for secret_or_raw in ("gerrit.sqlite", "sentiment.sqlite", "settings.json"):
                self.assertNotIn(os.path.join(data_dir, secret_or_raw), ro_targets)

    def test_real_bwrap_isolation_when_available(self):
        bwrap = shutil.which("bwrap")
        if not bwrap or not web_sandbox._bwrap_netless_works(bwrap):
            self.skipTest("bubblewrap namespaces unavailable in this test environment")
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._make_repo(tmp)
            probe = (
                "import json, os, sys; "
                "ro_err = False\n"
                "try:\n"
                "    open('src/evil.js', 'w')\n"
                "except OSError:\n"
                "    ro_err = True\n"
                "open('dist/ok.txt', 'w').write('ok')\n"
                "print(json.dumps({"
                "'cosh_visible': os.path.exists('../cosh'), "
                "'secrets_visible': os.path.exists(os.path.expanduser('~/.secrets')), "
                "'protected_entries': os.listdir('/protected') if os.path.isdir('/protected') else [], "
                "'ro_blocked': ro_err"
                "}))"
            )
            res = web_sandbox.run_web(
                ["python3", "-c", probe],
                repo_root=repo,
                serve=False,
                environ={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "CLOUDFLARE_API_TOKEN": "top-secret"},
                capture_output=True,
            )
            self.assertEqual(res.returncode, 0, msg=res.stderr)
            got = json.loads(res.stdout.strip())
            self.assertFalse(got["cosh_visible"])
            self.assertFalse(got["secrets_visible"])
            self.assertEqual(got["protected_entries"], [])
            self.assertTrue(got["ro_blocked"])
            self.assertTrue(os.path.isfile(os.path.join(repo, "web", "dist", "ok.txt")))

    def test_main_execs_bwrap_directly(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = self._make_repo(tmp)
            with (
                mock.patch.object(web_sandbox, "find_bwrap", return_value=("/usr/bin/bwrap", True)),
                mock.patch("os.execvpe") as exec_mock,
            ):
                web_sandbox.main(["--serve", "--repo", repo, "--", "/usr/bin/node", "serve.mjs"])
            exec_mock.assert_called_once()
            prog, argv, env = exec_mock.call_args.args
            self.assertEqual(prog, "/usr/bin/bwrap")
            self.assertEqual(argv[0], "/usr/bin/bwrap")
            self.assertEqual(argv[-2:], ["/usr/bin/node", "serve.mjs"])
            self.assertEqual(env["HOME"], web_sandbox.JAIL_HOME)


if __name__ == "__main__":
    unittest.main()
