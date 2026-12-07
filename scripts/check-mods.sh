#!/usr/bin/env bash
# mod (hooks module を持つプラグイン) を検査する。CI (ci-mods) と git の pre-commit (.githooks/) で共有する
#
# 対象: hooks/hooks.json か plugin.json に "modules" を書いているプラグインと、plugins/ の .ts・.tsx (git add したもの)
# 検査:
#   - Biome の lint (設定は直下の biome.json)
#   - prettier の整形
#   - claude plugin validate (マニフェストと hooks module)。型のエラーは validate が警告として出すだけなので、
#     --json の出力から "error TS" を拾って失敗にする
#   - 使う $ の能力 (calls、events、env、hosts、registers) が scripts/mod-capabilities.json の一覧の中にあるか。
#     ほかのプラグインの状態を読み書きしていないか。validate の出力の形が変わったら失敗にする
#   - tests/ があれば claude plugin test (回帰テスト)
# 1 つが失敗しても残りを流し、最後に失敗したものをまとめて表示する
#
# 手元で直接流してもよい: scripts/check-mods.sh
# 必要なもの: claude (Claude Code)、npx (Node.js)、jq

set -uo pipefail

# 検査ツールの版。上げるときは、このファイルだけを変える
# 版は Renovate が上げる (renovate.json)。直前の行の `# renovate:` の注釈で、どこから版を引くかを伝えている
# 脆弱性は scripts/check-npm-vulns.py が、同じ注釈を読んで週に 1 回調べる
# renovate: datasource=npm depName=@biomejs/biome
BIOME_VERSION="2.6.10"
# renovate: datasource=npm depName=prettier
PRETTIER_VERSION="3.10.2"

# 使ってよい能力の一覧
CAPABILITIES="scripts/mod-capabilities.json"

cd "$(git rev-parse --show-toplevel)" || exit 1

for command_name in claude npx jq; do
  if ! command -v "${command_name}" >/dev/null 2>&1; then
    echo "${command_name} が見つかりません。入れてから流してください。" >&2
    exit 1
  fi
done

# GitHub Actions では、Biome の指摘を PR の差分の上に出す
biome_reporter="default"
if [ -n "${GITHUB_ACTIONS:-}" ]; then
  biome_reporter="github"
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

# git が知っている .ts・.tsx だけを対象にする (git の対象外の .claude-plugin/types/ を自然に除くため)
# 新しく作ったファイルは、git add してから流す (足さないと検査の対象に入らない)
ts_files=()
while IFS= read -r -d '' file; do
  ts_files+=("${file}")
done < <(git ls-files -z 'plugins/*.ts' 'plugins/*.tsx')

check_biome() {
  [ "${#ts_files[@]}" -eq 0 ] && return 0
  npx --yes "@biomejs/biome@${BIOME_VERSION}" lint --reporter="${biome_reporter}" "${ts_files[@]}"
}

check_prettier() {
  [ "${#ts_files[@]}" -eq 0 ] && return 0
  npx --yes "prettier@${PRETTIER_VERSION}" --check "${ts_files[@]}"
}

