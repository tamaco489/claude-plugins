"""すべての hook が、想定外の入力と、ロケールが UTF-8 でない環境で落ちないことのテスト

hook が例外で落ちると、Claude Code は止めるはずの操作を通してしまう。
読めない入力は、落ちずに「通す」(終了コード 0) にする。
ロケールが ASCII の環境でも、日本語の入力を読み、日本語の文言で止められる。
"""

import json
import unittest
from pathlib import Path
from typing import Final

from _support import (
    ALLOW,
    AWS_GUARD_CONFIG_PATH,
    AWS_GUARD_HOOK,
    COMMIT_HOOK,
    DENY,
    EXIT_DENY,
    EXIT_FAILURE,
    EXIT_SUCCESS,
    GH_FLOW_CONFIG_PATH,
    GH_FLOW_HOOKS,
    ISSUE_HOOK,
    LABELS_PATH,
    LABELS_TABLE,
    PR_HOOK,
    READ_LABELS_SCRIPT,
    SESSION_URL_HOOK,
    ProjectTestCase,
    aws_guard_decision,
    bash_payload,
    deny_reason,
    encode_payload,
    gh_flow_decision,
    gh_flow_output,
    run_hook,
    run_script,
    tool_payload,
)

# 標準入力に渡す、検査できない入力。どの hook でも通す
UNREADABLE_STDIN: Final[tuple[bytes, ...]] = (
    b"",
    b"not json",
    b"{",
    b"\xff\xfe\x00",
    b"[]",
    b"null",
    b"42",
    b'"Bash"',
    encode_payload({"tool_name": "Bash", "tool_input": "git commit -m bad"}),
    encode_payload({"tool_name": "Bash", "tool_input": ["terraform apply"]}),
    encode_payload({"tool_name": "Bash", "tool_input": None}),
)

# 辞書だが、値が想定外の入力。落ちずに通す
ODD_PAYLOADS: Final[tuple[object, ...]] = (
    {},
    {"tool_name": "Bash"},
    {"tool_name": "Bash", "tool_input": {}},
    {"tool_name": "Bash", "tool_input": {"command": 123}},
    {"tool_name": "Bash", "tool_input": {"command": None}},
    {"tool_name": "Bash", "tool_input": {"command": ["terraform", "apply"]}},
    {"tool_name": 1, "tool_input": {"command": "terraform apply"}},
    {"tool_name": None, "tool_input": {"command": "terraform apply"}},
    {"tool_name": "mcp__github__issue_write", "tool_input": {"method": ["create"]}},
    {"tool_name": "mcp__aws__run_script", "tool_input": {"code": 123}},
    {"tool_name": "Bash", "tool_input": {"command": "echo ok"}, "cwd": 123},
)

# ロケールが ASCII の環境。macOS と Linux の両方で ASCII になるよう、C ロケールにして、
# Python が C ロケールを UTF-8 に読み替える仕組み (PEP 538 の locale coercion、PEP 540 の UTF-8 モード) を止める。
# en_US.US-ASCII は Linux に無いことがあり、無いと C ロケール扱いで UTF-8 に読み替えられてしまう
ASCII_LOCALE_ENV: Final = {"LC_ALL": "C", "LANG": "C", "PYTHONCOERCECLOCALE": "0", "PYTHONUTF8": "0"}
# PYTHONIOENCODING があると、入出力の文字コードがそれになる
ASCII_LOCALE_REMOVED: Final = ("PYTHONIOENCODING", "LC_CTYPE")
# 上の環境の、子のプロセスの文字コードを調べるスクリプト。1 行に 1 つずつ書く
ENCODING_PROBE: Final = (
    "import locale, sys\n"
    "print(sys.stdin.encoding, sys.stdout.encoding, sys.stderr.encoding, locale.getpreferredencoding(), sep='\\n')\n"
)
ENCODING_PROBE_PATH: Final = Path("encoding_probe.py")
# 文字コードの名前に含まれていてはいけない語 (utf-8、UTF8 など)
UTF_MARKER: Final = "utf"

