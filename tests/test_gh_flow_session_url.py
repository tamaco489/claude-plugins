"""gh-flow のセッション URL の検査 (_session_url.py) のテスト

git commit / gh pr / gh issue / gh api のコマンドと、GitHub に書き込む MCP のツールの入力に、
Claude のセッション URL が含まれていれば止める。--body-file などで渡したファイルの中身も見る。
"""

import os
import unittest
from pathlib import Path
from typing import Final

from _support import (
    ALLOW,
    DENY,
    SESSION_URL_CHECK,
    ProjectTestCase,
    bash_payload,
    gh_flow_decision,
    run_check,
    tool_payload,
)

SESSION_URL: Final = "https://claude.ai/code/session_01AbCdEf"

# プロジェクトに置くファイル: URL を含むもの、含まないもの
WITH_URL: Final = "with-url.md"
WITHOUT_URL: Final = "without-url.md"

# 渡したファイルから読む上限 (バイト。_session_url.py の MAX_FILE_BYTES と同じ)。これより後ろの URL は見ない
MAX_FILE_BYTES: Final = 1024 * 1024
# 名前付きパイプ。書く側がいないので、開くと止まる
FIFO: Final = "body.fifo"

# Bash のコマンド。ファイルの相対パスは、hook のカレントディレクトリ (プロジェクトのルート) から読む
BASH_CASES: Final = (
    (f'git commit -m "#1 feat: x (repo)" -m "{SESSION_URL}"', DENY),
    (f"git -C . commit -m 'x {SESSION_URL}'", DENY),
    (f"gh pr create --title x --body '{SESSION_URL}'", DENY),
    (f"gh issue comment 3 --body '{SESSION_URL}'", DENY),
    (f"gh api repos/o/r/issues -f body='{SESSION_URL}'", DENY),
    (f"git commit -F - <<'EOF'\n#1 feat: x (repo)\n\n{SESSION_URL}\nEOF", DENY),
    (f"echo ok && gh pr edit 3 --body '{SESSION_URL}'", DENY),
    # 渡したファイルの中身
    (f"gh pr create --title x --body-file {WITH_URL}", DENY),
    (f"gh pr create --title x --body-file={WITH_URL}", DENY),
    (f"gh issue create --title x -F {WITH_URL}", DENY),
    (f"git commit -F {WITH_URL}", DENY),
    (f"git commit --file={WITH_URL}", DENY),
    (f"gh api repos/o/r/issues -F body=@{WITH_URL}", DENY),
    (f"gh api graphql --input {WITH_URL}", DENY),
    (f"gh pr create --title x --body-file {WITHOUT_URL}", ALLOW),
    (f"gh api repos/o/r/issues -F body=@{WITHOUT_URL}", ALLOW),
    (f"git commit -F {WITHOUT_URL}", ALLOW),
    # 読めないファイルと標準入力は、含まないものとする
    ("gh pr create --title x --body-file missing.md", ALLOW),
    ("gh pr create --title x --body-file -", ALLOW),
    # 通常のファイルでないもの (読み終わらないデバイス、ディレクトリ) は読まない
    ("gh pr create --title x --body-file /dev/zero", ALLOW),
    ("gh api repos/o/r/issues -F body=@/dev/zero", ALLOW),
    ("gh pr create --title x --body-file .", ALLOW),
    # gh api の -F key=value はファイルではない
    (f"gh api repos/o/r/issues -F title={WITH_URL}", ALLOW),
    ("git commit -m '#1 feat: x (repo)' -m 本文", ALLOW),
    # 対象でないコマンド
    (f"echo {SESSION_URL}", ALLOW),
    (f"curl {SESSION_URL}", ALLOW),
    (f"cat {WITH_URL}", ALLOW),
    (f"git log --grep '{SESSION_URL}'", ALLOW),
)

# MCP のツールの入力
MCP_CASES: Final[tuple[tuple[str, dict[str, object], str], ...]] = (
    ("mcp__github__add_issue_comment", {"body": f"見て: {SESSION_URL}"}, DENY),
    ("mcp__github__create_pull_request", {"title": "x", "body": SESSION_URL}, DENY),
    ("mcp__github__create_or_update_file", {"content": {"nested": [SESSION_URL]}}, DENY),
    ("mcp__claude_ai_Mermaid_Chart__create_pr", {"body": SESSION_URL}, DENY),
    ("mcp__claude_ai_Mermaid_Chart__push_file", {"content": SESSION_URL}, DENY),
    ("mcp__github__add_issue_comment", {"body": "https://claude.com/claude-code"}, ALLOW),
    ("mcp__github__issue_write", {"method": "create", "title": "x", "body": "本文"}, ALLOW),
    # GitHub に書き込まないツールは見ない
    ("mcp__claude_ai_Mermaid_Chart__render", {"body": SESSION_URL}, ALLOW),
    ("Write", {"content": SESSION_URL, "file_path": "notes.md"}, ALLOW),
)


class SessionUrlTest(ProjectTestCase):
    def setUp(self) -> None:
        self.project = self.make_project()
        self.write_file(self.project, Path(WITH_URL), f"本文\n\n{SESSION_URL}\n")
        self.write_file(self.project, Path(WITHOUT_URL), "本文\n")

    def decision(self, payload: dict[str, object]) -> str:
        return gh_flow_decision(run_check(SESSION_URL_CHECK, payload, project=self.project))

    def test_bash(self) -> None:
        for command, expected in BASH_CASES:
            with self.subTest(command=command):
                self.assertEqual(self.decision(bash_payload(command)), expected)

    def test_absolute_path(self) -> None:
        """絶対パスで渡したファイルも読む"""
        command = f"gh pr create --title x --body-file {self.project / WITH_URL}"
        self.assertEqual(self.decision(bash_payload(command)), DENY)

    def test_fifo(self) -> None:
        """名前付きパイプは開かずに通す (開くと、書く側が現れるまで hook が止まる)"""
        os.mkfifo(self.project / FIFO)
        for command in (f"gh pr create --title x --body-file {FIFO}", f"gh api repos/o/r/issues -F body=@{FIFO}"):
            with self.subTest(command=command):
                self.assertEqual(self.decision(bash_payload(command)), ALLOW)

    def test_file_size_limit(self) -> None:
        """先頭の MAX_FILE_BYTES バイトの中の URL だけを見る"""
        cases = (
            ("near.md", b"x" * (MAX_FILE_BYTES - len(SESSION_URL)) + SESSION_URL.encode(), DENY),
            ("far.md", b"x" * MAX_FILE_BYTES + SESSION_URL.encode(), ALLOW),
            # UTF-8 として正しくないファイルも、バイト列のまま探す
            ("latin1.md", b"\xff\xfe " + SESSION_URL.encode(), DENY),
        )
        for name, content, expected in cases:
            with self.subTest(name=name):
                self.write_file(self.project, Path(name), content)
                command = f"gh pr create --title x --body-file {name}"
                self.assertEqual(self.decision(bash_payload(command)), expected)

    def test_mcp(self) -> None:
        for tool, args, expected in MCP_CASES:
            with self.subTest(tool=tool, args=args):
                self.assertEqual(self.decision(tool_payload(tool, args)), expected)


if __name__ == "__main__":
    unittest.main()
