# `exclude` と OS 別の設定

## 目的

`.worktreeinclude` は `claude --worktree` でも使うので、`node_modules` を書いたままにしたい。
一方、mac と Linux で同じディレクトリを見ている場合、wtsh では Linux ならコピーし、mac なら
コピーせずに `pnpm install` にしたい。

## 使い方

```toml
[os.darwin]
exclude = ["node_modules"]
setup = ["pnpm install"]
```

## 仕様

- `exclude`: 文字列の配列。gitignore 形式のパターン。一致するファイルはコピーしない。
  `.worktreeinclude` と `copy` の両方に効く。`node_modules` はどの階層にも一致する。
  ネストしたリポジトリとサブモジュールの中では、`/` を含まない (または `**/` で始まる)
  パターンだけが効く。
- `[os.linux]` と `[os.darwin]`: 実行中の OS の節だけを使う。書けるキーはトップレベルと同じ
  (`copy`、`exclude`、`setup`、`before`、`after`、`teardown`)。
- 合成: トップレベルの配列の後ろに、OS の節の配列を足す。置き換えはしない。
- 検査: `os` の下の未知の OS 名、節の中の未知のキー、型の誤りはエラー。使わない OS の節も
  検査する。
- 除外したディレクトリは、空のディレクトリとしても作らない。そのため `exclude` を指定した
  場合は、ディレクトリをコピーするファイルの親としてだけ作る (ほかの空ディレクトリも作らない)。

## 実装の方針

- 合成は `load_config` で行い、呼び出し側は変えない。
- 一致の判定は git に任せる (`git ls-files -o -i --exclude=<pattern>`)。独自の照合は書かない。
- README と `docs/attack-surface.md` の設定の説明を更新する。

## 対象外

- `claude --worktree` の動き。`exclude` は wtsh だけに効くので、mac でも `.worktreeinclude` の
  とおりに `node_modules` がコピーされる。
- 別の OS で作った worktree を再開したときの入れ直し (`setup` は作成時だけ動く)。
- コピー元の `node_modules` がどの OS 用かの判定。
- 古い wtsh との互換。`exclude` や `os` を書くと、未知のキーでエラーになる。

## 検討した案

| 案 | 長所と短所 |
|---|---|
| `setup` の分岐だけ | 実装が不要。ただし `.worktreeinclude` から `node_modules` を外す必要がある |
| `.worktreeinclude` の on/off | 単純。ただし `.env` などもコピーされなくなる |
| `.worktreeinclude` に条件構文 | gitignore 形式でなくなり、git に渡せない |
| `exclude` と OS 別の節 (採用) | 実装は増えるが、`.worktreeinclude` を変えずに必要なものだけ外せる |
