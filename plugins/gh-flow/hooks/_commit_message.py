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
    NUL,
    RULES_DIR,
    TYPES,
    Heredoc,
    HookInput,
    Verdict,
    deny,
    find_heredocs,
    in_heredoc_body,
    project_dir,
    quote_value,
    read_labels,
    shell_command,
    split_shell_words,
)

# スコープの候補はプロジェクトごとに違うため、形だけ見て labels.md と照合する
# #12 feat: 機能を足す (claude)。グループは順に Issue 番号、type、subject の本体、スコープ
SUBJECT_RE: Final = re.compile(rf"^#(\d+) ({'|'.join(TYPES)}): (\S.*?) \(([^()\s]+)\)$")
SUBJECT_TEXT_GROUP: Final = 3
SUBJECT_SCOPE_GROUP: Final = 4

# スコープと同じ名前のディレクトリを探すときに、調べない名前 (パスの区切りと、今と親のディレクトリ)
PATH_SEPARATOR: Final = "/"
SPECIAL_DIRECTORIES: Final = frozenset({".", ".."})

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

# ヒアドキュメントを除いた跡に置く語。本文を -m の値などと取り違えないよう、中身の代わりに置く。
# index は、git commit 以降に開始があるヒアドキュメントの順番 (0 から。commit_heredocs が返す一覧の添字)。
# 印を付ける strip_heredocs と、本文を引く extract_message は、同じ一覧を使う
# - 利用者が -m などに同じ文字列を書いても印と取り違えないよう、NUL で囲む。利用者が書いた NUL は、
#   入口 (check の shell_command) と strip_heredocs が先に除く (シェルは NUL を含む文字列を受け取れない)
# - `-a<<EOF` のように語につながっていても、前の語の一部 (-a の後ろのオプションの文字) と読まないよう、
#   前後に空白を置いて独立した語にし、git commit のオプションの文字 (英字) を含めない。
#   シェルもリダイレクトの手前で語を切るので、語の切れ目は変わらない
HEREDOC_MARK: Final = NUL
HEREDOC_PLACEHOLDER: Final = f" {HEREDOC_MARK}{{index}}{HEREDOC_MARK} "
# \0 0 \0 。印の中の順番を取り出す
HEREDOC_PLACEHOLDER_RE: Final = re.compile(rf"{HEREDOC_MARK}(\d+){HEREDOC_MARK}")
# 1 つの -m の値に、ヒアドキュメントが複数あるときに本文をつなぐ文字 (`-m "$(cat <<A ...)$(cat <<B ...)"`)
HEREDOC_BODY_SEPARATOR: Final = NEWLINE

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
# メッセージをファイルから読むオプションと、標準入力を表す値 (`git commit -F - <<'EOF'`)
FILE_OPTIONS: Final = frozenset({"-F", "--file"})
STDIN_FILES: Final = frozenset({"-", "/dev/stdin"})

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


def commit_heredocs(heredocs: list[Heredoc], commit_pos: int) -> list[Heredoc]:
    """コマンド全体のヒアドキュメント (find_heredocs の結果) のうち、git commit 以降に開始があるものを返す

    印の番号は、この一覧の添字にする。コマンドの一部を切り出して find_heredocs に渡すと、
    同じ行の git commit より前の開始 (`cat <<A > n; git commit -F - <<B`) が見えず、本文の対応がずれるため、
    全体から探して位置で絞る。
    """
    return [heredoc for heredoc in heredocs if heredoc.operator[0] >= commit_pos]


