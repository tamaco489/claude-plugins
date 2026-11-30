"""gh-flow の字句の分け方 (_github_rules.split_shell_words) が、shlex と同じ結果になることのテスト

split_shell_words は、gh-flow の検査が使っていた 2 つの shlex の分け方を、
時間が入力の長さに比例するように書き直したもの。
- 既定の引数: shlex.split (gh pr create などの引数、渡したファイルのパス)
- コミットの引数: shlex.shlex(posix=True, punctuation_chars=";&|\\n") に whitespace_split = True、
  whitespace = " \\t\\r"、commenters = "" を付けたもの (_commit_message.commit_args)
止める・通すの判定が変わらないよう、同じ字句を返し、同じ入力で ValueError を出すことを、
短い入力のすべての組み合わせと、長めのランダムな入力で確かめる。
hook の外から確かめにくい (字句は出力に出ない) ため、関数を直接呼ぶ。
"""

import itertools
import random
import shlex
import sys
import unittest
from collections.abc import Callable
from typing import Final

from _support import GH_FLOW_HOOKS_DIR

# hook と同じく、hooks/ のモジュールを import する
sys.path.insert(0, str(GH_FLOW_HOOKS_DIR))
from _commit_message import COMMIT_PUNCTUATION, COMMIT_WHITESPACE, NO_COMMENTERS
from _github_rules import split_shell_words

# 入力に使う文字。shlex で扱いの違う文字を 1 つずつ選ぶ: ふつうの文字、シングルクォート、ダブルクォート、
# バックスラッシュ、コメントの始まり (どちらの分け方でも読み捨てない)、区切りの記号、空白、改行
ALPHABET: Final = "a'\"\\#; \n"
# 組み合わせを作る、入力の長さの上限 (8 文字から 6 文字まで並べると、約 30 万通り)
MAX_LENGTH: Final = 6
# ランダムな入力に使う文字、入力の数と長さの上限。結果を毎回同じにするため、乱数の種を決めておく
RANDOM_ALPHABET: Final = "ab'\"\\#;&|() \t\r\n=-$`\x00é"
RANDOM_CASES: Final = 20_000
RANDOM_MAX_LENGTH: Final = 40
RANDOM_SEED: Final = 20261201

# 手で選んだ、間違えやすい入力
EDGE_CASES: Final = (
    "",
    "''",
    "a''b",
    '"a\\"b"',
    "'a\\'",
    '"a\\x"',
    "a\\",
    "a\\\nb",
    "'unclosed",
    'echo "x',
    "#1 feat: x",
    "-m '#1 feat' && git push",
    "a;;b\nc",
    "a&&b||c|d",
    "a\r\tb",
)

type Split = Callable[[str], list[str]]


def shlex_commit(text: str) -> list[str]:
    lexer = shlex.shlex(text, posix=True, punctuation_chars=COMMIT_PUNCTUATION)
    lexer.whitespace_split = True
    lexer.whitespace = COMMIT_WHITESPACE
    lexer.commenters = NO_COMMENTERS
    return list(lexer)


def split_commit(text: str) -> list[str]:
    return split_shell_words(
        text, punctuation_chars=COMMIT_PUNCTUATION, whitespace=COMMIT_WHITESPACE, commenters=NO_COMMENTERS
    )


# 比べる組: (名前, 書き直したもの, shlex)
PAIRS: Final[tuple[tuple[str, Split, Split], ...]] = (
    ("shlex.split", split_shell_words, shlex.split),
    ("commit", split_commit, shlex_commit),
)


def outcome(split: Split, text: str) -> tuple[str, object]:
    """字句に分けた結果か、ValueError の文言を返す"""
    try:
        return ("words", split(text))
    except ValueError as error:
        return ("error", str(error))


class SplitShellWordsTest(unittest.TestCase):
    def assert_same(self, text: str) -> None:
        for name, mine, reference in PAIRS:
            self.assertEqual(outcome(mine, text), outcome(reference, text), f"{name}: {text!r}")

    def test_edge_cases(self) -> None:
        for text in EDGE_CASES:
            with self.subTest(text=text):
                self.assert_same(text)

    def test_all_short_inputs(self) -> None:
        for length in range(MAX_LENGTH + 1):
            for chars in itertools.product(ALPHABET, repeat=length):
                self.assert_same("".join(chars))

    def test_random_inputs(self) -> None:
        rng = random.Random(RANDOM_SEED)  # noqa: S311 -- テストの入力を作るだけで、暗号には使わないため
        for _ in range(RANDOM_CASES):
            length = rng.randint(0, RANDOM_MAX_LENGTH)
            self.assert_same("".join(rng.choice(RANDOM_ALPHABET) for _ in range(length)))


if __name__ == "__main__":
    unittest.main()
