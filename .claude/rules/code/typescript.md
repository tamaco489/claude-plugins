# TypeScript の書き方

このリポジトリで TypeScript を書くときの、TypeScript 固有の決まり。今、TypeScript は mod (Claude Code の hooks module) にだけある。
言語を問わない決まりと、mod の API の決まりは、次のファイルにある。**TypeScript を書くときは、このファイルと合わせて 4 つとも読む。**

| 規約                  | 中身                                                       |
| --------------------- | ---------------------------------------------------------- |
| `code/common.md`      | 分岐 (早期 return)、定数、関数と状態、構成、コメント       |
| `code/security.md`    | 外から来た値、正規表現、別の解釈器に渡す文字列、送るデータ |
| `code/performance.md` | 呼ばれる頻度、利用者が待つ経路、入力の長さ、測って確かめる |
| `code/mod.md`         | mod の API (イベント、`$`、状態、設定)                     |

> [!IMPORTANT]
> 最低限、次の 5 つは必ず守る。
>
> 1. **`any` と型アサーション (`as`、`!`) を使わない。** 中身の分からない値は `unknown` で受け、実行時の検査で絞る
> 2. **外から来た値は、`x is T` を返す関数で形を確かめてから使う。** 型は実行時に何も検査しない
> 3. **定数は中身まで変えられないようにする** (`as const`、`readonly`、`ReadonlySet`)。`const` だけでは中身を変えられる
> 4. **外から来たキーでオブジェクトを引かない。** `Map` か `Object.hasOwn` で確かめる
> 5. **文字数で切り詰めるときは、サロゲートペアを割らない**

