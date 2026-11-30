# 動作確認と検査

## プラグインを試す

ローカルのディレクトリを、そのセッションだけ読み込んで試す。セッション中にファイルを変更したら `/reload-plugins` で反映する。

```sh
claude --plugin-dir ~/src/github.com/tamaco489/claude-plugins/plugins/<名前>
```

- `/plugin install` では試さない (`plugins.md`)
- hook は、PreToolUse の入力の JSON を標準入力に渡して直接実行しても確かめられる。止めるものと通すものの両方を試す

## 検査

マニフェストを検査する。

```sh
claude plugin validate .
claude plugin validate plugins/<名前>
```

Markdown を変更したら、lint と整形を通す。設定は直下の `.markdownlint-cli2.jsonc` にある。

```sh
npx markdownlint-cli2 "<ファイル>"
npx prettier --check "<ファイル>"
```