def strip_heredocs(command: str, heredocs: list[Heredoc], start: int) -> str:
    """command の start から後ろを、ヒアドキュメントの中身を除いて返す

    heredocs は command 全体の find_heredocs の結果。本文に `git commit` を含む文書を書く場合など、
    データ部分を命令と誤認しないようにする。
    start 以降の <<'EOF' は、commit_heredocs の一覧での番号を入れた HEREDOC_PLACEHOLDER に置き換える。
    本文と終わりの行は、start より前に開始があるものも含めて除く。開始の行の残り (`> f` など) は残す。
    残す部分からは HEREDOC_MARK を除き、返す文字列の中の印が、置き換えたものだけになるようにする。
    入口 (shell_command) も NUL を除くが、この関数だけを呼んだときにも印を取り違えないよう、ここでも除く。
    """
    edits: list[tuple[int, int, str]] = []
    for index, heredoc in enumerate(commit_heredocs(heredocs, start)):
        edits.append((*heredoc.operator, HEREDOC_PLACEHOLDER.format(index=index)))
    for heredoc in heredocs:
        # 終わりの行は、その後ろの改行まで除く。start より前で終わる本文は、返す範囲の外
        body_end = heredoc.end + len(NEWLINE)
        if body_end > start:
            edits.append((max(heredoc.body[0], start), body_end, ""))

    pieces: list[str] = []
    pos = start
    # 同じ行に開始が 2 つあると、2 つ目の開始は 1 つ目の本文より前にあるため、位置の順に並べ直す
    for edit_start, edit_end, text in sorted(edits):
        pieces.append(command[pos:edit_start].replace(HEREDOC_MARK, ""))
        pieces.append(text)
        pos = edit_end
    pieces.append(command[pos:].replace(HEREDOC_MARK, ""))
    return "".join(pieces)


def commit_position(command: str, heredocs: list[Heredoc]) -> int | None:
    """コマンド中で最初に現れる `git commit` の開始位置を返す

    heredocs は command 全体の find_heredocs の結果。ヒアドキュメントの中身に現れるものは命令ではないため無視する。
    """
    # 一致は直前の区切り文字から始まるため、git 自体の位置で判定する
    positions = (match.start(GIT_GROUP) for match in COMMIT_RE.finditer(command))
    return next((pos for pos in positions if not in_heredoc_body(pos, heredocs)), None)


def commit_args(command: str, heredocs: list[Heredoc], commit_pos: int) -> list[str] | None:
    """git commit の後ろの語を、そのコマンドの区切り (`;` `&&` `||` `|` 改行) の手前まで返す

    heredocs は command 全体の find_heredocs の結果。クォートを閉じていないなど、語に分けられない場合は None を返す。
    """
    text = strip_heredocs(command, heredocs, commit_pos).replace(LINE_CONTINUATION, " ")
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


def heredoc_body(found: re.Match[str], bodies: list[str]) -> str | None:
    """印に入れた番号のヒアドキュメントの本文を返す。番号が一覧に無ければ None"""
    index = int(found.group(1))
    if index >= len(bodies):
        return None
    return bodies[index]


def message_value(value: str, bodies: list[str]) -> str | None:
    """-m の値を返す。値の中にヒアドキュメントの印があれば、その本文にする

    `-m "$(cat <<'EOF' ... EOF\n)"` の値は、コマンド置換の結果、つまりヒアドキュメントの本文になる。
    印の番号が一覧に無い (付ける側と引く側がずれた) ときは、本文が分からないので None を返す。
    """
    found = [heredoc_body(match, bodies) for match in HEREDOC_PLACEHOLDER_RE.finditer(value)]
    if not found:
        return value
    texts = [text for text in found if text is not None]
    if len(texts) < len(found):
        return None
    return HEREDOC_BODY_SEPARATOR.join(texts)


def stdin_heredoc(args: list[str], bodies: list[str]) -> str | None:
    """-F - (標準入力から読む) で、commit の引数の中のヒアドキュメントを渡しているとき、その本文を返す

    `-m bad -- f <<EOF` のように -F - が無いときと、`-F - < m.txt` のように中身が見えないときは None。
    """
    if not any(name in FILE_OPTIONS and value in STDIN_FILES for name, value in commit_options(args)):
        return None
    # 印は前後に空白を置いた独立した語なので、語全体が印のものだけを見る (--author "$(cat <<A ...)" の中は見ない)
    found = next((match for match in map(HEREDOC_PLACEHOLDER_RE.fullmatch, args) if match is not None), None)
    if found is None:
        return None
    return heredoc_body(found, bodies)


