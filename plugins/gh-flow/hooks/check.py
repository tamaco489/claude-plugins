#!/usr/bin/env python3
"""gh-flow の PreToolUse フックの入口。ツールに関係する検査を、1 つのプロセスで順に流す

hooks.json から `python3 -E -s` で起動する。stdin に Claude Code のフック入力 JSON を受け取り、
stdout に判定結果の JSON を 1 つ返す (終了コードは常に 0)。

ツールと流す検査 (CHECKS_BY_TOOL。並びは、止める理由をつなぐ順でもある)
    - Bash: コミットメッセージ、Issue、PR、セッション URL
    - mcp__github__issue_write: Issue、セッション URL
    - mcp__github__create_pull_request: PR、セッション URL
    - そのほかの GitHub に書き込む MCP のツール (mcp__github__*、Mermaid Chart の create_pr / create_issue /
      push_file): セッション URL
    - それ以外のツール: 検査せずに通す

止めるもの (検査の中身は、それぞれのモジュールの docstring)
    - _commit_message.py: subject の形式・スコープ・句点、本文が無い git commit
    - _issue.py: タイトルの形式や本文の見出しが rules/issue.md に合わない Issue の作成
    - _pr.py: ブランチ名・タイトル・base・本文の見出しが rules/pr-description.md に合わない PR の作成
    - _session_url.py: Claude のセッション URL を含むコミット・Issue・PR・コメント

1 つでも止めれば止め、止める理由をすべてつないで返す。補足 (systemMessage) も同じくつなぐ。
検査が想定外の例外で落ちたら、その検査は通すものとして扱い、残りの検査を続ける。落ちたことは stderr に書く。
別々のプロセスで検査していたときと同じく、1 つの検査の不具合で、ほかの検査を止めないため。
入力が JSON として読めない、または想定外の形なら、検査せずに通す。
"""

import sys
from collections.abc import Callable
from typing import Final

from _commit_message import check as check_commit_message
from _github_rules import (
    ALLOW,
    BASH_TOOL,
    HookInput,
    Verdict,
    emit,
    merge_verdicts,
    quote_value,
    read_payload,
    text_value,
)
from _issue import ISSUE_WRITE_TOOL
from _issue import check as check_issue
from _pr import CREATE_PR_TOOL
from _pr import check as check_pr
from _session_url import check as check_session_url
from _session_url import is_github_write_tool

# 入力を受け取り、判定を返す検査
type Check = Callable[[HookInput], Verdict]

# ツールの名前ごとに流す検査。並びは、止める理由をつなぐ順でもある
CHECKS_BY_TOOL: Final[dict[str, tuple[Check, ...]]] = {
    BASH_TOOL: (check_commit_message, check_issue, check_pr, check_session_url),
    ISSUE_WRITE_TOOL: (check_issue, check_session_url),
    CREATE_PR_TOOL: (check_pr, check_session_url),
}
# 上の表に無いツールのうち、GitHub に書き込むもの (is_github_write_tool) に流す検査
GITHUB_WRITE_CHECKS: Final[tuple[Check, ...]] = (check_session_url,)
# どの検査にも関係しないツール
NO_CHECKS: Final[tuple[Check, ...]] = ()


def checks_for(tool: str) -> tuple[Check, ...]:
    """ツールに関係する検査を、流す順に返す"""
    checks = CHECKS_BY_TOOL.get(tool)
    if checks is not None:
        return checks
    if is_github_write_tool(tool):
        return GITHUB_WRITE_CHECKS
    return NO_CHECKS


def run_isolated(run: Check, payload: HookInput) -> Verdict:
    """検査を 1 つ流す。想定外の例外で落ちたら、stderr に書いて、通す判定を返す"""
    try:
        return run(payload)
    except Exception as error:  # noqa: BLE001 -- 検査どうしを隔離し、1 つの検査の不具合でほかの検査を止めないため
        print(
            f"gh-flow: 検査 {run.__module__}.{run.__qualname__} が例外で落ちたため、通すものとして扱います: "
            f"{type(error).__name__}: {quote_value(str(error))}",
            file=sys.stderr,
        )
        return ALLOW


def check(payload: HookInput) -> Verdict:
    """ツールに関係する検査を順に流し、判定を 1 つにまとめる"""
    checks = checks_for(text_value(payload, "tool_name"))
    return merge_verdicts(run_isolated(run, payload) for run in checks)


def main() -> int:
    payload = read_payload()
    if payload is None:
        return emit(ALLOW)
    return emit(check(payload))


if __name__ == "__main__":
    sys.exit(main())