# 辞書でない・JSON でない・UTF-8 でない設定ファイル
BROKEN_CONFIGS: Final[tuple[str | bytes, ...]] = ("[]", '"x"', "null", "{broken", b"\xff\xfe", b'{"k": "\x80"}')

# 日本語を含む、規約に合わないコミット
JAPANESE_BAD_COMMIT: Final = "git commit -m '#1 feat: 日本語の件名 (未定義)' -m '本文を書く。'"


class UnreadableInputTest(ProjectTestCase):
    def setUp(self) -> None:
        self.project = self.make_labeled_project()

    def test_gh_flow(self) -> None:
        for hook in GH_FLOW_HOOKS:
            for stdin in UNREADABLE_STDIN:
                with self.subTest(hook=hook.name, stdin=stdin):
                    run = run_script(hook, stdin, project=self.project)
                    self.assertEqual(gh_flow_decision(run), ALLOW)
            for payload in ODD_PAYLOADS:
                with self.subTest(hook=hook.name, payload=payload):
                    run = run_hook(hook, payload, project=self.project)
                    self.assertEqual(gh_flow_decision(run), ALLOW)

    def test_aws_guard(self) -> None:
        for stdin in UNREADABLE_STDIN:
            with self.subTest(stdin=stdin):
                self.assertEqual(aws_guard_decision(run_script(AWS_GUARD_HOOK, stdin, project=self.project)), ALLOW)
        for payload in ODD_PAYLOADS:
            with self.subTest(payload=payload):
                self.assertEqual(aws_guard_decision(run_hook(AWS_GUARD_HOOK, payload, project=self.project)), ALLOW)


class BrokenConfigTest(ProjectTestCase):
    """設定ファイルが辞書でない・UTF-8 でないときは、無いときと同じに扱う"""

    def test_gh_flow(self) -> None:
        payload = tool_payload(
            "mcp__github__create_pull_request",
            {
                "title": "[Release] [setup] 初期設定",
                "head": "release/main-issue-12/setup",
                "base": "main",
                "body": "## 目的\n## 対応範囲\n## サブイシュー\n## マージ前の確認事項",
            },
        )
        for config in BROKEN_CONFIGS:
            with self.subTest(config=config):
                project = self.make_project()
                self.write_file(project, GH_FLOW_CONFIG_PATH, config)
                self.assertEqual(gh_flow_decision(run_hook(PR_HOOK, payload, project=project)), ALLOW)

    def test_aws_guard(self) -> None:
        """壊れた設定では just のレシピを止めないが、設定に関係なく止めるものは止める"""
        for config in BROKEN_CONFIGS:
            with self.subTest(config=config):
                project = self.make_project()
                self.write_file(project, AWS_GUARD_CONFIG_PATH, config)
                just = run_hook(AWS_GUARD_HOOK, bash_payload("just deploy"), project=project)
                self.assertEqual(aws_guard_decision(just), ALLOW)
                apply = run_hook(AWS_GUARD_HOOK, bash_payload("terraform apply"), project=project)
                self.assertEqual(aws_guard_decision(apply), DENY)

    def test_unreadable_labels(self) -> None:
        """ラベルの表が UTF-8 でなくても落ちず、読めないことを理由に止める"""
        project = self.make_project()
        self.write_file(project, LABELS_PATH, b"\xff\xfe| `repo` | `#ffffff` | x |")
        output = gh_flow_output(run_hook(COMMIT_HOOK, bash_payload(JAPANESE_BAD_COMMIT), project=project))
        self.assertIn("読み取れませんでした", deny_reason(output) or "")


