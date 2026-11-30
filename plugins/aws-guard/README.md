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
| `docker`                | `docker push`                                                                                      | それ以外                                                              |
| AWS MCP の `run_script` | `call_boto3` の読み取り以外の操作、`operation_name` を文字列で書いていないもの、`aws_mcp` のヘルパ | `Describe*` `List*` `Get*` などの読み取り、`aws_mcp.search_functions` |
| 設定で指定したもの      | `just` のレシピ、スクリプト                                                                        | —                                                                     |

- コマンドは `;` `&&` `||` `|` `()` と改行で区切り、区切りごとに先頭のコマンドを見る
- heredoc の本文とクォートの中の文字は、コマンドとして扱わない (コミットメッセージの中の `terraform apply` などで止めないため)
  - heredoc の本文は、開始の次の行から、区切りの語だけの行 (`<<-` なら先頭のタブを許す) の手前まで。終わりの行が無いものは heredoc として扱わず、中も調べる
- `bash -c` / `sh -c` に渡した文字列は、中身も同じように調べる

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

## 必要なもの

- `python3`
