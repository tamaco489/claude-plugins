#!/usr/bin/env python3
"""labels.md のラベル定義を JSON で出力する

sync-labels スキルの Step 2 と Step 8 が使う。表の読み取りは hooks と同じ _github_rules.py に任せる。

使い方:
    ${CLAUDE_PLUGIN_ROOT}/skills/sync-labels/scripts/read-labels.py [定義ファイル]

既定の定義ファイルはカレントディレクトリからの .claude/rules/github/labels.md。
出力は [{"name": ..., "color": ..., "description": ...}, ...] で、色は # を外した 6 桁、
説明はバッククォートを外した「対象スコープ」の文言。
"""

import json
import sys
from pathlib import Path
from typing import Final

# 表の読み取りを hooks と共有するため、プラグインの hooks/ から import する
# このファイルは <プラグイン>/skills/sync-labels/scripts/ にあり、<プラグイン>/hooks/ はそこから ../../../hooks
sys.path.insert(0, str((Path(__file__).resolve().parent / "../../../hooks").resolve()))

from _github_rules import LABELS_PATH, quote_value, read_labels, use_utf8_output

# GitHub のラベル説明の上限
MAX_DESCRIPTION: Final = 100
# 説明から外すバッククォート (GitHub のラベル説明では Markdown にならないため)
BACKTICK: Final = "`"
# 定義ファイルが無い・読めないときの終了コード
EXIT_SUCCESS: Final = 0
EXIT_FAILURE: Final = 1


def main() -> int:
    # ロケールが UTF-8 でない環境でも、日本語の出力とエラーの文言で落ちないようにする
    use_utf8_output()
    args = sys.argv[1:]
    path = Path(args[0]) if args else LABELS_PATH
    if not path.exists():
        print(f"定義ファイルが見つかりません: {path}", file=sys.stderr)
        return EXIT_FAILURE

    labels = [label._replace(description=label.description.replace(BACKTICK, "")) for label in read_labels(path)]
    too_long = next((label for label in labels if len(label.description) > MAX_DESCRIPTION), None)
    if too_long is not None:
        print(f"説明が {MAX_DESCRIPTION} 文字を超えています: {quote_value(too_long.name)}", file=sys.stderr)
        return EXIT_FAILURE

    if not labels:
        print(f"ラベルの表を読み取れませんでした: {path}", file=sys.stderr)
        return EXIT_FAILURE

    print(json.dumps([label._asdict() for label in labels], ensure_ascii=False, indent=2))
    return EXIT_SUCCESS


if __name__ == "__main__":
    sys.exit(main())
