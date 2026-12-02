# プラグインの動作確認

## プラグインを試す

ローカルのディレクトリを、そのセッションだけ読み込んで試す。セッション中にファイルを変更したら `/reload-plugins` で反映する。

```sh
claude --plugin-dir ~/src/github.com/tamaco489/claude-plugins/plugins/<名前>
```

- `/plugin install` では試さない (`plugin/design.md`)
- hook の振る舞いは、`tests/` の回帰テストで確かめる。Claude Code を起動しなくても、入力の JSON を標準入力に渡して確かめられる (`code/python.md` の「テスト」)
- mod の振る舞いは、`claude plugin test plugins/<名前>` で確かめる (`code/mod.md` の「テスト」)

## マニフェストの検査

`plugin.json` と `marketplace.json` を変更したら検査する。

```sh
claude plugin validate .
claude plugin validate plugins/<名前>
```

コードとドキュメントの検査は、それぞれの規約に従う。

| 変更したもの | 規約               |
| ------------ | ------------------ |
| Python       | `code/python.md`   |
| Markdown     | `docs/markdown.md` |
