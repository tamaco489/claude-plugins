"""gh-flow の Issue と PR の検査 (_issue.py、_pr.py) のテスト

GitHub MCP のツール (issue_write、create_pull_request) と、Bash の gh issue create / gh pr create の両方で、
タイトル・本文の見出し・ブランチ名・base を検査する。
プロジェクトの .claude/gh-flow.json の release_branch で、リリース PR とサブ PR を使うかが変わる。
"""

import shlex
import shutil
import subprocess
import unittest
from pathlib import Path
from typing import Final

from _support import (
    ALLOW,
    DENY,
    GH_FLOW_CONFIG_PATH,
    ISSUE_CHECK,
    PR_CHECK,
    ProjectTestCase,
    bash_payload,
    child_env,
    gh_flow_decision,
    run_check,
    tool_payload,
)

ISSUE_WRITE_TOOL: Final = "mcp__github__issue_write"
CREATE_PR_TOOL: Final = "mcp__github__create_pull_request"

# テンプレートの見出しを揃えた本文
MAIN_ISSUE_BODY: Final = "## 目的\n\nx\n\n## リリースブランチ\n\nx\n\n## 完了条件\n\nx"
SCOPED_ISSUE_BODY: Final = "## 概要\n\nx\n\n## 作業ブランチ\n\nx\n\n## やること\n\nx\n\n## 完了条件\n\nx"
RELEASE_PR_BODY: Final = "## 目的\n\nx\n\n## 対応範囲\n\nx\n\n## サブイシュー\n\nx\n\n## マージ前の確認事項\n\nx"
OTHER_PR_BODY: Final = "## 概要\n\nx\n\n## 変更内容\n\nx\n\n## 動作確認\n\nx"

MAIN_TITLE: Final = "[main] [milestone-3] 検査を足す"
SUB_ISSUE_TITLE: Final = "[sub] [feat] 検査を足す"
SINGLE_ISSUE_TITLE: Final = "[feat] 検査を足す"

RELEASE_BRANCH: Final = "release/main-issue-12/setup"
SUB_BRANCH: Final = "feature/sub-issue-13/buf-init"
SINGLE_BRANCH: Final = "feature/issue-14/add-check"
RELEASE_TITLE: Final = "[Release] [setup] 初期設定"
SUB_PR_TITLE: Final = "[sub] [setup] buf を入れる"
SINGLE_PR_TITLE: Final = "[issue-14] [feat] 検査を足す"
MAIN_BRANCH: Final = "main"

# --body-file で渡す本文のファイル (中身は読まない)
BODY_FILE: Final = "body.md"

# MCP の issue_write の引数 (method: create)。期待する結果と組にする
ISSUE_MCP_CASES: Final[tuple[tuple[dict[str, object], str], ...]] = (
    ({"title": MAIN_TITLE, "body": MAIN_ISSUE_BODY}, ALLOW),
    ({"title": "[main] [release] 検査を足す", "body": MAIN_ISSUE_BODY}, ALLOW),
    ({"title": SINGLE_ISSUE_TITLE, "body": SCOPED_ISSUE_BODY}, ALLOW),
    ({"title": SUB_ISSUE_TITLE, "body": SCOPED_ISSUE_BODY}, ALLOW),
    ({"title": SUB_ISSUE_TITLE, "body": SCOPED_ISSUE_BODY, "parent_issue_number": 3}, ALLOW),
    # 親のある Issue は、サブ Issue のタイトルでなければならない
    ({"title": SINGLE_ISSUE_TITLE, "body": SCOPED_ISSUE_BODY, "parent_issue_number": 3}, DENY),
    # メイン Issue に、単体 Issue の見出しの本文
    ({"title": MAIN_TITLE, "body": SCOPED_ISSUE_BODY}, DENY),
    ({"title": SINGLE_ISSUE_TITLE, "body": MAIN_ISSUE_BODY}, DENY),
    ({"title": "検査を足す", "body": SCOPED_ISSUE_BODY}, DENY),
    ({"title": "[feature] 検査を足す", "body": SCOPED_ISSUE_BODY}, DENY),
    ({"title": "[main] [milestone-x] 検査を足す", "body": MAIN_ISSUE_BODY}, DENY),
    ({"title": SINGLE_ISSUE_TITLE, "body": ""}, DENY),
    ({"title": SINGLE_ISSUE_TITLE, "body": f"{SCOPED_ISSUE_BODY}\n<!-- 書き方 -->"}, DENY),
    # title や body が文字列でない・null・無い
    ({"title": 123, "body": SCOPED_ISSUE_BODY}, DENY),
    ({"title": None, "body": SCOPED_ISSUE_BODY}, DENY),
    ({"body": SCOPED_ISSUE_BODY}, DENY),
    ({"title": SINGLE_ISSUE_TITLE, "body": None}, DENY),
    ({"title": SINGLE_ISSUE_TITLE, "body": ["## 概要"]}, DENY),
    ({"title": SINGLE_ISSUE_TITLE}, DENY),
)