# validate --json の出力から、型のエラー ("error TS") を拾う。マニフェストと、それぞれのファイルの両方を見る
# message が無い項目は空として扱う。jq が失敗したら (出力が JSON でない、形が違う) 検査ごと失敗にする
TYPE_ERRORS_JQ='
  (.manifest, .contents[]?) | (.file // "") as $f
  | ((.errors // []) + (.warnings // []))[]
  | (.message // "" | tostring) as $m
  | select($m | test("^error TS[0-9]+"))
  | "\($f): \(.path // "" | tostring): \($m)"'

# validate --json の uses を、一覧と照らし合わせる。知らないキーが出たら、形が変わったとして失敗にする
# (照らし合わせない能力が増えたのに、黙って通すことを防ぐため)
CAPABILITIES_JQ='
  # 引数の名前を $keys にすると、jq では組み込みの keys が引数で隠れる。そのため $expected にする
  def known($value; $expected; $where):
    if ($value | type) != "object" then error("\($where) がオブジェクトではありません")
    elif (($value | keys) - $expected) != [] then error("\($where) に知らないキーがあります: \(($value | keys) - $expected)")
    else $value end;
  def strings($value; $where):
    if ($value | type) != "array" then error("\($where) が配列ではありません")
    elif ($value | all(type == "string")) | not then error("\($where) に文字列でない値があります")
    else $value end;
  ($allowed[0][$name]) as $a
  | (["calls", "env", "events", "hosts", "registers"] | map(. as $k | strings($a[$k]; "一覧の \($k)"))) as $_
  | [(.manifest.modules[]?, .contents[]?.modules[]?) | .uses]
  | if length == 0 then error("validate の出力に modules がありません") else . end
  | map(known(.; ["calls", "env", "events", "hosts", "registers", "state"]; "uses"))
  | (map(strings(.calls; "uses.calls")) | add) as $calls
  | (map(strings(.events; "uses.events")) | add) as $events
  | (map(known(.env; ["reads", "writes"]; "uses.env") | strings(.reads; "env.reads") + strings(.writes; "env.writes")) | add) as $env
  | (map(known(.hosts; ["named", "unread"]; "uses.hosts") | strings(.named; "hosts.named") + (.unread | map(tostring))) | add) as $hosts
  | (map(known(.registers; ["agent", "command", "tool", "unread"]; "uses.registers") | to_entries | map(.value | map(tostring)) | add) | add) as $registers
  | (map(known(.state; ["reads", "writes"]; "uses.state") | .reads + .writes) | add | map(.plugin) | unique) as $state_plugins
  | ($calls - $a.calls | map("calls: " + .))
    + ($events - $a.events | map("events: " + .))
    + ($env - $a.env | map("env: " + .))
    + ($hosts - $a.hosts | map("hosts: " + .))
    + ($registers - $a.registers | map("registers: " + .))
    + ($state_plugins - [$name] | map("state: ほかのプラグイン (" + tostring + ") の状態"))
  | unique[]'

# validate を流し、失敗 (exit 1) に加えて、警告として出る型のエラー ("error TS") も失敗にする
check_validate() {
  local plugin="$1" report="$2" status="$3" type_errors
  # 何も出さずに終わったとき (--json を知らない版、落ちた) は、jq が出力なしで通ってしまうので、ここで失敗にする
  if [ -z "${report}" ]; then
    echo "validate --json が何も出力しませんでした" >&2
    return 1
  fi
  if ! type_errors="$(jq -r "${TYPE_ERRORS_JQ}" <<<"${report}")"; then
    echo "validate --json の出力を読めませんでした (形が変わった可能性)" >&2
    return 1
  fi
  if [ -n "${type_errors}" ]; then
    echo "型のエラー:" >&2
    echo "${type_errors}" >&2
    return 1
  fi
  if [ "${status}" -ne 0 ]; then
    claude plugin validate "${plugin}" >&2
    return 1
  fi
}

# validate --json の uses を、scripts/mod-capabilities.json の一覧と照らし合わせる
check_capabilities() {
  local plugin="$1" report="$2" name outside
  name="$(basename "${plugin}")"
  if [ -z "${report}" ]; then
    echo "validate --json が何も出力しませんでした" >&2
    return 1
  fi
  if ! jq -e --arg name "${name}" 'has($name)' "${CAPABILITIES}" >/dev/null; then
    echo "${CAPABILITIES} に ${name} の一覧がありません。使う能力を書いてください。" >&2
    return 1
  fi
  if ! outside="$(jq -r --arg name "${name}" --slurpfile allowed "${CAPABILITIES}" "${CAPABILITIES_JQ}" <<<"${report}")"; then
    echo "validate --json の uses か ${CAPABILITIES} を読めませんでした (形が変わった可能性)" >&2
    return 1
  fi
  if [ -n "${outside}" ]; then
    echo "${CAPABILITIES} の一覧に無い能力を使っています (${name}):" >&2
    echo "${outside}" >&2
    echo "使うなら、一覧とプラグインの README の「使う能力」を同じ PR で変えてください。" >&2
    return 1
  fi
}

run "biome lint" check_biome
run "prettier" check_prettier

# hooks module を宣言しうる場所 (hooks/hooks.json と plugin.json) に "modules" があるプラグインを対象にする
for plugin in plugins/*/; do
  plugin="${plugin%/}"
  if ! grep -qs '"modules"' "${plugin}/hooks/hooks.json" "${plugin}/.claude-plugin/plugin.json"; then
    continue
  fi

  # validate は数秒かかるので、1 つのプラグインに 1 回だけ流し、結果を 2 つの検査で使う
  report="$(claude plugin validate --json "${plugin}")"
  status=$?
  run "validate ${plugin}" check_validate "${plugin}" "${report}" "${status}"
  run "capabilities ${plugin}" check_capabilities "${plugin}" "${report}"
  if [ -d "${plugin}/tests" ]; then
    run "test ${plugin}" claude plugin test "${plugin}"
  fi
done

if [ "${#failed[@]}" -gt 0 ]; then
  echo >&2
  echo "失敗した検査:" >&2
  printf '  - %s\n' "${failed[@]}" >&2
  exit 1
fi

echo "すべての検査が通りました。"
