# Markdown の検査

Markdown を変更したら、lint と整形を通す。設定は直下の `.markdownlint-cli2.jsonc` にある。

```sh
npx markdownlint-cli2 "<ファイル>"
npx prettier --check "<ファイル>"
```

- 整形がずれていたら `npx prettier --write "<ファイル>"` で直す。表の列の幅は手で揃えず、prettier に任せる
- `plugins/gh-flow/templates/claude-md-section.md` は lint の対象外 (CLAUDE.md に追記する節のため、先頭が `#` の見出しにならない)