def gh_issue(title: str, body: str | None) -> str:
    """gh issue create のコマンドを作る。body が None なら --body-file で渡す"""
    body_args = f"--body-file {BODY_FILE}" if body is None else f"--body {shlex.quote(body)}"
    return f"gh issue create --title {shlex.quote(title)} {body_args}"


# Bash の gh issue create
ISSUE_GH_CASES: Final = (
    (gh_issue(MAIN_TITLE, MAIN_ISSUE_BODY), ALLOW),
    (gh_issue(SINGLE_ISSUE_TITLE, SCOPED_ISSUE_BODY), ALLOW),
    (gh_issue(SUB_ISSUE_TITLE, SCOPED_ISSUE_BODY), ALLOW),
    (f"git push && {gh_issue(SINGLE_ISSUE_TITLE, SCOPED_ISSUE_BODY)}", ALLOW),
    # --body-file の本文は読めないので検査しない。タイトルは検査する
    (gh_issue(SINGLE_ISSUE_TITLE, None), ALLOW),
    (gh_issue("検査を足す", None), DENY),
    (gh_issue("検査を足す", SCOPED_ISSUE_BODY), DENY),
    (gh_issue(SINGLE_ISSUE_TITLE, MAIN_ISSUE_BODY), DENY),
    (gh_issue(MAIN_TITLE, "本文"), DENY),
    ("gh issue create", DENY),
    (f"echo ok; {gh_issue('検査を足す', SCOPED_ISSUE_BODY)}", DENY),
    # 作成でない gh issue と、文字列の中の gh issue create は検査しない
    ("gh issue list", ALLOW),
    ("gh issue edit 3 --title 検査を足す", ALLOW),
    ("echo 'gh issue create --title bad'", ALLOW),
    ("cat <<'EOF' > notes.md\ngh issue create --title bad\nEOF", ALLOW),
)


def pr_mcp(title: object, head: object, base: object, body: object) -> dict[str, object]:
    """create_pull_request の引数を作る"""
    return {"title": title, "head": head, "base": base, "body": body}


# MCP の create_pull_request (release_branch が既定の true のとき)
PR_MCP_CASES: Final[tuple[tuple[dict[str, object], str], ...]] = (
    (pr_mcp(RELEASE_TITLE, RELEASE_BRANCH, MAIN_BRANCH, RELEASE_PR_BODY), ALLOW),
    (pr_mcp(SUB_PR_TITLE, SUB_BRANCH, RELEASE_BRANCH, OTHER_PR_BODY), ALLOW),
    (pr_mcp(SINGLE_PR_TITLE, SINGLE_BRANCH, MAIN_BRANCH, OTHER_PR_BODY), ALLOW),
    # ブランチ名
    (pr_mcp(SINGLE_PR_TITLE, "feature/foo", MAIN_BRANCH, OTHER_PR_BODY), DENY),
    (pr_mcp(SINGLE_PR_TITLE, "feature/issue-x/foo", MAIN_BRANCH, OTHER_PR_BODY), DENY),
    # リリース PR
    (pr_mcp("[Release] 初期設定", RELEASE_BRANCH, MAIN_BRANCH, RELEASE_PR_BODY), DENY),
    (pr_mcp(RELEASE_TITLE, RELEASE_BRANCH, "develop", RELEASE_PR_BODY), DENY),
    (pr_mcp(RELEASE_TITLE, RELEASE_BRANCH, MAIN_BRANCH, OTHER_PR_BODY), DENY),
    # サブ PR
    (pr_mcp(SINGLE_PR_TITLE, SUB_BRANCH, RELEASE_BRANCH, OTHER_PR_BODY), DENY),
    (pr_mcp(SUB_PR_TITLE, SUB_BRANCH, MAIN_BRANCH, OTHER_PR_BODY), DENY),
    (pr_mcp(SUB_PR_TITLE, SUB_BRANCH, RELEASE_BRANCH, RELEASE_PR_BODY), DENY),
    # 単体 PR
    (pr_mcp("[issue-14] 検査を足す", SINGLE_BRANCH, MAIN_BRANCH, OTHER_PR_BODY), DENY),
    (pr_mcp(SINGLE_PR_TITLE, SINGLE_BRANCH, MAIN_BRANCH, ""), DENY),
    (pr_mcp(SINGLE_PR_TITLE, SINGLE_BRANCH, MAIN_BRANCH, f"{OTHER_PR_BODY}\n<!-- 書き方 -->"), DENY),
    # title や body が文字列でない・null
    (pr_mcp(None, SINGLE_BRANCH, MAIN_BRANCH, OTHER_PR_BODY), DENY),
    (pr_mcp(14, SINGLE_BRANCH, MAIN_BRANCH, OTHER_PR_BODY), DENY),
    (pr_mcp(SINGLE_PR_TITLE, SINGLE_BRANCH, MAIN_BRANCH, None), DENY),
    (pr_mcp(SINGLE_PR_TITLE, SINGLE_BRANCH, MAIN_BRANCH, {"text": OTHER_PR_BODY}), DENY),
)


