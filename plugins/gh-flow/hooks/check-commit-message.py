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
    COMMAND_START,
    LABELS_PATH,
    RULES_DIR,
    TYPES,
    allow,
    deny,
    find_heredocs,
    in_heredoc_body,
    project_dir,
    read_labels,
    read_payload,
    text_value,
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


# 値を取る git の前置オプション (`git -C <dir> commit`) は、値と合わせて 2 語で読み飛ばす
GIT_VALUE_OPTIONS = ("-C", "-c", "--git-dir", "--work-tree", "--namespace")

# そのほかの前置オプション (1 語): -p / --no-pager / --git-dir=.git
# クォートの外の区切り (; & | ( )) を含めない。シェルでも語の区切りになる。含めると `(git -a(git -a...` のような
# 入力で、( ごとに後ろを読み直して、時間が入力の長さの 2 乗に増えるため
GIT_FLAG_OPTION = r"-[^\s;&|()]+"

# 前置オプションの値: "my dir" / 'my dir' / dir
# 選択肢の先頭の文字が重ならないようにし、- で始まる語は値にしない (バックトラックが膨らまないように)
# クォートの外の区切りを含めない理由は、GIT_FLAG_OPTION と同じ
GIT_OPTION_VALUE = r"""(?:"[^"]*"|'[^']*'|[^\s"'();&|-][^\s;&|()]*)"""

# git commit / git -C dir commit / git -C "my dir" commit / git --git-dir=.git commit
COMMIT_RE = re.compile(
    rf"{COMMAND_START}(?P<git>git\s+"
    rf"(?:(?:{'|'.join(GIT_VALUE_OPTIONS)})\s+{GIT_OPTION_VALUE}\s+|{GIT_FLAG_OPTION}\s+)*commit\b)"
)

# ヒアドキュメントを除いた跡に置く語。本文を -m の値などと取り違えないよう、中身の代わりに置く
HEREDOC_PLACEHOLDER = "<<HEREDOC"

# git は -m を複数受け取ると、空行をはさんだ段落として連結する
MESSAGE_PARAGRAPH_SEPARATOR = "\n\n"

# commit の引数の語を、ほかのコマンドから切り離す区切り
COMMAND_SEPARATORS = {";", "&&", "||", "|", "\n"}

# メッセージを変更しない・エディタで書くため検査しない、commit の後のオプション
# (commit の前の `git -C <dir>` はディレクトリの指定なので含めない)
SKIP_OPTIONS = ("--no-edit", "-C", "--reuse-message", "-c", "--reedit-message", "--fixup", "--squash")

# メッセージを指定するオプション
MESSAGE_OPTIONS = ("-m", "--message")
MESSAGE_SOURCE_OPTIONS = ("-m", "--message", "-F", "--file")

# 値を取る git commit の短いオプション。`-am msg` `-amfoo` のようにまとめて書ける
SHORT_VALUE_OPTIONS = "mFCct"
# 値を省略できる短いオプション (-S<keyid>、-u<mode>)。値はつなげて書いたときだけ取る
SHORT_OPTIONAL_VALUE_OPTIONS = "Su"
# 値を取る git commit の長いオプション。`--message msg` と `--message=msg` の両方を受ける
LONG_VALUE_OPTIONS = (
    "--message",
    "--file",
    "--reuse-message",
    "--reedit-message",
    "--fixup",
    "--squash",
    "--author",
    "--date",
    "--template",
    "--cleanup",
    "--trailer",
    "--pathspec-from-file",
)


def strip_heredocs(command: str) -> str:
    """ヒアドキュメントの中身を除いたシェルの本体を返す

    本文に `git commit` を含む文書を書く場合など、データ部分を命令と誤認しないようにする。
    <<'EOF' は HEREDOC_PLACEHOLDER に置き換え、本文と終わりの行を除く。開始の行の残り (`> f` など) は残す。
    """
    edits: list[tuple[int, int, str]] = []
    for heredoc in find_heredocs(command):
        edits.append((*heredoc.operator, HEREDOC_PLACEHOLDER))
        # 終わりの行は、その後ろの改行まで除く
        edits.append((heredoc.body[0], heredoc.end + 1, ""))

    pieces: list[str] = []
    pos = 0
    # 同じ行に開始が 2 つあると、2 つ目の開始は 1 つ目の本文より前にあるため、位置の順に並べ直す
    for start, end, text in sorted(edits):
        pieces.append(command[pos:start])
        pieces.append(text)
        pos = end
    pieces.append(command[pos:])
    return "".join(pieces)


def commit_position(command: str) -> int | None:
    """コマンド中で最初に現れる `git commit` の開始位置を返す

    ヒアドキュメントの中身に現れるものは命令ではないため無視する。
    """
    heredocs = find_heredocs(command)
    for match in COMMIT_RE.finditer(command):
        # 一致は直前の区切り文字から始まるため、git 自体の位置で判定する
        pos = match.start("git")
        if in_heredoc_body(pos, heredocs):
            continue
        return pos
    return None


