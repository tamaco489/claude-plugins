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
import pathlib
import sys

# 表の読み取りを hooks と共有するため、プラグインの hooks/ から import する
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3] / "hooks"))

from _github_rules import LABELS_PATH, read_labels  # noqa: E402

# GitHub のラベル説明の上限
MAX_DESCRIPTION = 100


def main():
    path = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else LABELS_PATH
    if not path.exists():
        print(f"定義ファイルが見つかりません: {path}", file=sys.stderr)
        sys.exit(1)

    labels = read_labels(path)
    for label in labels:
        label["description"] = label["description"].replace("`", "")
        if len(label["description"]) > MAX_DESCRIPTION:
            print(f"説明が {MAX_DESCRIPTION} 文字を超えています: {label['name']}", file=sys.stderr)
            sys.exit(1)

    if not labels:
        print(f"ラベルの表を読み取れませんでした: {path}", file=sys.stderr)
        sys.exit(1)

    print(json.dumps(labels, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