def gh_pr(title: str, head: str, base: str, body: str | None) -> str:
    """gh pr create のコマンドを作る。body が None なら --body-file で渡す"""
    body_args = f"--body-file {BODY_FILE}" if body is None else f"--body {shlex.quote(body)}"
    return f"gh pr create --title {shlex.quote(title)} --head {head} --base {base} {body_args}"


# Bash の gh pr create (release_branch が既定の true のとき)
PR_GH_CASES: Final = (
    (gh_pr(RELEASE_TITLE, RELEASE_BRANCH, MAIN_BRANCH, RELEASE_PR_BODY), ALLOW),
    (gh_pr(SUB_PR_TITLE, SUB_BRANCH, RELEASE_BRANCH, OTHER_PR_BODY), ALLOW),
    (gh_pr(SINGLE_PR_TITLE, SINGLE_BRANCH, MAIN_BRANCH, OTHER_PR_BODY), ALLOW),
    # --body-file の本文は検査しない。タイトルとブランチは検査する
    (gh_pr(SINGLE_PR_TITLE, SINGLE_BRANCH, MAIN_BRANCH, None), ALLOW),
    (gh_pr(RELEASE_TITLE, RELEASE_BRANCH, MAIN_BRANCH, None), ALLOW),
    (gh_pr("検査を足す", SINGLE_BRANCH, MAIN_BRANCH, None), DENY),
    (gh_pr(SINGLE_PR_TITLE, "feature/foo", MAIN_BRANCH, None), DENY),
    (gh_pr(RELEASE_TITLE, RELEASE_BRANCH, "develop", RELEASE_PR_BODY), DENY),
    (gh_pr(SUB_PR_TITLE, SUB_BRANCH, MAIN_BRANCH, OTHER_PR_BODY), DENY),
    (gh_pr(SINGLE_PR_TITLE, SINGLE_BRANCH, MAIN_BRANCH, "本文"), DENY),
    (f"git push -u origin HEAD && {gh_pr('検査を足す', SINGLE_BRANCH, MAIN_BRANCH, OTHER_PR_BODY)}", DENY),
    ("gh pr list", ALLOW),
    ("gh pr view 3", ALLOW),
    ("echo 'gh pr create --title bad'", ALLOW),
    ("cat <<'EOF' > notes.md\ngh pr create --title bad --head x\nEOF", ALLOW),
)

# release_branch: false のプロジェクトでの PR。リリース PR とサブ PR の形式は止め、単体 PR の形式だけを通す
NO_RELEASE_CASES: Final = (
    (pr_mcp(RELEASE_TITLE, RELEASE_BRANCH, MAIN_BRANCH, RELEASE_PR_BODY), DENY),
    (pr_mcp(SUB_PR_TITLE, SUB_BRANCH, RELEASE_BRANCH, OTHER_PR_BODY), DENY),
    (pr_mcp(SINGLE_PR_TITLE, SINGLE_BRANCH, MAIN_BRANCH, OTHER_PR_BODY), ALLOW),
)

# git の実行と、テストのためのブランチの作成
GIT_COMMAND: Final = "git"
# commit の検査や署名など、利用者の git の設定で動きが変わらないようにする
GIT_ISOLATION: Final = ("-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null")
GIT_IDENTITY: Final = ("-c", "user.name=test", "-c", "user.email=test@example.com")


