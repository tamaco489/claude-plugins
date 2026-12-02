"""git commit のメッセージが rules/ の規約に沿うかの検査

hook の入口 (check.py) が、Bash のときに呼ぶ。判定 (Verdict) を返すだけで、出力はしない。
規約違反のときは止める判定を返し、コミットをやり直させる。

検査するのは subject (1 行目) の形式と、本文があることの 2 点。
スコープはプロジェクトの .claude/rules/github/labels.md の表と照合する。
本文の中身の良し悪しは検査しない。
"""

import re
from collections.abc import Iterator
from pathlib import Path
from typing import Final

from _github_rules import (
    ALLOW,
    COMMAND_START,
    GIT_OPTIONS,
    GIT_VALUE_OPTIONS,
    LABELS_PATH,
    NEWLINE,
    RULES_DIR,
    TYPES,
    HookInput,
    Verdict,
    deny,
    find_heredocs,
    in_heredoc_body,
    project_dir,
    read_labels,
    split_shell_words,
    text_value,
)

# スコープの候補はプロジェクトごとに違うため、形だけ見て labels.md と照合する
# #12 feat: 機能を足す (claude)。グループは順に Issue 番号、type、subject の本体、スコープ
SUBJECT_RE: Final = re.compile(rf"^#(\d+) ({'|'.join(TYPES)}): (\S.*?) \(([^()\s]+)\)$")
SUBJECT_TEXT_GROUP: Final = 3
SUBJECT_SCOPE_GROUP: Final = 4

# 本文とみなさない行 (トレーラ): Co-Authored-By: Claude <noreply@anthropic.com>
TRAILER_RE: Final = re.compile(r"^[A-Za-z-]+: .+$")

# rules/commit-subject.md
MAX_SUBJECT_LEN: Final = 50
# subject の末尾に付けてはいけない句点
SUBJECT_PERIODS: Final = ("。", ".")


def rules_text(scopes: list[str]) -> str:
    return (
        f"規約: {RULES_DIR / 'commit-subject.md'}, commit-types.md, labels.md\n"
        "  形式: #<Issue 番号> <type>: <subject> (<スコープ>)\n"
        f"  type: {', '.join(TYPES)}\n"
        f"  スコープ: {', '.join(scopes) or '(未定義)'} ({LABELS_PATH})\n"
        "  subject: 体言止めまたは「〜する」形、末尾に句点をつけない\n"
        "  本文: 必須。空行をあけて「何が問題だったか → どう変更したか」を書く"
    )


# git commit / git -C dir commit / git -C "my dir" commit / git --git-dir=.git commit
# 値を取る前置オプションは値と合わせて 2 語で、そのほかの前置オプションは 1 語で読み飛ばす
GIT_GROUP: Final = "git"
COMMIT_RE: Final = re.compile(rf"{COMMAND_START}(?P<{GIT_GROUP}>git\s+{GIT_OPTIONS}commit\b)")

# commit の引数を探すときの、git の後ろの最初の語の位置 (tokens[0] は git)
GIT_ARGS_START: Final = 1
# 値を取る前置オプションの語の数 (`-C <dir>`)
GIT_VALUE_OPTION_WORDS: Final = 2
COMMIT_SUBCOMMAND: Final = "commit"

# ヒアドキュメントを除いた跡に置く語。本文を -m の値などと取り違えないよう、中身の代わりに置く
HEREDOC_PLACEHOLDER: Final = "<<HEREDOC"

# git は -m を複数受け取ると、空行をはさんだ段落として連結する
MESSAGE_PARAGRAPH_SEPARATOR: Final = "\n\n"

# 行の継続 (\ と改行)。改行の区切りではないため、空白にしてから分ける
LINE_CONTINUATION: Final = "\\\n"
# commit の引数を語に分けるときの、区切りの記号と空白。改行は区切りの記号として残し、空白に含めない
COMMIT_PUNCTUATION: Final = ";&|\n"
COMMIT_WHITESPACE: Final = " \t\r"
# 区切りの記号のうち、commit の引数の語を、ほかのコマンドから切り離すもの
COMMAND_SEPARATORS: Final = frozenset({";", "&&", "||", "|", NEWLINE})
# 語に分けるとき、コメントの始まりとして扱う文字。メッセージの先頭の `#1` を読み捨てないよう、無しにする
NO_COMMENTERS: Final = ""

# オプションの始まりと、オプションの終わり (`git commit -- path`)
SHORT_OPTION_PREFIX: Final = "-"
LONG_OPTION_PREFIX: Final = "--"
END_OF_OPTIONS: Final = "--"
# 長いオプションと値をつなぐ記号 (`--message=msg`)
OPTION_VALUE_SEPARATOR: Final = "="

# メッセージを変更しない・エディタで書くため検査しない、commit の後のオプション
# (commit の前の `git -C <dir>` はディレクトリの指定なので含めない)
SKIP_OPTIONS: Final = frozenset({"--no-edit", "-C", "--reuse-message", "-c", "--reedit-message", "--fixup", "--squash"})
# 前のコミットを直すオプション。これだけならメッセージを変えない
AMEND_OPTION: Final = "--amend"