class AsciiLocaleTest(ProjectTestCase):
    """ロケールが ASCII の環境で、日本語の入力を読み、日本語で止める"""

    def setUp(self) -> None:
        self.project = self.make_labeled_project()
        # テストの前提: この環境で、子のプロセスの入出力とロケールの文字コードが、本当に UTF-8 でなくなること。
        # なっていなければ、ASCII の環境を確かめないまま通ってしまうので、理由を出して飛ばす
        probe = self.write_file(self.project, ENCODING_PROBE_PATH, ENCODING_PROBE)
        run = run_script(probe, env=ASCII_LOCALE_ENV, removed_env=ASCII_LOCALE_REMOVED, cwd=self.project)
        self.assertEqual(run.returncode, EXIT_SUCCESS, run.stderr)
        encodings = run.stdout.split()
        if not encodings or any(UTF_MARKER in encoding.lower() for encoding in encodings):
            self.skipTest(f"この環境ではロケールを ASCII にできません: {encodings}")

    def run_ascii(self, hook: Path, hook_payload: object) -> tuple[int, str, str]:
        run = run_hook(hook, hook_payload, project=self.project, env=ASCII_LOCALE_ENV, removed_env=ASCII_LOCALE_REMOVED)
        return run.returncode, run.stdout, run.stderr

    def test_gh_flow(self) -> None:
        cases: tuple[tuple[Path, object, str], ...] = (
            (COMMIT_HOOK, bash_payload(JAPANESE_BAD_COMMIT), "スコープ '未定義'"),
            (ISSUE_HOOK, bash_payload("gh issue create --title 日本語 --body 本文"), "タイトルが規約に合っていません"),
            (
                PR_HOOK,
                tool_payload("mcp__github__create_pull_request", {"title": "日本語", "head": "feature/issue-1/x"}),
                "'日本語'",
            ),
            (SESSION_URL_HOOK, bash_payload("gh pr comment 1 --body '見て claude.ai/code/session_x'"), "セッション"),
        )
        for hook, payload, expected in cases:
            with self.subTest(hook=hook.name):
                returncode, stdout, stderr = self.run_ascii(hook, payload)
                self.assertEqual((returncode, stderr), (EXIT_SUCCESS, ""))
                output = json.loads(stdout)
                self.assertIn(expected, deny_reason(output) or "")

    def test_gh_flow_allow(self) -> None:
        command = "git commit -m '#1 feat: 日本語の件名 (repo)' -m '本文を書く。'"
        self.assertEqual(self.run_ascii(COMMIT_HOOK, bash_payload(command)), (EXIT_SUCCESS, "{}\n", ""))

    def test_aws_guard(self) -> None:
        returncode, stdout, stderr = self.run_ascii(AWS_GUARD_HOOK, bash_payload("echo 日本語 && terraform apply"))
        self.assertEqual(returncode, EXIT_DENY)
        self.assertEqual(stdout, "")
        self.assertIn("AWS を変更する操作", stderr)
        allow = self.run_ascii(AWS_GUARD_HOOK, bash_payload("echo 日本語 && terraform plan"))
        self.assertEqual(allow, (EXIT_SUCCESS, "", ""))

    def test_read_labels(self) -> None:
        self.write_file(self.project, LABELS_PATH, LABELS_TABLE)
        run = run_script(READ_LABELS_SCRIPT, cwd=self.project, env=ASCII_LOCALE_ENV, removed_env=ASCII_LOCALE_REMOVED)
        self.assertEqual(run.returncode, EXIT_SUCCESS, run.stderr)
        self.assertIn("ドキュメント", run.stdout)
        failed = run_script(
            READ_LABELS_SCRIPT,
            args=["存在しない.md"],
            cwd=self.project,
            env=ASCII_LOCALE_ENV,
            removed_env=ASCII_LOCALE_REMOVED,
        )
        self.assertEqual(failed.returncode, EXIT_FAILURE)
        self.assertIn("存在しない.md", failed.stderr)


if __name__ == "__main__":
    unittest.main()