def extract_message(command: str, heredocs: list[Heredoc], args: list[str]) -> str | None:
    """git commit のメッセージ (-m / --message の値、または -F - に渡したヒアドキュメント) を取り出す

    heredocs は commit_heredocs の一覧 (印の番号と同じ並び)。本文が分からないときは None (検査しない)。
    ヒアドキュメントの本文を使うのは、-m の値の中 (`-m "$(cat <<'EOF' ... EOF)"`) か、-F - と一緒に渡したとき
    (`-F - <<'EOF'`) だけ。`git commit -m x && cat <<EOF > f` の後ろのコマンドや、`--author "$(cat <<EOF ...)"`
    のようなメッセージでない値の本文を、メッセージと取り違えないため。
    """
    bodies = [command[heredoc.body[0] : heredoc.body[1]] for heredoc in heredocs]

    # git は -m を複数受け取ると段落として連結するため、同じ形に組み立てる
    # ほかのコマンド (git tag -m など) の -m を拾わないよう、commit の引数だけを見る
    messages = [
        message_value(value, bodies)
        for name, value in commit_options(args)
        if name in MESSAGE_OPTIONS and value is not None
    ]
    if not messages:
        return stdin_heredoc(args, bodies)
    texts = [message for message in messages if message is not None]
    if len(texts) < len(messages):
        return None
    return MESSAGE_PARAGRAPH_SEPARATOR.join(texts)


def has_body(lines: list[str]) -> bool:
    """subject の後ろの行に、空行とトレーラ以外の行があるかを返す"""
    return any(line and not TRAILER_RE.match(line) for line in map(str.strip, lines))


def is_top_directory(root: Path, name: str) -> bool:
    """name が、プロジェクトの直下のディレクトリの名前かを返す

    name はコミットメッセージのスコープ (外から来た値) なので、別の場所を指す名前 (`..`、`a/b`、`/tmp`) は
    調べない。長すぎる名前 (ENAMETOOLONG) や NUL を含む名前で、検査ごと落ちないようにする。
    """
    if PATH_SEPARATOR in name or name in SPECIAL_DIRECTORIES:
        return False
    try:
        return (root / name).is_dir()
    except (OSError, ValueError):
        return False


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
        return deny(f"コミットメッセージの subject が規約に合っていません: {quote_value(subject)}", rules)

    scope = matched.group(SUBJECT_SCOPE_GROUP)
    if scope not in scopes:
        reason = f"スコープ {quote_value(scope)} は {LABELS_PATH} にありません。"
        if is_top_directory(root, scope):
            directory = quote_value(f"{scope}{PATH_SEPARATOR}")
            reason += f"\n  直下に {directory} があります。/gh-flow:setup でラベルを追加してください。"
        return deny(reason, rules)

    if matched.group(SUBJECT_TEXT_GROUP).endswith(SUBJECT_PERIODS):
        return deny(f"subject の末尾に句点をつけないでください: {quote_value(subject)}", rules)

    if not has_body(lines[1:]):
        return deny(
            "本文がありません。subject の後に空行をあけて、何が問題だったか・どう変更したかを書いてください。",
            rules,
        )

    if len(subject) > MAX_SUBJECT_LEN:
        return Verdict(
            system_message=(
                f"subject が {len(subject)} 文字です ({MAX_SUBJECT_LEN} 文字以内が目安): {quote_value(subject)}"
            )
        )
    return ALLOW


def check(payload: HookInput) -> Verdict:
    """Bash のコマンドの git commit のメッセージを検査する"""
    command = shell_command(payload.get("tool_input", {}))
    # コマンドの先頭かシェルの区切りの直後にあるものだけを対象にする (文字列に含むだけの誤検知を避ける)
    # ヒアドキュメントは全体から 1 回だけ探し、git commit の位置で絞る (commit_heredocs)
    heredocs = find_heredocs(command)
    commit_pos = commit_position(command, heredocs)
    if commit_pos is None:
        return ALLOW

    args = commit_args(command, heredocs, commit_pos)
    # メッセージを変更しない・エディタで書く場合は検査しない
    if args is None or skips_check(args):
        return ALLOW

    message = extract_message(command, commit_heredocs(heredocs, commit_pos), args)
    if message is None:
        return ALLOW
    return check_message(message, project_dir(payload))
