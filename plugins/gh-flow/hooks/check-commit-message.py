#!/usr/bin/env python3
"""git commit のメッセージが rules/ の規約に沿うかを検査する PreToolUse フック

stdin に Claude Code のフック入力 JSON を受け取り、stdout に判定結果の JSON を返す。
規約違反のときは permissionDecision: deny を返してコミットをやり直させる。

検査するのは subject (1 行目) の形式と、本文があることの 2 点。
スコープはプロジェクトの .claude/rules/github/labels.md の表と照合する。
本文の中身の良し悪しは検査しない。
"""

import json
import re
import shlex
import sys

from _github_rules import (
    HEREDOC,
    LABELS_PATH,
    RULES_DIR,
    TYPES,
    allow,
    deny,
    project_dir,
    read_labels,
)

# スコープの候補はプロジェクトごとに違うため、形だけ見て labels.md と照合する
SUBJECT_RE = re.compile(rf"^#(\d+) ({'|'.join(TYPES)}): (\S.*?) \(([^()\s]+)\)$")

# 本文とみなさない行 (トレーラ)
TRAILER_RE = re.compile(r"^[A-Za-z-]+: .+$")

# rules/commit-subject.md
MAX_SUBJECT_LEN = 50


def rules_text(scopes: list[str]) -> str:
    return (
        f"規約: {RULES_DIR / 'commit-subject.md'}, commit-types.md, labels.md\n"
        "  形式: #<Issue 番号> <type>: <subject> (<スコープ>)\n"
        f"  type: {', '.join(TYPES)}\n"
        f"  スコープ: {', '.join(scopes) or '(未定義)'} ({LABELS_PATH})\n"
        "  subject: 体言止めまたは「〜する」形、末尾に句点をつけない\n"
        "  本文: 必須。空行をあけて「何が問題だったか → どう変更したか」を書く"
    )


COMMIT_RE = re.compile(r"(?:^|[;&|(]|\n)\s*git\s+(?:-\S+\s+|--\S+\s+)*commit\b")


def strip_heredocs(command: str) -> str:
    """ヒアドキュメントの中身を除いたシェルの本体を返す

    本文に `git commit` を含む文書を書く場合など、データ部分を命令と誤認しないようにする。
    """
    return HEREDOC.sub("<<HEREDOC", command)


def commit_position(command: str) -> int | None:
    """コマンド中で最初に現れる `git commit` の開始位置を返す

    ヒアドキュメントの中身に現れるものは命令ではないため無視する。
    """
    bodies = [match.span(2) for match in HEREDOC.finditer(command)]
    for match in COMMIT_RE.finditer(command):
        # 一致は直前の区切り文字から始まるため、git 自体の位置で判定する
        pos = match.start() + match.group(0).index("git")
        if any(start <= pos < end for start, end in bodies):
            continue
        return pos
    return None


def extract_message(command: str, commit_pos: int) -> str | None:
    """git commit の -m / --message に渡された文字列を取り出す"""
    # heredoc 形式 (git commit -m "$(cat <<'EOF' ... EOF)")
    # 1 つのコマンドに複数のヒアドキュメントがある場合に備え、git commit より後のものを使う
    for heredoc in HEREDOC.finditer(command):
        if heredoc.start() > commit_pos:
            return heredoc.group(2)

    try:
        tokens = shlex.split(strip_heredocs(command))
    except ValueError:
        return None

    # git は -m を複数受け取ると段落として連結するため、同じ形に組み立てる
    messages = []
    for i, token in enumerate(tokens):
        if token in ("-m", "--message"):
            if i + 1 < len(tokens):
                messages.append(tokens[i + 1])
        elif token.startswith("--message="):
            messages.append(token[len("--message=") :])
        elif token.startswith("-m") and len(token) > 2:
            messages.append(token[2:])
    return "\n\n".join(messages) if messages else None


def main():
    try:
        payload = json.load(sys.stdin)
    except json.JSONDecodeError:
        allow()

    command = payload.get("tool_input", {}).get("command", "")
    # コマンドの先頭かシェルの区切りの直後にあるものだけを対象にする (文字列に含むだけの誤検知を避ける)
    commit_pos = commit_position(command)
    if commit_pos is None:
        allow()

    # メッセージを変更しない・エディタで書く場合は検査しない
    if re.search(r"--no-edit|--amend\s*$|-C\b|--reuse-message|--fixup|--squash", command):
        allow()

    message = extract_message(command, commit_pos)
    if message is None:
        allow()

    root = project_dir(payload)
    labels_path = root / LABELS_PATH
    if not labels_path.is_file():
        deny(
            f"ラベルの表 {LABELS_PATH} がありません。"
            "/gh-flow:setup を実行して作成してください。",
            rules_text([]),
        )
    scopes = [label["name"] for label in read_labels(labels_path)]
    if not scopes:
        deny(f"{LABELS_PATH} からラベルの表を読み取れませんでした。", rules_text([]))
    rules = rules_text(scopes)

    subject = message.strip().splitlines()[0].strip() if message.strip() else ""

    if not subject:
        deny("コミットメッセージが空です。", rules)

    matched = SUBJECT_RE.match(subject)
    if not matched:
        deny(f"コミットメッセージの subject が規約に合っていません: {subject!r}", rules)

    scope = matched.group(4)
    if scope not in scopes:
        reason = f"スコープ {scope!r} は {LABELS_PATH} にありません。"
        if (root / scope).is_dir():
            reason += f"\n  直下に {scope}/ があります。/gh-flow:setup でラベルを追加してください。"
        deny(reason, rules)

    if matched.group(3).endswith(("。", ".")):
        deny(f"subject の末尾に句点をつけないでください: {subject!r}", rules)

    lines = message.strip().splitlines()[1:]
    body = [line for line in lines if line.strip() and not TRAILER_RE.match(line.strip())]
    if not body:
        deny(
            "本文がありません。subject の後に空行をあけて、"
            "何が問題だったか・どう変更したかを書いてください。",
            rules,
        )

    if len(subject) > MAX_SUBJECT_LEN:
        print(
            json.dumps(
                {
                    "systemMessage": (
                        f"subject が {len(subject)} 文字です "
                        f"({MAX_SUBJECT_LEN} 文字以内が目安): {subject}"
                    )
                },
                ensure_ascii=False,
            )
        )
        sys.exit(0)

    allow()


if __name__ == "__main__":
    main()
