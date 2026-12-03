#!/bin/bash
# effort-router と組み合わせるステータスラインの雛形 (2 行)
#
# effort-router は、ステータスラインの 1 行目の末尾に、今のエフォートを足す。
# 1 行目を短くしておくと、エフォートと理由が切れにくい。
#
#   1 行目: [モデル] 📁 ディレクトリ | 🌿 ブランチ
#   2 行目: コンテキストの使用率 | 費用 | 経過時間 | 直近のリクエストのキャッシュの読み書き
#
# 必要なもの: bash、jq、git
# 使い方: README の「ステータスラインの例」を参照
input=$(cat)

MODEL=$(echo "$input" | jq -r '.model.display_name')
DIR=$(echo "$input" | jq -r '.workspace.current_dir')
COST=$(echo "$input" | jq -r '.cost.total_cost_usd // 0')
PCT=$(echo "$input" | jq -r '.context_window.used_percentage // 0' | cut -d. -f1)
DURATION_MS=$(echo "$input" | jq -r '.cost.total_duration_ms // 0')

CYAN='\033[36m'; GREEN='\033[32m'; YELLOW='\033[33m'; RED='\033[31m'; RESET='\033[0m'

# コンテキスト使用率に応じてバーの色を変える (70% 未満: 緑、70-89%: 黄、90% 以上: 赤)
if [ "$PCT" -ge 90 ]; then BAR_COLOR="$RED"
elif [ "$PCT" -ge 70 ]; then BAR_COLOR="$YELLOW"
else BAR_COLOR="$GREEN"; fi

FILLED=$((PCT / 10)); EMPTY=$((10 - FILLED))
[ "$FILLED" -gt 0 ] && printf -v FILL "%${FILLED}s" && BAR="${FILL// /█}" || BAR=""
[ "$EMPTY" -gt 0 ] && printf -v PAD "%${EMPTY}s" && BAR="${BAR}${PAD// /░}"

# 直近のリクエストのキャッシュの読み書き
# エフォートが変わった直後に write が跳ね、cache が 0 に近づいたら、キャッシュが外れている
CACHE_READ=$(echo "$input" | jq -r '.context_window.current_usage.cache_read_input_tokens // 0')
CACHE_WRITE=$(echo "$input" | jq -r '.context_window.current_usage.cache_creation_input_tokens // 0')
CTX_SIZE=$(echo "$input" | jq -r '.context_window.context_window_size // 200000')
CTX_USED=$(echo "$input" | jq -r '(.context_window.current_usage // {}) | ((.input_tokens // 0) + (.cache_creation_input_tokens // 0) + (.cache_read_input_tokens // 0))')

# 数値を 1.2M / 45k の形に整形する
fmt() {
  awk -v n="${1:-0}" 'BEGIN{
    if (n >= 1000000) printf "%.1fM", n/1000000;
    else if (n >= 1000) printf "%dk", n/1000;
    else printf "%d", n }'
}

MINS=$((DURATION_MS / 60000)); SECS=$(((DURATION_MS % 60000) / 1000))
COST_FMT=$(printf '$%.4f' "$COST")

BRANCH=""
if git -C "$DIR" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
  B=$(git -C "$DIR" symbolic-ref --short HEAD 2>/dev/null)
  [ -n "$B" ] && BRANCH=" | 🌿 $B"
fi

printf "${CYAN}[%s]${RESET} 📁 %s%s\n" "$MODEL" "${DIR##*/}" "$BRANCH"
printf "${BAR_COLOR}%s${RESET} %s%% (%s/%s) | ${YELLOW}%s${RESET} | ⏱️ %dm %ds | cache ${GREEN}%s${RESET} write ${YELLOW}%s${RESET}\n" \
  "$BAR" "$PCT" "$(fmt "$CTX_USED")" "$(fmt "$CTX_SIZE")" "$COST_FMT" "$MINS" "$SECS" "$(fmt "$CACHE_READ")" "$(fmt "$CACHE_WRITE")"