主な出典: [TypeScript Handbook](https://www.typescriptlang.org/docs/handbook/intro.html)、[TSConfig Reference](https://www.typescriptlang.org/tsconfig/)、[Google TypeScript Style Guide](https://google.github.io/styleguide/tsguide.html)、[typescript-eslint のルール](https://typescript-eslint.io/rules/)、[MDN](https://developer.mozilla.org/)

## 型

### `any` と型アサーション

- **`any` を使わない。** 型検査そのものを無効にするため。中身の分からない値は `unknown` で受け、`typeof`、`in`、`Array.isArray`、型ガードで絞る (Python の「`Any` ではなく `object` で受ける」と同じ)
- **型アサーション (`as T`) と非 null アサーション (`x!`) を使わない。** 実行時の検査で絞る
- オブジェクトのリテラルには `as Foo` ではなく、注釈 `: Foo` か `satisfies Foo` を付ける
- 例外は `as const` だけ (値をリテラル型として固定するもの。型を偽らない)

```ts
// 良い例: in で絞る
const effort = "effort" in parsed ? parsed.effort : undefined;

// 悪い例: as で形を決めつける
const { effort } = parsed as { effort?: unknown };
```

### 外から来た値と型ガード

- 外から来た値 (`userConfig` の `options`、モデルの返答の JSON、イベントの `data?: unknown`) は、読んだところで形を確かめ、`x is T` を返す関数 (型ガード) にまとめる (Python の `TypeGuard` と同じ。`security.md` の「外から来た値」)
- **型ガードの中身は、コンパイラが正しさを確かめない。** 型ガードには、通すものと通さないものの両方のテストを置く
- エンジンの型 (Claude Code の API の型) は信じてよい。型の上で `null` にならない値に、念のための `?.` を付けない。検査するのは外から来た値だけにする

### 決まった値の集合

- **`enum` と `namespace` を使わない。** `as const` の配列と、リテラル型のユニオンにする。enum は実行時のコードを生み、JavaScript の構文から外れるため

```ts
// 決まった値の一覧。型はここから作る
const LEVELS = ["low", "medium", "high", "xhigh"] as const;
type Level = (typeof LEVELS)[number];
```

- エンジンの型にある値の部分集合は、エンジンの型で縛る (`as const satisfies readonly ModelEffort[]`)。API が版で変わったときに、型のエラーで気づける
- エンジンの型 (`ModelEffort`、`PromptOrigin["kind"]`、`PluginOptions` など) を `import type` で使い、同じ文字列を書き写さない

### `satisfies` と対応表

- **型を検査しつつ、推論された細かい型を残したいときは `satisfies` を使う。** 注釈 (`: T`) は型を広げてしまう
- 値から値を引く対応表は、キーを型にした `Record` を `satisfies` で縛る。キーの抜けや綴りの誤りを tsc が見つける

```ts
// 良い例: キーの過不足を tsc が見つけ、値の型もリテラルのまま残る
const LEVEL_COLOR = {
  low: "\x1b[1;32m",
  medium: "\x1b[1;36m",
  high: "\x1b[1;33m",
  xhigh: "\x1b[1;35m",
} as const satisfies Record<Level, string>;

// 悪い例: どのキーでも通り、色の付け忘れを見つけられない
const LEVEL_COLOR: Readonly<Record<string, string>> = { low: "\x1b[1;32m" };
```

### 変えられない形

`const` は変数を付け替えられなくするだけで、中身は変えられる。Python の `Final` に当たるのは `const` と次の組み合わせ。

| 表したいもの       | 使うもの                                                  |
| ------------------ | --------------------------------------------------------- |
| 値の組のプロパティ | `readonly` (`interface Config { readonly log: boolean }`) |
| 配列               | `readonly T[]`                                            |
| 集合               | `ReadonlySet<T>`                                          |
| 対応表             | `Readonly<Record<K, V>>` か `as const satisfies ...`      |
| 定数のオブジェクト | `as const`                                                |

- export する既定値 (`DEFAULT_CONFIG` など) も、変えられない形にする

### `interface` と `type`

- **オブジェクトの形は `interface` で、ユニオンや別名は `type` で書く**
- `$.state` の型の契約 (`PluginState`) は、宣言のマージのため `interface` でないと書けない

### 判別可能なユニオン

- 場合によって持つ項目が違う値 (「変えない」と「このレベルにする」など) は、判別用の項目を持つユニオンにする。持たない項目に意味の無い値を詰めない
- ユニオンで分岐するときは、最後に `never` へ代入して、網羅していることを tsc に確かめさせる

```ts
type Decision =
  | { readonly kind: "keep"; readonly note: string }
  | { readonly kind: "set"; readonly level: Level; readonly note: string };
```

### `null` と `undefined`

- 自分の関数が「無い」を返すときは `null` を使う
- 省略できるプロパティは `?:` にし、値を入れずに省く (`undefined` を代入しない)
- エンジンの API が `undefined` を使うところは、それに合わせる

### 関数の型

- export する関数には、戻り値の型を書く。関数の中の小さな矢印関数は、推論に任せてよい
- 戻り値の型をその場のオブジェクトの型で書かず、`interface` に名前を付ける

### import

- 型だけの import は `import type` にする。変換のときに必ず消え、実行時の import と区別できる
- 同じプラグインのファイルは相対パスで import する。ほかのプラグインのファイルは import しない (`plugin/design.md`)

## 書き方

言語を問わない書き方は `common.md` にある。ここには TypeScript で決める必要のあることだけを書く。

### 変数

- `const` を既定にし、`let` は付け替えが要るときだけ使う
- 「`try` の中で `let` に代入する」形は、値を返す関数に切り出して `const` で受ける
- モジュールの最上位に `let` を置かない。状態は `mod.md` の「状態」に従う

### 関数

- 名前の付いた関数は、関数宣言 (`function name() {}`) で書く。例外は、型の注釈が要るもの (`export const register: Register = (on, options) => {...}`)
- 関数の中に関数を作らない。最上位の関数宣言に出す
- export は名前付きにし、default export は使わない

### 中括弧

- `if` の本体が 1 行に収まるときだけ、中括弧を省いてよい (`if (!x) return null;`)
- 条件や本体が折り返して 2 行以上になるときは、中括弧を付ける

### 文字列

- 文字列の組み立ては、テンプレートリテラル (`` `${a} ${b}` ``) を使う
- テンプレートリテラルの中に、条件式や長い式を埋め込まない。先に変数に切り出す
- テンプレートリテラルに入れる値は、文字列にしてから入れる。`null` や `undefined` がそのまま文字になるのを避ける

### 定数の名前

- モジュールの最上位の定数は大文字のスネークケース (`MAX_TOKENS`)
- 関数の中の `const` と、呼ぶたびに作る値は lowerCamelCase
- `atom()` で作る状態のハンドルのように、値というより「入れ物」のものは lowerCamelCase でよい

### コメント

- ファイルの先頭に `/** */` で、そのファイルの全体を書く (`common.md` の「コメント」)。タグ (`@fileoverview` など) は付けない
- export するものには `/** */` を付ける。実装の説明は `//` で書く
- 型や引数の名前をなぞるだけの `@param` は書かない

### ファイルの中の順番

1. 先頭の `/** */`
2. import (外のモジュール → 同じプラグインのファイル。型だけの import は `import type`)
3. 定数 (定数から作る型は、その定数の直後に置く)
4. 型
5. 入出力の無い関数
6. 入口 (`register`)

## 外から来た値

`security.md` の「外から来た値」の、TypeScript での書き方。

- **外から来たキーで、オブジェクトを引かない・書かない・マージしない。** `obj[key]` は、`constructor` や `toString` などの継承したものを返す
  - キーを引くときは `Map` を使うか、`Object.hasOwn(obj, key)` で確かめる
  - `JSON.parse` の結果を、`Object.assign` やスプレッド (`{ ...parsed }`) で設定などに混ぜない。必要なキーだけを `typeof` で確かめて取り出す
- 数値は `typeof v === "number"` だけでなく、範囲と整数かどうかを確かめる (`Number.isSafeInteger(v) && v >= MIN && v <= MAX`)
- `catch (error)` の `error` は `unknown` として扱う。文字列にするときは `error instanceof Error ? error.message : String(error)` にする
- `JSON.parse` は `try` で囲み、`try` の中には `JSON.parse` だけを置く

## 文字列と文字コード

- **JavaScript の文字列は UTF-16 で数える。** `.length` と `.slice()` は、絵文字などのサロゲートペアを 2 と数え、途中で切りうる。途中で切ると、単独のサロゲートが残る
- 文字数で切り詰めるときは、サロゲートペアを割らない (`slice()` の後に `toWellFormed()` を通す、など)
- 文字数の上限を設定にするときは、何で数えるか (UTF-16 の単位) を README に書く
- 端末に出す文字列から、制御文字を除く (`/\p{Cc}/gu`)。`security.md` の「別の解釈器に渡す文字列」

## 正規表現

書き方は `security.md` の「正規表現」に従う。TypeScript 固有のことだけを書く。

- JavaScript には possessive 量指定子 (`*+`) と atomic group (`(?>...)`) が無い。「区切りがあるときだけ内側の量指定子を試す」書き方か、入力を先に短く切る
- `g` フラグの正規表現は `lastIndex` を持つ。定数にした正規表現に `g` を付けて `test()` や `exec()` を繰り返さない
- `new RegExp(...)` には、ファイルの先頭の定数から作った文字列だけを渡す

## 非同期の処理

- `async` の関数の Promise は、必ず `await` するか `return` する。投げっぱなしにしない (失敗が誰にも届かない)
- 待つ外部の呼び出しには、時間の上限を付ける (`performance.md`、`mod.md` の「性能」)

## 静的検査

TypeScript の書き方は、`scripts/check-mods.sh` の中の次の 2 つで確かめる (mod の検査の全体は `mod.md` の「検査」)。道具の版はスクリプトの先頭だけで持ち、Renovate が上げる (`github/dependencies.md`)。

| 検査 | 道具     | 設定                                                 |
| ---- | -------- | ---------------------------------------------------- |
| lint | Biome    | 直下の `biome.json`                                  |
| 整形 | prettier | 設定ファイルは置かない (既定のまま。Markdown と同じ) |

- **lint に Biome を使うのは、型の宣言が無くても同じ結果になるため。** CI では `claude-code` の型の宣言を置く公式の方法が無く、型の宣言に頼る道具 (ESLint の typescript-eslint の型を使うルール) は CI で使えない。Biome は `npx` で版を固定して動き、package.json が要らない
- 整形がずれていたら `npx prettier@<版> --write "<ファイル>"` で直す (版は `scripts/check-mods.sh` の先頭)
- VS Code で `biome.json` を開くと、「スキーマを読み込めません。信頼されていません」と警告が出ることがある。VS Code のユーザー設定の `json.schemaDownload.trustedDomains` に `https://biomejs.dev/` を `true` で足すと消える。エディタの設定なので、リポジトリには入れない (検査には影響しない)
- `biome.json` で有効にしている主なルールと、規約の対応

| 規約                                       | Biome のルール                                         |
| ------------------------------------------ | ------------------------------------------------------ |
| `else` を使わない (`common.md`)            | `style/noUselessElse`                                  |
| 入れ子を浅く (`common.md`)                 | `nursery/noExcessiveNestedBlocks` (3 段まで)           |
| 関数を小さく (`common.md`)                 | `complexity/noExcessiveCognitiveComplexity` (15 まで)  |
| マジックナンバー (`common.md`)             | `style/noMagicNumbers` (数値だけ。文字列は人が見る)    |
| 定数・変数の名前                           | `style/useNamingConvention`                            |
| `any` と `!` を使わない                    | `suspicious/noExplicitAny`、`style/noNonNullAssertion` |
| `const` を既定に                           | `style/useConst`                                       |
| 文字列からコードを作らない (`security.md`) | `security/noGlobalEval`、`nursery/noImpliedEval`       |
| Promise を投げっぱなしにしない             | `nursery/noFloatingPromises`                           |

- `biome.json` の `files.includes` で、`.claude/worktrees` を `!!` で読み飛ばす。git worktree の中の `biome.json` を、Biome が入れ子の設定と読んで止まるため
- `nursery` のルールは、Biome の版で振る舞いが変わりうる。版を上げるときに、指摘が増えていないかを確かめる
- Biome で止められないもの (型アサーション `as`、マジック文字列、`Object.assign` に外の値を混ぜる、`new RegExp` に外の値を渡す) は、レビュー (`mod-reviewer`、`code-reviewer`) で見る
- 指摘を `// biome-ignore` で黙らせるときは、理由を同じコメントに書く (`common.md` の「決まりを外すとき」)
- `tsc` で厳しさのオプションを足した検査 (`noUnusedLocals` など) は、型の宣言が置かれる手元でだけ流せる。プラグインの `tsconfig.json` に書いておき、エディタで見る
