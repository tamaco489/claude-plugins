#!/usr/bin/env python3
"""AWS を変更する操作を、Claude が実行しないように止める PreToolUse フック

止めるもの (Bash)
    - terraform / tofu: apply / destroy / import / taint / untaint / force-unlock
    - terraform / tofu の state: rm / mv / push / replace-provider
    - cdk: deploy / destroy / bootstrap、sam: deploy / delete / sync
    - docker push / docker image push
      (--context / -H / -Dc などの値を取るグローバルオプションは、値と合わせて読み飛ばす)
    - aws CLI のうち、読み取り (describe / list / get など) 以外の操作
    - プロジェクトの設定 (.claude/aws-guard.json) で指定した just のレシピとスクリプト

止めるもの (AWS MCP の run_script)
    - call_boto3 の operation_name が読み取り (Describe / List / Get など) 以外のもの
    - operation_name を文字列で書いていないもの (中身を確かめられないため)

通すもの
    - terraform の init / plan / fmt / validate / output / show / state list など、tflint、trivy
    - aws CLI と boto3 の読み取り

コマンドは ; && || | ( ) 改行 で区切り、区切りごとに先頭のコマンドを見る
    - heredoc の本文と、クォートの中の文字は区切りとして扱わない (文章の中の語を、コマンドと取り違えないため)
    - heredoc の本文は、開始の次の行から、区切りの語だけの行 (<<- なら先頭のタブを許す) の手前まで。
      終わりの行が無いものは heredoc として扱わず、中も調べる
    - env / sudo / timeout / nice / aws-vault exec / direnv exec などの前置きは、
      オプションとその値、timeout の時間、aws-vault のプロファイル、direnv のディレクトリを読み飛ばして外す

次の中身も、コマンドとして同じように調べる (入れ子は MAX_NESTED_DEPTH 段まで)
    - bash / sh / zsh の -c (-lc などのまとめた形を含む) に渡した文字列
    - bash / sh / zsh に -c 無しで渡した heredoc の本文とヒアストリング (<<< の後ろ)
    - バッククォートのコマンド置換 (クォートの外とダブルクォートの中)、ダブルクォートの中の $(...)
    - eval の引数をつないだ文字列
    - find の -exec / -execdir / -ok / -okdir から ; か + までのコマンド
    - bash / sh / zsh に渡したスクリプトのファイル名 (設定の deny_scripts と比べる)

中身を文字として書いていないもの (eval "$CMD" など) と、
AWS の SDK を直接呼ぶプログラム (python3 -c "import boto3; ..." など) は、判断できないので通す

入力が JSON として読めない、または想定外の形なら、検査せずに通す。
止めるときは、止めた操作 (上限の長さで切り、制御文字をエスケープした形) と、
ユーザーに実行を依頼することを stderr に書き、終了コード 2 を返す。

hooks.json から `python3 -E -s` で起動する。本体は _aws_guard.py にあり、このファイルは読んで呼ぶだけにする。
import されるモジュールはバイトコード (.pyc) が使われ、毎回ソースからコンパイルしなくて済むため。
"""

import sys

from _aws_guard import main

if __name__ == "__main__":
    sys.exit(main())