def commit_args(command: str, commit_pos: int) -> list[str] | None:
    """git commit の後ろの語を、そのコマンドの区切り (`;` `&&` `||` `|` 改行) の手前まで返す

    クォートを閉じていないなど、語に分けられない場合は None を返す。
    """
    # 行の継続 (\ と改行) は改行の区切りではないため、空白にしてから分ける
    text = strip_heredocs(command[commit_pos:]).replace("\\\n", " ")
    lexer = shlex.shlex(text, posix=True, punctuation_chars=";&|\n")
    lexer.whitespace_split = True
    lexer.whitespace = " \t\r"
    # メッセージの先頭の `#1` をコメントとして読み捨てないようにする
    lexer.commenters = ""
    try:
        tokens = list(lexer)
    except ValueError:
        return None

    # tokens[0] は git。値を取る前置オプションを読み飛ばして commit を探す
    i = 1
    while i < len(tokens) and tokens[i] != "commit":
        i += 2 if tokens[i] in GIT_VALUE_OPTIONS else 1
    args = []
    for token in tokens[i + 1 :]:
        if token in COMMAND_SEPARATORS:
            break
        args.append(token)
    return args


def commit_options(args: list[str]) -> list[tuple[str, str | None]]:
    """git commit の引数を (オプション, 値) の並びに分ける

    `-am msg` は ("-a", None), ("-m", "msg")、`-amfoo` は ("-a", None), ("-m", "foo") になる。
    値の中身 (-m のメッセージなど) をオプションと読み違えないよう、値は語ごと読み飛ばす。
    オプションでない語 (パス) と `--` より後は含めない。値が無いときは None にする。
    """
    options: list[tuple[str, str | None]] = []
    i = 0
    while i < len(args):
        token = args[i]
        i += 1
        if token == "--":
            break
        if token.startswith("--"):
            name, eq, value = token.partition("=")
            if eq:
                options.append((name, value))
            elif name in LONG_VALUE_OPTIONS:
                options.append((name, args[i] if i < len(args) else None))
                i += 1
            else:
                options.append((name, None))
        elif token.startswith("-") and len(token) > 1:
            # まとめた短いオプションは 1 文字ずつ見る。値を取るものの後ろは、すべてその値
            for j, char in enumerate(token[1:], start=2):
                rest = token[j:]
                if char in SHORT_VALUE_OPTIONS:
                    if rest:
                        options.append((f"-{char}", rest))
                    else:
                        options.append((f"-{char}", args[i] if i < len(args) else None))
                        i += 1
                    break
                if char in SHORT_OPTIONAL_VALUE_OPTIONS:
                    options.append((f"-{char}", rest or None))
                    break
                options.append((f"-{char}", None))
    return options


def skips_check(args: list[str]) -> bool:
    """メッセージを変更しない・エディタで書く commit かを返す"""
    names = [name for name, _ in commit_options(args)]
    if any(name in SKIP_OPTIONS for name in names):
        return True
    # --amend だけならメッセージを変えない (-m などがあれば、そのメッセージを検査する)
    has_message = any(name in MESSAGE_SOURCE_OPTIONS for name in names)
    return "--amend" in names and not has_message


def extract_message(command: str, commit_pos: int, args: list[str]) -> str | None:
    """git commit の -m / --message に渡された文字列を取り出す"""
    # heredoc 形式 (git commit -m "$(cat <<'EOF' ... EOF)")
    # 1 つのコマンドに複数のヒアドキュメントがある場合に備え、git commit より後のものを使う
    for heredoc in find_heredocs(command):
        if heredoc.operator[0] > commit_pos:
            body_start, body_end = heredoc.body
            return command[body_start:body_end]

    # git は -m を複数受け取ると段落として連結するため、同じ形に組み立てる
    # ほかのコマンド (git tag -m など) の -m を拾わないよう、commit の引数だけを見る
    messages = [value for name, value in commit_options(args) if name in MESSAGE_OPTIONS and value is not None]
    return MESSAGE_PARAGRAPH_SEPARATOR.join(messages) if messages else None


def main():
    payload = read_payload()
    # 想定外の形の入力は検査できないので通す
    if not isinstance(payload, dict) or not isinstance(payload.get("tool_input", {}), dict):
        allow()

    command = text_value(payload.get("tool_input", {}), "command")
    # コマンドの先頭かシェルの区切りの直後にあるものだけを対象にする (文字列に含むだけの誤検知を避ける)
    commit_pos = commit_position(command)
    if commit_pos is None:
        allow()

    args = commit_args(command, commit_pos)
    if args is None:
        allow()

    # メッセージを変更しない・エディタで書く場合は検査しない
    if skips_check(args):
        allow()

    message = extract_message(command, commit_pos, args)
    if message is None:
        allow()

    root = project_dir(payload)
    labels_path = root / LABELS_PATH
    if not labels_path.is_file():
        deny(
            f"ラベルの表 {LABELS_PATH} がありません。/gh-flow:setup を実行して作成してください。",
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
            "本文がありません。subject の後に空行をあけて、何が問題だったか・どう変更したかを書いてください。",
            rules,
        )

    if len(subject) > MAX_SUBJECT_LEN:
        print(
            json.dumps(
                {
                    "systemMessage": (
                        f"subject が {len(subject)} 文字です ({MAX_SUBJECT_LEN} 文字以内が目安): {subject}"
                    )
                },
                ensure_ascii=False,
            )
        )
        sys.exit(0)

    allow()


if __name__ == "__main__":
    main()
