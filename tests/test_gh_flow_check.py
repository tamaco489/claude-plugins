"""gh-flow の hook の入口 (check.py) のテスト

入口は、ツールに関係する検査だけを 1 つのプロセスで順に流し、判定を 1 つにまとめる。
- ツールごとに、関係する検査だけが流れること (hooks.json の matcher で入口が呼ばれることも含む)
- 複数の検査が止めたとき、止める理由をすべて、決まった順につなぐこと。補足 (systemMessage) も残すこと
- 1 つの検査が想定外の例外で落ちても、その検査は通すものとして扱い、残りの検査の判定を出すこと
検査ごとの規約は、test_gh_flow_commit_message.py などで、検査を 1 つずつ流して確かめる。
"""

import json
import re
import sys
import unittest
from typing import Final

from _support import (
    ALLOW,
    COMMIT_CHECK,
    DENY,
    EXIT_SUCCESS,
    GH_FLOW_DIR,
    GH_FLOW_HOOK,
    GH_FLOW_HOOKS_DIR,
    HOOKS_JSON_PATH,
    ISSUE_CHECK,
    LONG_VALUE_CHARS,
    MAX_TRUNCATED_OUTPUT_CHARS,
    PR_CHECK,
    SESSION_URL_CHECK,
    TRUNCATED_MARK,
    ProjectTestCase,
    Run,
    bash_payload,
    deny_reason,
    encode_payload,
    gh_flow_decision,
    gh_flow_output,
    run_check,
    run_hook,
    run_process,
    tool_payload,
)

SESSION_URL: Final = "https://claude.ai/code/session_01AbCdEf"

# 複数の検査の、止める理由と補足をつなぐ区切り (_github_rules.py の VERDICT_SEPARATOR)
VERDICT_SEPARATOR: Final = "\n\n"

# どの検査が流れても止めるように作った、ツールの引数。
# command はコミット・Issue・PR のすべてが規約に合わず、セッション URL を含む。MCP の引数も同じ
ALL_BAD_COMMAND: Final = (
    f"git commit -m '#1 feat: x (unknown)' -m '本文' && "
    f"gh issue create --title bad --body x && "
    f"gh pr create --title bad --head bad --body '{SESSION_URL}'"
)
ALL_BAD_INPUT: Final[dict[str, object]] = {
    "command": ALL_BAD_COMMAND,
    "method": "create",
    "title": "bad",
    "head": "bad",
    "body": SESSION_URL,
}

# ツールごとに流れるはずの検査 (流す順)
TOOL_CHECKS: Final[dict[str, tuple[str, ...]]] = {
    "Bash": (COMMIT_CHECK, ISSUE_CHECK, PR_CHECK, SESSION_URL_CHECK),
    "mcp__github__issue_write": (ISSUE_CHECK, SESSION_URL_CHECK),
    "mcp__github__create_pull_request": (PR_CHECK, SESSION_URL_CHECK),
    "mcp__github__add_issue_comment": (SESSION_URL_CHECK,),
    "mcp__github__create_or_update_file": (SESSION_URL_CHECK,),
    "mcp__claude_ai_Mermaid_Chart__create_pr": (SESSION_URL_CHECK,),
    "mcp__claude_ai_Mermaid_Chart__create_issue": (SESSION_URL_CHECK,),
    "mcp__claude_ai_Mermaid_Chart__push_file": (SESSION_URL_CHECK,),
    # GitHub に書き込まないツール。hooks.json の matcher にも一致しない
    "mcp__claude_ai_Mermaid_Chart__render": (),
    "Write": (),
}

# hooks.json の matcher のうち、Claude Code が完全一致 (| か , で区切った一覧) として扱うもの。
# それ以外の文字を含むものは、JavaScript の正規表現として、どこかに一致すればよい (先頭に固定しない)
EXACT_MATCHER: Final = re.compile(r"[A-Za-z0-9_\-|, ]*")
EXACT_MATCHER_SEPARATOR: Final = re.compile(r"\s*[|,]\s*")

# 入口 (check.py) を、指定した検査のモジュールの check() を例外で落ちる関数に差し替えて流すスクリプト。
# 引数は hooks/ のパスと、落とすモジュールの名前と、例外の文言の後ろに足す x の数。
# 本体には仕掛けを入れず、テストの中だけで差し替える
BROKEN_CHECK_SCRIPT: Final = """
import sys

sys.path.insert(0, sys.argv[1])
import check

broken = sys.argv[2]
padding = "x" * int(sys.argv[3])


def fail(payload):
    raise RuntimeError("テストのために落とす\\x1b[31m\\n2 行目" + padding)


def replace(runs):
    return tuple(fail if run.__module__ == broken else run for run in runs)


fail.__module__ = broken
fail.__qualname__ = "check"
for tool, runs in list(check.CHECKS_BY_TOOL.items()):
    check.CHECKS_BY_TOOL[tool] = replace(runs)
check.GITHUB_WRITE_CHECKS = replace(check.GITHUB_WRITE_CHECKS)
sys.exit(check.main())
"""
PYTHON_COMMAND_OPTION: Final = "-c"
# 落ちた検査について、stderr に書かれるはずの語
BROKEN_ERROR: Final = "RuntimeError"
# 例外の文言に足す x の数。ふだんは足さず、長い文言を切ることを確かめるときだけ足す
NO_PADDING: Final = 0

