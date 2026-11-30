"""hooks.json のとおりに hook を起動したときのテスト

hooks.json の command (`python3 -E -s "${CLAUDE_PLUGIN_ROOT}/hooks/<入口>.py"`) を、
Claude Code と同じく sh -c で実行し、直接実行したときと同じ判定になることを確かめる。
- プラグインのディレクトリのパスに空白があっても起動できる (command のクォート)
- -E: PYTHONPATH などの PYTHON で始まる環境変数を読まない。
  標準ライブラリを差し替える PYTHONPATH があっても、判定が変わらない
- -s: 利用者の site-packages を読まない。そこにある usercustomize が動かない
python3 は、テストを流している Python (MIN_PYTHON) を呼ぶスクリプトに差し替える。
"""

import json
import os
import shlex
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Final

from _support import (
    AWS_GUARD_DIR,
    AWS_GUARD_HOOK,
    GH_FLOW_DIR,
    GH_FLOW_HOOK,
    HOOKS_JSON_PATH,
    ProjectTestCase,
    Run,
    bash_payload,
    encode_payload,
    run_hook,
    run_process,
)

# hooks.json の command に書く、プラグインのディレクトリの置き場所
PLUGIN_ROOT_PLACEHOLDER: Final = "${CLAUDE_PLUGIN_ROOT}"
PLUGIN_ROOT_ENV: Final = "CLAUDE_PLUGIN_ROOT"
# Claude Code が shell form の command を渡すシェル (macOS と Linux)
SHELL: Final = "sh"
SHELL_COMMAND_OPTION: Final = "-c"
# hooks.json の command が呼ぶ Python の名前。PATH の先頭に、同じ名前の差し替えを置く
PYTHON_COMMAND: Final = "python3"
# プラグインを置くディレクトリの名前。command のクォートを確かめるため、空白を入れる
PLUGIN_PARENT: Final = "plugin root"
# コピーしないもの (テストを流したときのバイトコード)
COPY_IGNORE: Final = ("__pycache__",)

# 差し替えたモジュールが、読み込まれたら出力に書く印
HIJACK_MARKER: Final = "hijacked"
# PYTHONPATH に置く、標準ライブラリの json を差し替えるモジュール。読まれると印を書いて落ちる
HIJACK_JSON: Final = f"import sys\nprint({HIJACK_MARKER!r})\nsys.exit(3)\n"
HIJACK_JSON_PATH: Final = Path("json.py")
# 利用者の site-packages に置く、Python の起動時に読まれるモジュール。読まれると印を書く
HIJACK_USERCUSTOMIZE: Final = f"print({HIJACK_MARKER!r})\n"
USERCUSTOMIZE_PATH: Final = Path("usercustomize.py")
# 利用者の site-packages の場所を決める環境変数 (-E でも site が読む) と、その場所を調べるスクリプト
USER_BASE_ENV: Final = "PYTHONUSERBASE"
USER_SITE_PROBE: Final = "import site\nprint(site.ENABLE_USER_SITE)\nprint(site.getusersitepackages())\n"
USER_SITE_ENABLED: Final = "True"
# hooks.json で付けるオプション。差し替えが効くことを確かめるとき、片方だけを付けて、もう一方の差し替えだけを効かせる
IGNORE_ENV_OPTION: Final = "-E"
NO_USER_SITE_OPTION: Final = "-s"
# 差し替えが効くことを確かめるスクリプト。json を読む (usercustomize は、起動したときに読まれる)
IMPORT_JSON_SCRIPT: Final = "import json"
PYTHON_COMMAND_OPTION: Final = "-c"

# プラグインごとの、止める入力と通す入力
GH_FLOW_PAYLOADS: Final = (
    bash_payload("gh pr create --title bad --head feature/issue-1/x --body x"),
    bash_payload("git commit -m '#1 feat: 検査を足す (repo)' -m '本文'"),
    bash_payload("git status"),
)
AWS_GUARD_PAYLOADS: Final = (
    bash_payload("terraform apply"),
    bash_payload("terraform plan"),
)


def hook_commands(plugin_dir: Path) -> list[str]:
    """プラグインの hooks.json の、PreToolUse の command をすべて返す"""
    hooks = json.loads((plugin_dir / HOOKS_JSON_PATH).read_text(encoding="utf-8"))
    return [handler["command"] for group in hooks["hooks"]["PreToolUse"] for handler in group["hooks"]]


