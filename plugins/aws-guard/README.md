# aws-guard

AWS を変更する操作を、Claude が実行しないように PreToolUse の hooks で止めるプラグイン。
変更はユーザーだけが実行し、Claude には読み取りと計画 (`terraform plan` など) だけを任せる。

## 使い方

1. プラグインを導入する (導入の手順は [リポジトリの README](../../docs/README.ja.md) を参照)
2. プロジェクト固有の操作 (`just` のレシピ、スクリプト) を止めたい場合は、`.claude/aws-guard.json` を置く

止められた操作は、Claude が実行するコマンドをユーザーに伝え、実行を依頼する。

## 止めるもの・通すもの

| 対象                    | 止めるもの                                                                                         | 通すもの                                                              |
| ----------------------- | -------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------- |
| `terraform` / `tofu`    | `apply` `destroy` `import` `taint` `untaint` `force-unlock`、`state rm/mv/push/replace-provider`   | `init` `plan` `fmt` `validate` `output` `show` `state list` など      |
| `cdk` / `sam`           | `cdk deploy/destroy/bootstrap`、`sam deploy/delete/sync`                                           | `cdk diff` `cdk synth` など                                           |
| `aws` CLI               | 読み取り以外のすべて                                                                               | `describe-*` `list-*` `get-*` などの読み取り                          |
| `docker`                | `docker push`、`docker image push` (`--context` `-H` `-Dc` などのグローバルオプションの後ろも見る) | それ以外                                                              |
| AWS MCP の `run_script` | `call_boto3` の読み取り以外の操作、`operation_name` を文字列で書いていないもの、`aws_mcp` のヘルパ | `Describe*` `List*` `Get*` などの読み取り、`aws_mcp.search_functions` |
| 設定で指定したもの      | `just` のレシピ、スクリプト                                                                        | —                                                                     |

- コマンドは `;` `&&` `||` `|` `()` と改行で区切り、区切りごとに先頭のコマンドを見る
- heredoc の本文とクォートの中の文字は、コマンドとして扱わない (コミットメッセージの中の `terraform apply` などで止めないため)
  - heredoc の本文は、開始の次の行から、区切りの語だけの行 (`<<-` なら先頭のタブを許す) の手前まで。終わりの行が無いものは heredoc として扱わず、中も調べる
- 後ろのコマンドを実行するだけの前置きは、オプションとその値を読み飛ばして外す: `env` `sudo` `doas` `time` `nohup` `command` `builtin` `exec` `xargs` `nice` `timeout` (時間も読み飛ばす) `stdbuf` `caffeinate` `ionice` `setsid`、`aws-vault exec` (プロファイルも読み飛ばす)、`direnv exec` (ディレクトリも読み飛ばす)、`A=b` の代入

### 中身も調べるもの

次の中身は、コマンドとして同じように調べる。

| 書き方                                                | 例 (どれも止める)                                     |
| ----------------------------------------------------- | ----------------------------------------------------- |
| `bash` / `sh` / `zsh` の `-c` (`-lc` などを含む)      | `bash -lc 'terraform apply'`                          |
| `bash` / `sh` / `zsh` に渡す heredoc とヒアストリング | `bash <<EOF` + 本文に `terraform apply`、`sh <<< '…'` |
| バッククォートのコマンド置換                          | `` echo `aws s3 rm s3://b/x` ``                       |
| ダブルクォートの中の `$(...)`                         | `echo "$(terraform apply)"`                           |
| `eval` の引数                                         | `eval 'aws s3 rm s3://b/x'`                           |
| `find` の `-exec` `-execdir` `-ok` `-okdir`           | `find . -exec aws s3 rm s3://b/{} \;`                 |
| `bash` / `sh` / `zsh` に渡すスクリプトのファイル名    | `bash deploy.sh` (設定の `deny_scripts` にあるとき)   |

- シェルに渡さない heredoc (`cat <<EOF > notes.md`) の本文と、シングルクォートの中やバックスラッシュを付けたバッククォート (``git commit -m 'use `terraform apply`'``) は調べない
- 入れ子 (`bash -c` の中の `eval` など) は 3 段まで調べる。それより深いものは調べずに通す

### 止められないもの

文字として書かれていない中身や、上に挙げていない実行のしかたは調べない。判断できないものを一律に止めると、普段の作業まで止まるため。

- 中身が変数やコマンドの結果のもの: `eval "$CMD"`、`bash -c "$CMD"`、`` `which terraform` apply ``
- パイプやファイルでシェルに渡すもの: `echo 'terraform apply' | bash`、`cat <<EOF | sh`、`bash script.sh` の中身
- 上の表と前置きの一覧にない、ほかのコマンドを実行するツール: `watch`、`env -S '…'`、`ssh` など
- AWS の SDK を直接呼ぶプログラム: `python3 -c "import boto3; …"`、`node -e '…'` など (AWS MCP の `run_script` だけは中身を調べる)
- `docker push` と `docker image push` 以外の形でイメージを送るもの: `docker buildx build --push`、`docker compose push` など
- クォートしていない heredoc (`<<EOF`) の本文の中のコマンド置換
- 4 段以上の入れ子

## hook の構成

| ファイル                     | 役割                                                                    |
| ---------------------------- | ----------------------------------------------------------------------- |
| `hooks/block-aws-changes.py` | hook の入口。`python3 -E -s` で起動し、`_aws_guard.py` を読んで呼ぶだけ |
| `hooks/_aws_guard.py`        | 検査の本体 (上の「止めるもの・通すもの」)                               |

止めるときは、止めた操作を stderr に書き、終了コード 2 で終わる。止めた操作は、200 文字を超える分を切り、制御文字 (ESC、改行など) をエスケープし、クォートで囲んで書く。

## プロジェクトの設定

`.claude/aws-guard.json` に、プロジェクトで AWS を変更する `just` のレシピとスクリプトを書く。無ければ止めない。

```json
{
  "deny_just_recipes": ["apply", "deploy"],
  "deny_scripts": ["deploy.sh"]
}
```

| キー                | 中身                                                                          |
| ------------------- | ----------------------------------------------------------------------------- |
| `deny_just_recipes` | 止める `just` のレシピ名。`infra::apply` のようにモジュールを付けた形も止める |
| `deny_scripts`      | 止めるスクリプトのファイル名。どのディレクトリから実行しても止める            |

- 設定が JSON として壊れている、入れ子が深すぎて読めない、または辞書でないときは、`deny_just_recipes` と `deny_scripts` は効かない (設定が無いときと同じ)。`terraform apply` などの組み込みの検査は残る
- 値の形が違うときは、使える文字列だけを残す (文字列 1 つは 1 件の一覧として扱い、リストの中の文字列でない要素は無視する)

## 必要なもの

- `python3`
