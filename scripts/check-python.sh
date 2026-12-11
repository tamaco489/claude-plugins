#!/usr/bin/env bash
# プラグインの Python (hooks とスキルのスクリプト) を静的に検査し、回帰テスト (tests/) を流す。設定は pyproject.toml
#
# 次の 2 か所から呼ばれる。検査の中身とツールの版は、このファイルだけで持つ
#   - .githooks/pre-commit (git commit の前)
#   - .github/workflows/ci-python.yaml (PR と main への push)
#
# 手元で直接流してもよい: scripts/check-python.sh
# 検査するのは作業ツリーのファイル。commit に入れない変更が残っていても、それを含めて検査する
#
# 必要なもの: uv (ruff と mypy は uvx で、指定の版を取ってきて動かす)

set -euo pipefail

# 検査ツールの版。上げるときは、このファイルだけを変える
# 版は Renovate が上げる (renovate.json)。直前の行の `# renovate:` の注釈で、どこから版を引くかを伝えている
# renovate: datasource=pypi depName=ruff
RUFF_VERSION="0.17.7"
# renovate: datasource=pypi depName=mypy
MYPY_VERSION="2.4.1"
# プラグインが動く最低の Python。pyproject.toml の target-version / python_version (3.12) と揃える
# CI で使う版を決めるため、パッチ版まで固定する。Renovate は 3.12 系のパッチ版だけを上げる
# 脆弱性は scripts/check-python-vulns.py が週に 1 回調べる
# renovate: datasource=python-version depName=python versioning=python
MIN_PYTHON="3.12.16"

cd "$(git rev-parse --show-toplevel)"

if ! command -v uv >/dev/null 2>&1; then
  echo "uv が見つかりません。https://docs.astral.sh/uv/ の手順で入れてください。" >&2
  exit 1
fi

# GitHub Actions では、ruff の指摘を PR の差分の上に出す
ruff_format="full"
if [ -n "${GITHUB_ACTIONS:-}" ]; then
  ruff_format="github"
fi

failed=()

# 1 つが失敗しても残りを流し、最後にまとめて報告する (1 回で直すべきものをすべて見せるため)
run() {
  local name="$1"
  shift
  echo "==> ${name}"
  if ! "$@"; then
    failed+=("${name}")
  fi
}

check_compile() {
  # ruff と mypy は新しい構文を見落とすことがあるため、最低の版で実際にコンパイルする
  git ls-files -z '*.py' | xargs -0 uv run --quiet --no-project --python "${MIN_PYTHON}" -m py_compile
}

check_executable() {
  # hooks から直接実行するスクリプトは実行権限が要る。_ で始まるものは import する部品なので対象外
  local bad
  bad=$(git ls-files -s 'plugins/*/hooks/*.py' | awk '$1 != "100755" && $4 !~ /\/_/ {print $4}')
  if [ -n "${bad}" ]; then
    echo "実行権限がありません (chmod +x してから git add し直す):" >&2
    echo "${bad}" >&2
    return 1
  fi
}

check_tests() {
  # 回帰テストを、プラグインが動く最低の版の Python で流す。標準ライブラリの unittest だけを使う
  # hook は、実際と同じく入力の JSON を標準入力に渡して、この Python の別のプロセスで実行する
  # バイトコードを書かない (テストが実行する hooks の下に __pycache__ を作らないため)
  PYTHONDONTWRITEBYTECODE=1 uv run --quiet --no-project --python "${MIN_PYTHON}" \
    -m unittest discover --start-directory tests --top-level-directory tests
}

run "ruff check" uvx "ruff@${RUFF_VERSION}" check --output-format="${ruff_format}" .
run "ruff format" uvx "ruff@${RUFF_VERSION}" format --check .
run "mypy" uvx "mypy@${MYPY_VERSION}"
run "compile on Python ${MIN_PYTHON}" check_compile
run "hook scripts are executable" check_executable
run "tests on Python ${MIN_PYTHON}" check_tests

if [ "${#failed[@]}" -gt 0 ]; then
  echo >&2
  echo "失敗した検査: ${failed[*]}" >&2
  echo "整形のずれは uvx ruff@${RUFF_VERSION} format . で直せる" >&2
  exit 1
fi

echo
echo "すべての検査が通りました"