class IssueTest(ProjectTestCase):
    def setUp(self) -> None:
        self.project = self.make_project()

    def decision(self, payload: dict[str, object]) -> str:
        return gh_flow_decision(run_check(ISSUE_CHECK, payload, project=self.project))

    def test_mcp(self) -> None:
        for args, expected in ISSUE_MCP_CASES:
            with self.subTest(args=args):
                self.assertEqual(self.decision(tool_payload(ISSUE_WRITE_TOOL, {"method": "create", **args})), expected)

    def test_mcp_not_create(self) -> None:
        """作成でない issue_write (更新など) は検査しない"""
        for method in ("update", None):
            with self.subTest(method=method):
                payload = tool_payload(ISSUE_WRITE_TOOL, {"method": method, "title": "bad", "body": ""})
                self.assertEqual(self.decision(payload), ALLOW)

    def test_gh(self) -> None:
        for command, expected in ISSUE_GH_CASES:
            with self.subTest(command=command):
                self.assertEqual(self.decision(bash_payload(command)), expected)

    def test_other_tool(self) -> None:
        payload = tool_payload("mcp__github__create_pull_request", {"title": "bad"})
        self.assertEqual(self.decision(payload), ALLOW)


class PullRequestTest(ProjectTestCase):
    def decision(self, project: Path, payload: dict[str, object], cwd: Path | None = None) -> str:
        return gh_flow_decision(run_check(PR_CHECK, payload, project=project, cwd=cwd))

    def test_mcp(self) -> None:
        project = self.make_project()
        for args, expected in PR_MCP_CASES:
            with self.subTest(args=args):
                self.assertEqual(self.decision(project, tool_payload(CREATE_PR_TOOL, args)), expected)

    def test_gh(self) -> None:
        project = self.make_project()
        for command, expected in PR_GH_CASES:
            with self.subTest(command=command):
                self.assertEqual(self.decision(project, bash_payload(command)), expected)

    def test_release_branch_disabled(self) -> None:
        """release_branch: false なら、リリース PR とサブ PR の形式を止める"""
        project = self.make_project()
        self.write_file(project, GH_FLOW_CONFIG_PATH, '{"release_branch": false}')
        for args, expected in NO_RELEASE_CASES:
            with self.subTest(args=args):
                self.assertEqual(self.decision(project, tool_payload(CREATE_PR_TOOL, args)), expected)
        release = gh_pr(RELEASE_TITLE, RELEASE_BRANCH, MAIN_BRANCH, None)
        self.assertEqual(self.decision(project, bash_payload(release)), DENY)

    def test_release_branch_config(self) -> None:
        """release_branch が false でなければ (true、ほかのキーだけ、壊れた設定)、リリース PR を通す"""
        payload = tool_payload(CREATE_PR_TOOL, pr_mcp(RELEASE_TITLE, RELEASE_BRANCH, MAIN_BRANCH, RELEASE_PR_BODY))
        configs: tuple[str | bytes, ...] = (
            '{"release_branch": true}',
            "{}",
            '{"release_branch": null}',
            "[]",
            '"release_branch"',
            "{broken",
            b'{"release_branch": "\xff"}',
        )
        for config in configs:
            with self.subTest(config=config):
                project = self.make_project()
                self.write_file(project, GH_FLOW_CONFIG_PATH, config)
                self.assertEqual(self.decision(project, payload), ALLOW)

    def test_current_branch(self) -> None:
        """gh pr create に --head が無ければ、今のブランチ名を検査する"""
        git = shutil.which(GIT_COMMAND)
        if git is None:
            self.skipTest("git がありません")
        command = f"gh pr create --title {shlex.quote(SINGLE_PR_TITLE)} --body-file {BODY_FILE}"
        cases = ((SINGLE_BRANCH, ALLOW), ("topic", DENY))
        for branch, expected in cases:
            with self.subTest(branch=branch):
                project = self.make_project()
                env = child_env(project, None, ())
                for args in (
                    ("init", "--quiet", f"--initial-branch={branch}"),
                    (*GIT_IDENTITY, "commit", "--quiet", "--allow-empty", "--no-verify", "-m", "init"),
                ):
                    subprocess.run([git, *GIT_ISOLATION, *args], cwd=project, env=env, check=True)
                self.assertEqual(self.decision(project, bash_payload(command), cwd=project), expected)


if __name__ == "__main__":
    unittest.main()
