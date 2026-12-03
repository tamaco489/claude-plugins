"""gh-flow の sync-labels スキルの read-labels.py のテスト

labels.md の表を JSON で出す。説明が上限を超える・表が無い・読めない・ファイルが無いときは、終了コード 1 で失敗する。
"""

import json
import unittest
from typing import Final

from _support import (
    EXIT_FAILURE,
    EXIT_SUCCESS,
    LABELS_PATH,
    LABELS_TABLE,
    LONG_VALUE_CHARS,
    MAX_TRUNCATED_OUTPUT_CHARS,
    READ_LABELS_SCRIPT,
    TRUNCATED_MARK,
    ProjectTestCase,
    run_script,
)

# LABELS_TABLE を読んだ結果。色は # を外した小文字、説明はバッククォートを外す
EXPECTED_LABELS: Final = [
    {"name": "repo", "color": "0e8a16", "description": "リポジトリ全体 (docs/ 配下)"},
    {"name": "claude", "color": "f49c51", "description": "Claude Code の設定 (CLAUDE.md、.claude/)"},
    {"name": "docs", "color": "0075ca", "description": "ドキュメント"},
]

# GitHub のラベルの説明の上限 (文字数)
MAX_DESCRIPTION: Final = 100


def label_row(description: str) -> str:
    return f"| `long` | `#ffffff` | {description} |\n"


class ReadLabelsTest(ProjectTestCase):
    def setUp(self) -> None:
        self.project = self.make_project()

    def test_default_path(self) -> None:
        """引数が無ければ、カレントディレクトリの .claude/rules/github/labels.md を読む"""
        self.write_file(self.project, LABELS_PATH, LABELS_TABLE)
        run = run_script(READ_LABELS_SCRIPT, cwd=self.project)
        self.assertEqual(run.returncode, EXIT_SUCCESS, run.stderr)
        self.assertEqual(json.loads(run.stdout), EXPECTED_LABELS)

    def test_path_argument(self) -> None:
        path = self.write_file(self.project, LABELS_PATH.with_name("other.md"), LABELS_TABLE)
        run = run_script(READ_LABELS_SCRIPT, args=[str(path)], cwd=self.project)
        self.assertEqual(run.returncode, EXIT_SUCCESS, run.stderr)
        self.assertEqual(json.loads(run.stdout), EXPECTED_LABELS)

    def test_description_limit(self) -> None:
        """説明は上限ちょうどまで通し、超えると失敗する。バッククォートは数えない"""
        cases = (
            ("あ" * MAX_DESCRIPTION, EXIT_SUCCESS),
            (f"`{'あ' * MAX_DESCRIPTION}`", EXIT_SUCCESS),
            ("あ" * (MAX_DESCRIPTION + 1), EXIT_FAILURE),
        )
        for description, expected in cases:
            with self.subTest(length=len(description)):
                self.write_file(self.project, LABELS_PATH, LABELS_TABLE + label_row(description))
                run = run_script(READ_LABELS_SCRIPT, cwd=self.project)
                self.assertEqual(run.returncode, expected, run.stderr)

    def test_long_name_is_truncated(self) -> None:
        """説明が長すぎるラベルの名前は、上限の長さで切って stderr に書く"""
        row = f"| `{'n' * LONG_VALUE_CHARS}` | `#ffffff` | {'あ' * (MAX_DESCRIPTION + 1)} |\n"
        self.write_file(self.project, LABELS_PATH, LABELS_TABLE + row)
        run = run_script(READ_LABELS_SCRIPT, cwd=self.project)
        self.assertEqual(run.returncode, EXIT_FAILURE)
        self.assertLess(len(run.stderr), MAX_TRUNCATED_OUTPUT_CHARS)
        self.assertIn(f"n'{TRUNCATED_MARK}", run.stderr)

    def test_failures(self) -> None:
        """表が無い・UTF-8 でないときは失敗し、理由を stderr に書く"""
        cases: tuple[tuple[str | bytes, str], ...] = (
            ("# ラベル\n\n表はまだ無い\n", "読み取れませんでした"),
            ("| `x` | `#fff` | 色が 3 桁 |\n", "読み取れませんでした"),
            (LABELS_TABLE.encode("utf-16"), "読み取れませんでした"),
            ("あ".encode("shift_jis") + LABELS_TABLE.encode("utf-8"), "読み取れませんでした"),
        )
        for content, message in cases:
            with self.subTest(content=content[:20]):
                self.write_file(self.project, LABELS_PATH, content)
                run = run_script(READ_LABELS_SCRIPT, cwd=self.project)
                self.assertEqual(run.returncode, EXIT_FAILURE)
                self.assertEqual(run.stdout, "")
                self.assertIn(message, run.stderr)

    def test_missing_file(self) -> None:
        run = run_script(READ_LABELS_SCRIPT, cwd=self.project)
        self.assertEqual(run.returncode, EXIT_FAILURE)
        self.assertIn("見つかりません", run.stderr)


if __name__ == "__main__":
    unittest.main()