class LaunchTest(ProjectTestCase):
    def setUp(self) -> None:
        self.project = self.make_labeled_project()
        self.work = self.make_project()
        # hooks.json の python3 を、テストを流している Python にする
        bin_dir = self.work / "bin"
        python = self.write_file(bin_dir, Path(PYTHON_COMMAND), f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n')
        python.chmod(0o755)
        self.path = f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"
        shell = shutil.which(SHELL)
        if shell is None:
            self.skipTest(f"{SHELL} がありません")
        self.shell = shell

    def copy_plugin(self, plugin_dir: Path) -> Path:
        """プラグインを、パスに空白のあるディレクトリにコピーする (インストールしたときと同じく、外を参照できない)"""
        target = self.work / PLUGIN_PARENT / plugin_dir.name
        shutil.copytree(plugin_dir, target, ignore=shutil.ignore_patterns(*COPY_IGNORE))
        return target

    def run_command(self, command: str, plugin_root: Path, payload: object, env: dict[str, str]) -> Run:
        """hooks.json の command を、プラグインのディレクトリを埋めて sh -c で実行する"""
        resolved = command.replace(PLUGIN_ROOT_PLACEHOLDER, str(plugin_root))
        overrides = {**env, PLUGIN_ROOT_ENV: str(plugin_root), "PATH": self.path}
        argv = [self.shell, SHELL_COMMAND_OPTION, resolved]
        return run_process(argv, encode_payload(payload), project=self.project, env=overrides)

    def hijack_env(self) -> dict[str, str]:
        """標準ライブラリの json を差し替える PYTHONPATH と、usercustomize を置いた利用者の site-packages の環境変数"""
        hijack_path = self.work / "hijack"
        self.write_file(hijack_path, HIJACK_JSON_PATH, HIJACK_JSON)
        user_base = self.work / "user base"
        env = {"PYTHONPATH": str(hijack_path), USER_BASE_ENV: str(user_base)}
        probe = subprocess.run(
            [sys.executable, IGNORE_ENV_OPTION, PYTHON_COMMAND_OPTION, USER_SITE_PROBE],
            capture_output=True,
            text=True,
            env={**os.environ, USER_BASE_ENV: str(user_base)},
            check=True,
        )
        enabled, site_packages = probe.stdout.splitlines()
        if enabled == USER_SITE_ENABLED:
            self.write_file(Path(site_packages), USERCUSTOMIZE_PATH, HIJACK_USERCUSTOMIZE)
        return env

    def assert_hijacked(self, env: dict[str, str], option: str) -> None:
        """option だけを付けて起動すると、もう一方の差し替えが効くこと (テストの前提) を確かめる。効かなければ飛ばす"""
        argv = [sys.executable, option, PYTHON_COMMAND_OPTION, IMPORT_JSON_SCRIPT]
        run = run_process(argv, project=self.project, env={**env, "PATH": self.path})
        if HIJACK_MARKER not in run.stdout:
            self.skipTest(f"この環境では差し替えが効きません ({option} 以外): {run.stdout!r}")

    def assert_same_as_direct(
        self, plugin_dir: Path, entry: Path, payloads: tuple[object, ...], env: dict[str, str]
    ) -> None:
        plugin_root = self.copy_plugin(plugin_dir)
        commands = hook_commands(plugin_dir)
        self.assertTrue(commands)
        for command in commands:
            for payload in payloads:
                with self.subTest(command=command, payload=payload):
                    expected = run_hook(entry, payload, project=self.project)
                    actual = self.run_command(command, plugin_root, payload, env)
                    self.assertNotIn(HIJACK_MARKER, actual.stdout)
                    # 止める理由に書く規約のパスは、コピーした先のものになるので、元のプラグインのパスに戻して比べる
                    stdout = actual.stdout.replace(str(plugin_root.resolve()), str(plugin_dir))
                    self.assertEqual(
                        (actual.returncode, stdout, actual.stderr),
                        (expected.returncode, expected.stdout, expected.stderr),
                    )

    def test_gh_flow(self) -> None:
        self.assert_same_as_direct(GH_FLOW_DIR, GH_FLOW_HOOK, GH_FLOW_PAYLOADS, {})

    def test_aws_guard(self) -> None:
        self.assert_same_as_direct(AWS_GUARD_DIR, AWS_GUARD_HOOK, AWS_GUARD_PAYLOADS, {})

    def test_ignore_pythonpath(self) -> None:
        """-E: PYTHONPATH で標準ライブラリを差し替えても、判定が変わらない"""
        env = self.hijack_env()
        # -s を付けて usercustomize を止め、PYTHONPATH だけが効くことを確かめる
        self.assert_hijacked(env, NO_USER_SITE_OPTION)
        self.assert_same_as_direct(GH_FLOW_DIR, GH_FLOW_HOOK, GH_FLOW_PAYLOADS, env)
        self.assert_same_as_direct(AWS_GUARD_DIR, AWS_GUARD_HOOK, AWS_GUARD_PAYLOADS, env)

    def test_ignore_user_site(self) -> None:
        """-s: 利用者の site-packages の usercustomize が動かない"""
        env = self.hijack_env()
        # -E を付けて PYTHONPATH を止め、usercustomize だけが効くことを確かめる
        self.assert_hijacked(env, IGNORE_ENV_OPTION)
        self.assert_same_as_direct(GH_FLOW_DIR, GH_FLOW_HOOK, GH_FLOW_PAYLOADS, env)
        self.assert_same_as_direct(AWS_GUARD_DIR, AWS_GUARD_HOOK, AWS_GUARD_PAYLOADS, env)


if __name__ == "__main__":
    unittest.main()