# メッセージを指定するオプション
MESSAGE_OPTIONS: Final = frozenset({"-m", "--message"})
MESSAGE_SOURCE_OPTIONS: Final = frozenset({"-m", "--message", "-F", "--file"})

# 値を取る git commit の短いオプション。`-am msg` `-amfoo` のようにまとめて書ける
SHORT_VALUE_OPTIONS: Final = frozenset("mFCct")
# 値を省略できる短いオプション (-S<keyid>、-u<mode>)。値はつなげて書いたときだけ取る
SHORT_OPTIONAL_VALUE_OPTIONS: Final = frozenset("Su")
# 値を取る git commit の長いオプション。`--message msg` と `--message=msg` の両方を受ける
LONG_VALUE_OPTIONS: Final = frozenset(
    {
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
    }
)

# commit のオプションと、その値。値が無いときは None
type CommitOption = tuple[str, str | None]


def strip_heredocs(command: str) -> str:
    """ヒアドキュメントの中身を除いたシェルの本体を返す

    本文に `git commit` を含む文書を書く場合など、データ部分を命令と誤認しないようにする。
    <<'EOF' は HEREDOC_PLACEHOLDER に置き換え、本文と終わりの行を除く。開始の行の残り (`> f` など) は残す。
    """
    edits: list[tuple[int, int, str]] = []
    for heredoc in find_heredocs(command):
        edits.append((*heredoc.operator, HEREDOC_PLACEHOLDER))
        # 終わりの行は、その後ろの改行まで除く
        edits.append((heredoc.body[0], heredoc.end + len(NEWLINE), ""))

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
    # 一致は直前の区切り文字から始まるため、git 自体の位置で判定する
    positions = (match.start(GIT_GROUP) for match in COMMIT_RE.finditer(command))
    return next((pos for pos in positions if not in_heredoc_body(pos, heredocs)), None)


def commit_args(command: str, commit_pos: int) -> list[str] | None:
    """git commit の後ろの語を、そのコマンドの区切り (`;` `&&` `||` `|` 改行) の手前まで返す

    クォートを閉じていないなど、語に分けられない場合は None を返す。
    """
    text = strip_heredocs(command[commit_pos:]).replace(LINE_CONTINUATION, " ")
    try:
        tokens = split_shell_words(
            text, punctuation_chars=COMMIT_PUNCTUATION, whitespace=COMMIT_WHITESPACE, commenters=NO_COMMENTERS
        )
    except ValueError:
        return None

    # 値を取る前置オプションを読み飛ばして commit を探す
    i = GIT_ARGS_START
    while i < len(tokens) and tokens[i] != COMMIT_SUBCOMMAND:
        i += GIT_VALUE_OPTION_WORDS if tokens[i] in GIT_VALUE_OPTIONS else 1
    args: list[str] = []
    for token in tokens[i + 1 :]:
        if token in COMMAND_SEPARATORS:
            break
        args.append(token)
    return args


def commit_options(args: list[str]) -> list[CommitOption]:
    """git commit の引数を (オプション, 値) の並びに分ける

    `-am msg` は ("-a", None), ("-m", "msg")、`-amfoo` は ("-a", None), ("-m", "foo") になる。
    値の中身 (-m のメッセージなど) をオプションと読み違えないよう、値は語ごと読み飛ばす。
    オプションでない語 (パス) と `--` より後は含めない。値が無いときは None にする。
    """
    options: list[CommitOption] = []
    words = iter(args)
    for token in words:
        if token == END_OF_OPTIONS:
            break
        if token.startswith(LONG_OPTION_PREFIX):
            options.append(long_option(token, words))
            continue
        # オプションでない語 (パス) と、`-` だけの語 (標準入力を表す) は読み飛ばす
        if not token.startswith(SHORT_OPTION_PREFIX) or token == SHORT_OPTION_PREFIX:
            continue
        options.extend(short_options(token.removeprefix(SHORT_OPTION_PREFIX), words))
    return options


def long_option(token: str, words: Iterator[str]) -> CommitOption:
    """長いオプション (`--message=msg`、`--message msg`、`--amend`) を (オプション, 値) にする

    値を `=` でつながず、値を取るオプションなら、次の語 (words から取る) が値になる。
    """
    name, eq, value = token.partition(OPTION_VALUE_SEPARATOR)
    if eq:
        return (name, value)
    if name in LONG_VALUE_OPTIONS:
        return (name, next(words, None))
    return (name, None)


def short_options(cluster: str, words: Iterator[str]) -> list[CommitOption]:
    """まとめた短いオプション (`-am` の am) を 1 文字ずつ分ける

    値を取るものの後ろは、すべてその値。後ろに文字が無ければ、次の語 (words から取る) が値になる。
    """
    options: list[CommitOption] = []
    for index, char in enumerate(cluster):
        name = f"{SHORT_OPTION_PREFIX}{char}"
        if char in SHORT_VALUE_OPTIONS:
            # 値はこの文字の後ろすべて
            options.append((name, cluster[index + 1 :] or next(words, None)))
            break
        if char in SHORT_OPTIONAL_VALUE_OPTIONS:
            options.append((name, cluster[index + 1 :] or None))
            break
        options.append((name, None))
    return options