# 規約に合うメッセージで、subject が長いコミット (止めずに、systemMessage で知らせる)
LONG_SUBJECT: Final = f"#12 feat: {'あ' * 50} (repo)"


def matcher_matches(matcher: str, tool: str) -> bool:
    """hooks.json の matcher が、ツールの名前に一致するかを、Claude Code と同じ決まりで返す"""
    if EXACT_MATCHER.fullmatch(matcher):
        return tool in EXACT_MATCHER_SEPARATOR.split(matcher.strip())
    return re.search(matcher, tool) is not None


class CheckEntryTest(ProjectTestCase):
    def setUp(self) -> None:
        self.project = self.make_labeled_project()

    def run_entry(self, payload: dict[str, object]) -> Run:
        return run_hook(GH_FLOW_HOOK, payload, project=self.project)

    def reasons_of(self, checks: tuple[str, ...], payload: dict[str, object]) -> list[str]:
        """検査を 1 つずつ流し、止めたものの理由を、流した順に返す"""
        reasons = (deny_reason(gh_flow_output(run_check(check, payload, project=self.project))) for check in checks)
        return [reason for reason in reasons if reason is not None]

    def test_checks_by_tool(self) -> None:
        """入口の判定は、そのツールに関係する検査を 1 つずつ流して止めた理由を、順につないだものになる"""
        for tool, checks in TOOL_CHECKS.items():
            with self.subTest(tool=tool):
                payload = tool_payload(tool, ALL_BAD_INPUT)
                expected = self.reasons_of(checks, payload)
                # 関係する検査は、どれもこの入力を止める
                self.assertEqual(len(expected), len(checks))
                reason = deny_reason(gh_flow_output(self.run_entry(payload)))
                self.assertEqual(reason, VERDICT_SEPARATOR.join(expected) if expected else None)

    def test_unrelated_checks_do_not_run(self) -> None:
        """関係しないツールでは、入力を止めるはずの検査も流さない

        コミットメッセージの検査は、ツールの名前を見ずに command を読む。入口がツールで選ばなければ止まる。
        """
        for tool, checks in TOOL_CHECKS.items():
            if COMMIT_CHECK in checks:
                continue
            with self.subTest(tool=tool):
                payload = tool_payload(tool, ALL_BAD_INPUT)
                commit_reasons = self.reasons_of((COMMIT_CHECK,), payload)
                self.assertEqual(len(commit_reasons), 1)
                self.assertNotIn(commit_reasons[0], deny_reason(gh_flow_output(self.run_entry(payload))) or "")

    def test_hooks_json_matchers(self) -> None:
        """hooks.json の matcher は、検査が関係するツールでだけ入口を呼ぶ。入口は 1 回だけ呼ばれる"""
        hooks = json.loads((GH_FLOW_DIR / HOOKS_JSON_PATH).read_text(encoding="utf-8"))
        groups = hooks["hooks"]["PreToolUse"]
        for tool, checks in TOOL_CHECKS.items():
            with self.subTest(tool=tool):
                commands = [
                    handler["command"]
                    for group in groups
                    if matcher_matches(group["matcher"], tool)
                    for handler in group["hooks"]
                ]
                self.assertEqual(len(commands), 1 if checks else 0)
                self.assertTrue(all(GH_FLOW_HOOK.name in command for command in commands))

    def test_pr_and_session_url(self) -> None:
        """セッション URL を含み、タイトルも規約に合わない gh pr create は、両方の理由で止める"""
        command = f"gh pr create --title bad --head feature/issue-1/x --body '{SESSION_URL}'"
        reason = deny_reason(gh_flow_output(self.run_entry(bash_payload(command))))
        self.assertIsNotNone(reason)
        pr = reason or ""
        title_at = pr.find("PR のタイトルが規約に合っていません")
        session_at = pr.find("セッション URL")
        self.assertGreaterEqual(title_at, 0)
        # 決まった順 (PR、セッション URL) につなぐ
        self.assertGreater(session_at, title_at)

    def test_issue_write(self) -> None:
        """mcp__github__issue_write では、Issue とセッション URL の両方を検査する"""
        args = {"method": "create", "title": "bad", "body": f"本文 {SESSION_URL}"}
        reason = deny_reason(gh_flow_output(self.run_entry(tool_payload("mcp__github__issue_write", args))))
        self.assertIn("Issue のタイトルが規約に合っていません", reason or "")
        self.assertIn("セッション URL", reason or "")

    def test_add_issue_comment(self) -> None:
        """mcp__github__add_issue_comment では、セッション URL だけを検査する"""
        args = {"method": "create", "title": "bad", "body": "本文"}
        self.assertEqual(gh_flow_decision(self.run_entry(tool_payload("mcp__github__add_issue_comment", args))), ALLOW)
        args["body"] = SESSION_URL
        reason = deny_reason(gh_flow_output(self.run_entry(tool_payload("mcp__github__add_issue_comment", args))))
        self.assertIn("セッション URL", reason or "")
        self.assertNotIn("Issue のタイトル", reason or "")

    def test_deny_with_system_message(self) -> None:
        """ほかの検査が止めても、補足 (subject が長いこと) を残す"""
        command = f"git commit -m '{LONG_SUBJECT}' -m '本文 {SESSION_URL}'"
        output = gh_flow_output(self.run_entry(bash_payload(command)))
        self.assertIn("セッション URL", deny_reason(output) or "")
        self.assertIn(f"{len(LONG_SUBJECT)} 文字", str(output.get("systemMessage")))

    def test_allow(self) -> None:
        """どの検査も止めなければ、空の JSON で通す"""
        cases = (
            bash_payload("git status"),
            bash_payload("git commit -m '#1 feat: 検査を足す (repo)' -m '本文'"),
            tool_payload("mcp__github__add_issue_comment", {"body": "本文"}),
            tool_payload("Write", ALL_BAD_INPUT),
        )
        for payload in cases:
            with self.subTest(payload=payload):
                run = self.run_entry(payload)
                self.assertEqual(gh_flow_decision(run), ALLOW)
                self.assertEqual(run.stdout, "{}\n")

    def run_broken(self, broken: str, payload: dict[str, object], padding: int = NO_PADDING) -> Run:
        argv = [
            sys.executable,
            PYTHON_COMMAND_OPTION,
            BROKEN_CHECK_SCRIPT,
            str(GH_FLOW_HOOKS_DIR),
            broken,
            str(padding),
        ]
        return run_process(argv, encode_payload(payload), project=self.project)

    def test_broken_check_is_isolated(self) -> None:
        """1 つの検査が例外で落ちても、残りの検査の理由だけをつないで止め、落ちたことを stderr に書く"""
        for tool in ("Bash", "mcp__github__issue_write", "mcp__github__create_pull_request"):
            checks = TOOL_CHECKS[tool]
            payload = tool_payload(tool, ALL_BAD_INPUT)
            for broken in checks:
                with self.subTest(tool=tool, broken=broken):
                    run = self.run_broken(broken, payload)
                    self.assertEqual(run.returncode, EXIT_SUCCESS)
                    self.assertIn(f"{broken}.check", run.stderr)
                    self.assertIn(BROKEN_ERROR, run.stderr)
                    others = tuple(check for check in checks if check != broken)
                    expected = VERDICT_SEPARATOR.join(self.reasons_of(others, payload))
                    self.assertEqual(deny_reason(json.loads(run.stdout)), expected)

    def test_broken_only_check_allows(self) -> None:
        """流す検査が 1 つだけで、それが落ちたら通す"""
        payload = tool_payload("mcp__github__add_issue_comment", {"body": SESSION_URL})
        run = self.run_broken(SESSION_URL_CHECK, payload)
        self.assertEqual((run.returncode, run.stdout), (EXIT_SUCCESS, "{}\n"))
        self.assertIn(BROKEN_ERROR, run.stderr)
        # 例外の文言の ESC と改行は、エスケープして 1 行で書く
        self.assertNotIn("\x1b", run.stderr)
        self.assertEqual(run.stderr.count("\n"), 1)
        self.assertIn("\\x1b[31m\\n2 行目", run.stderr)

    def test_broken_message_is_truncated(self) -> None:
        """例外の文言が長くても、上限の長さで切って stderr に書く"""
        payload = tool_payload("mcp__github__add_issue_comment", {"body": SESSION_URL})
        run = self.run_broken(SESSION_URL_CHECK, payload, LONG_VALUE_CHARS)
        self.assertEqual((run.returncode, run.stdout), (EXIT_SUCCESS, "{}\n"))
        self.assertLess(len(run.stderr), MAX_TRUNCATED_OUTPUT_CHARS)
        self.assertIn(f"x'{TRUNCATED_MARK}", run.stderr)

    def test_deny_decision(self) -> None:
        self.assertEqual(gh_flow_decision(self.run_entry(bash_payload(ALL_BAD_COMMAND))), DENY)


if __name__ == "__main__":
    unittest.main()
