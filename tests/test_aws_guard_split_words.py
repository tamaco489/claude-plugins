"""aws-guard の字句の分け方 (_aws_guard.split_words) が、shlex と同じ結果になることのテスト

split_words は、shlex.shlex(posix=True, punctuation_chars=";&|()") に whitespace_split = True を付けたものを、
時間が入力の長さに比例するように書き直したもの。止める・通すの判定が変わらないよう、同じ字句を返し、
同じ入力で ValueError を出すことを、シェルで意味を持つ文字を並べた、短い入力のすべての組み合わせと、
長めのランダムな入力で確かめる。
hook の外から確かめにくい (字句は出力に出ない) ため、関数を直接呼ぶ。
"""

import itertools
import random
import shlex
import sys
import unittest
from collections.abc import Callable
from typing import Final

from _support import AWS_GUARD_HOOKS_DIR

# hook と同じく、hooks/ のモジュールを import する
sys.path.insert(0, str(AWS_GUARD_HOOKS_DIR))
from _aws_guard import SEPARATOR_CHARS, split_words

# 入力に使う文字。shlex で扱いの違う文字を 1 つずつ選ぶ: ふつうの文字、シングルクォート、ダブルクォート、
# バックスラッシュ、コメントの始まり、区切りの記号、空白、改行 (コメントは改行まで続く)
ALPHABET: Final = "a'\"\\#; \n"
# 組み合わせを作る、入力の長さの上限 (8 文字から 6 文字まで並べると、約 30 万通り)
MAX_LENGTH: Final = 6
# ランダムな入力に使う文字 (区切りの記号や空白の種類も混ぜる)、入力の数と長さの上限。
# 結果を毎回同じにするため、乱数の種を決めておく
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
    "'unclosed",
    'echo "x',
    "a#b c",
    "a # b\nc",
    "a;;b",
    "a&&b||c|d",
    "(a)",
    "a)b",
    ";#x\ny",
    "''#x",
)


def shlex_words(text: str) -> list[str]:
    lexer = shlex.shlex(text, posix=True, punctuation_chars=SEPARATOR_CHARS)
    lexer.whitespace_split = True
    return list(lexer)


def outcome(split: Callable[[str], list[str]], text: str) -> tuple[str, object]:
    """字句に分けた結果か、ValueError の文言を返す"""
    try:
        return ("words", split(text))
    except ValueError as error:
        return ("error", str(error))


class SplitWordsTest(unittest.TestCase):
    def assert_same(self, text: str) -> None:
        self.assertEqual(outcome(split_words, text), outcome(shlex_words, text), repr(text))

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