def skips_check(args: list[str]) -> bool:
    """メッセージを変更しない・エディタで書く commit かを返す"""
    names = {name for name, _ in commit_options(args)}
    if not SKIP_OPTIONS.isdisjoint(names):
        return True
    # --amend だけならメッセージを変えない (-m などがあれば、そのメッセージを検査する)
    return AMEND_OPTION in names and MESSAGE_SOURCE_OPTIONS.isdisjoint(names)


def heredoc_in_args(args: list[str]) -> bool:
    """commit の引数 (区切りより手前) に、ヒアドキュメントの開始があるかを返す"""
    return any(HEREDOC_PLACEHOLDER in arg for arg in args)


def extract_message(command: str, commit_pos: int, args: list[str]) -> str | None:
    """git commit の -m / --message に渡された文字列を取り出す"""
    # heredoc 形式 (git commit -m "$(cat <<'EOF' ... EOF)"、git commit -F - <<'EOF')
    # ヒアドキュメントは、開始が commit の引数の中にあるときだけ使う。`git commit -m x && cat <<EOF > f` の
    # 後ろのコマンドの本文を、メッセージと取り違えないため。
    # 引数の中の開始は、git commit より後で最初のヒアドキュメント (strip_heredocs が開始を印に置き換える順)
    if heredoc_in_args(args):
        heredoc = next((heredoc for heredoc in find_heredocs(command) if heredoc.operator[0] > commit_pos), None)
        if heredoc is not None:
            body_start, body_end = heredoc.body
            return command[body_start:body_end]

    # git は -m を複数受け取ると段落として連結するため、同じ形に組み立てる
    # ほかのコマンド (git tag -m など) の -m を拾わないよう、commit の引数だけを見る
    messages = [value for name, value in commit_options(args) if name in MESSAGE_OPTIONS and value is not None]
    return MESSAGE_PARAGRAPH_SEPARATOR.join(messages) if messages else None


def has_body(lines: list[str]) -> bool:
    """subject の後ろの行に、空行とトレーラ以外の行があるかを返す"""
    return any(line and not TRAILER_RE.match(line) for line in map(str.strip, lines))


def check_message(message: str, root: Path) -> Verdict:
    """コミットメッセージが規約に沿うかを見る"""
    labels_path = root / LABELS_PATH
    if not labels_path.is_file():
        return deny(
            f"ラベルの表 {LABELS_PATH} がありません。/gh-flow:setup を実行して作成してください。",
            rules_text([]),
        )
    scopes = [label.name for label in read_labels(labels_path)]
    if not scopes:
        return deny(f"{LABELS_PATH} からラベルの表を読み取れませんでした。", rules_text([]))
    rules = rules_text(scopes)

    lines = message.strip().splitlines()
    subject = lines[0].strip() if lines else ""

    if not subject:
        return deny("コミットメッセージが空です。", rules)

    matched = SUBJECT_RE.match(subject)
    if not matched:
        return deny(f"コミットメッセージの subject が規約に合っていません: {subject!r}", rules)

    scope = matched.group(SUBJECT_SCOPE_GROUP)
    if scope not in scopes:
        reason = f"スコープ {scope!r} は {LABELS_PATH} にありません。"
        if (root / scope).is_dir():
            reason += f"\n  直下に {scope}/ があります。/gh-flow:setup でラベルを追加してください。"
        return deny(reason, rules)

    if matched.group(SUBJECT_TEXT_GROUP).endswith(SUBJECT_PERIODS):
        return deny(f"subject の末尾に句点をつけないでください: {subject!r}", rules)

    if not has_body(lines[1:]):
        return deny(
            "本文がありません。subject の後に空行をあけて、何が問題だったか・どう変更したかを書いてください。",
            rules,
        )

    if len(subject) > MAX_SUBJECT_LEN:
        return Verdict(
            system_message=f"subject が {len(subject)} 文字です ({MAX_SUBJECT_LEN} 文字以内が目安): {subject!r}"
        )
    return ALLOW


def check(payload: HookInput) -> Verdict:
    """Bash のコマンドの git commit のメッセージを検査する"""
    command = text_value(payload.get("tool_input", {}), "command")
    # コマンドの先頭かシェルの区切りの直後にあるものだけを対象にする (文字列に含むだけの誤検知を避ける)
    commit_pos = commit_position(command)
    if commit_pos is None:
        return ALLOW

    args = commit_args(command, commit_pos)
    # メッセージを変更しない・エディタで書く場合は検査しない
    if args is None or skips_check(args):
        return ALLOW

    message = extract_message(command, commit_pos, args)
    if message is None:
        return ALLOW
    return check_message(message, project_dir(payload))
