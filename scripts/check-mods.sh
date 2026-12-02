#!/usr/bin/env bash
# mod (hooks module を持つプラグイン) を検査する。CI (ci-mods) と git の pre-commit (.githooks/) で共有する
#
# 対象: plugins/*/hooks/hooks.json に "modules" を書いているプラグイン
# 検査: claude plugin validate (マニフェストと、型を含む hooks module の検査) と、
#       tests/ があれば claude plugin test (回帰テスト)
# 1 つが失敗しても残りを流し、最後に失敗したものをまとめて表示する

set -uo pipefail

cd "$(git rev-parse --show-toplevel)"

if ! command -v claude >/dev/null 2>&1; then
  echo "claude が見つかりません。Claude Code を入れてから流してください。" >&2
  exit 1
fi

failed=()

for hooks_json in plugins/*/hooks/hooks.json; do
  if ! grep -q '"modules"' "$hooks_json"; then
    continue
  fi
  plugin="$(dirname "$(dirname "$hooks_json")")"

  echo "== validate ${plugin}"
  if ! claude plugin validate "$plugin"; then
    failed+=("validate ${plugin}")
  fi

  if [ ! -d "${plugin}/tests" ]; then
    continue
  fi
  echo "== test ${plugin}"
  if ! claude plugin test "$plugin"; then
    failed+=("test ${plugin}")
  fi
done

if [ "${#failed[@]}" -gt 0 ]; then
  echo >&2
  echo "失敗した検査:" >&2
  printf '  - %s\n' "${failed[@]}" >&2
  exit 1
fi

echo "すべての検査が通りました。"
