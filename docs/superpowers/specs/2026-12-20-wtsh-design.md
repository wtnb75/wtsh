# wtsh 設計書

## 目的

AI エージェントを、隔離した作業場所 (git worktree) で動かす。`claude --worktree` のような機能を持たないエージェントでも、任意のコマンドを `wtsh run -- <cmd>` で包めば同じように使える。終了後の後片付けも `wtsh` が行う。

## 目標と対象外

目標:

- worktree の作成、準備、コマンド実行、後片付けを 1 コマンドで行う
- 作業 (未コミットの変更、コミット) を黙って失わない (例外は「既知の制約」)
- 複数のエージェントを同時に動かせる
- 残した worktree や branch に戻れる

対象外:

- サンドボックス。worktree の外の読み書きは防がない
- Windows (対象は Linux と macOS)
- branch のマージ、push、PR 作成

## 実装方法の比較

| 候補 | 利点 | 欠点 |
|---|---|---|
| Python (uv) | 速く書けて、テストも書きやすい | 使う側に uv か Python が必要 |
| Go | 単一バイナリで配れる | 記述が少し多い |
| シェルスクリプト | ビルド不要 | 設定の解析、状態管理、テストがつらい |

**Python を採用。** 最初は手早く作りたい、`uv tool install` で入れたい、という判断。

## コマンド

### `wtsh run [オプション] -- <cmd> [args...]`

| オプション | 動作 |
|---|---|
| なし | 現在の HEAD から、自動の名前で新規作成 |
| `-n <名前>` | `wtsh/<名前>` を新規作成。同じ名前があれば再開 |
| `--from <ref>` | 新規作成の起点を指定 |
| `-b <branch>` | 既存 branch の worktree を作成。branch がなければ作成 (wtsh が作ったものとして扱う) |
| `-w <path>` | 同じリポジトリの既存 worktree で実行するだけ |

- `-w` は他のオプションと併用できない
- `-n` と `-b` は併用できる。`-b` だけの場合の名前は、branch 名の使えない文字を `-` に置き換えたもの (`feature/x` → `feature-x`)。同じ指定で再開できる。その名前が別の branch の記録なら、エラーにして `-n` を案内する
- `--from` は、既存の branch や名前を指定した場合は併用できない (エラー)
- 再開時に、記録と違う `-b` を指定した場合はエラー
- `-b` の branch が別の worktree で checkout 済みならエラー。`wtsh` の管理下なら `-n <名前>`、それ以外は `-w <path>` を案内する
- 名前に使える文字は英数字と `.` `_` `-`。自動の名前は `YYYYMMDD-HHMMSS-xxxx` (xxxx は乱数)
- 新規作成で `wtsh/<名前>` が記録なしに存在する場合はエラー

### `wtsh list`

管理下の名前を一覧する。列は名前、branch、状態、パス。状態は次のいずれか。

- `running`: コマンドが実行中
- `dirty`: 未コミットの変更がある
- `committed`: コミットがあり、変更はない
- `clean`: 変更もコミットもない
- `branch-only`: worktree は削除済みで、branch が残っている
- `missing`: 記録した branch や worktree が見つからない

### `wtsh remove <名前>... [-f] [-D]`

- worktree を削除する。コミットのある branch は残す
- 未コミットの変更があれば y/n を聞く。`-f` は聞かずに削除する。端末がなく `-f` もなければ、削除せずにエラー
- `-D` は、`wtsh` が作った branch をコミットがあっても削除する。`-b` で指定した既存の branch は削除しない
- 実行中のものは削除しない (`-f` でも同じ)
- worktree で作ったコミットのうち失われるもの (定義は「終了時の後片付け」を参照) がある worktree は、`-f` がなければ削除しない (コミットの hash を表示する)
- `branch-only` と `missing` は、記録を削除する (branch は `-D` のときだけ削除)

## 作成と準備

- worktree の場所: `<メイン worktree のルート>/.wtsh/<名前>/`。サブディレクトリや別の worktree から実行しても同じ
- `.git/info/exclude` に `/.wtsh/` がなければ追加する (`.gitignore` は変更しない)
- `.wtsh/` はコピーの対象にしない
- 設定: コマンドを実行した worktree のルートにある `.wtsh.toml`

```toml
copy  = [".env", ".env.local"]     # paths or globs, relative to the repo root
setup = ["pnpm install"]           # run with `sh -c`, in order
```

- `.worktreeinclude` があれば、そのパターン (gitignore 形式) に一致し、かつ git に無視されているファイルもコピーする
- コピー元はコマンドを実行した worktree。リポジトリの外を指すパスは拒否する。存在するファイルは上書きしない
- コピーと準備は、worktree を新しく作ったとき (`branch-only` からの再開を含む) だけ行う
- 準備コマンドは新しい worktree のルートで実行し、下の `WTSH_*` 環境変数を渡す
- コピーや準備が失敗 (中断を含む) した場合は、今回作った worktree と branch を削除してエラー終了する。以前からある branch は残す
- 準備中の名前への `run` は、待っていることを表示して準備の終了を上限なしで待ち (Ctrl-C で中断できる)、最初から判定し直す。準備中かどうかは名前ごとの準備用ロックで区別し、待つ間は repo の排他を持たない。後片付け中や削除中の名前への `run`、および `-w` は、待たずに busy のエラーにする。待っていた準備が終わらなかった場合(強制終了や、取り消しの失敗で worktree が残った場合) は、コマンドを実行せずにエラーにする

## コマンドの実行

- 開始ディレクトリ: 呼び出し元の worktree ルートから見た相対位置と同じ場所。新しい worktree になければそのルート
- 環境変数: `WTSH_NAME`、`WTSH_PATH` (worktree)、`WTSH_ROOT` (呼び出し元の worktree)、`WTSH_BRANCH`。`-w` で管理外の worktree を使う場合、`WTSH_NAME` は設定しない
- 端末の入出力はそのまま子プロセスに渡す
- 子プロセスの起動前に端末の設定 (termios) を保存し、終了後に戻す (エージェントが raw モードのまま落ちても y/n に答えられるように)
- SIGINT は子プロセスに任せ、`wtsh` は終了を待つ。SIGTERM と SIGHUP は子プロセスに転送し、終了後は質問せずに後片付けする (未コミットがあれば残す)
- 準備コマンドは `wtsh` とは別のプロセスグループで実行し、端末のフォアグラウンドを渡す (端末から読めるようにするため。終了後は `wtsh` に戻す)。そのため Ctrl-C は準備コマンドのグループに届く。準備コマンドが SIGINT で死ぬか、終了コード 130 で終わった場合は中断として扱い、130 で終了する。端末を渡しているときは、準備コマンドの停止 (Ctrl-Z) を検知してすぐ SIGCONT をグループに送り、再開させる。`less` のように後から自分を停止するプログラムのために、停止の後しばらく (2 秒) は SIGCONT を送り直す
- 準備を中断する (SIGINT / SIGTERM / SIGHUP) ときは、グループ全体 (孫プロセスを含む) に SIGTERM を送り、3 秒たっても残っていれば SIGKILL を送る。この猶予時間は設定できない
- `wtsh` 自体が強制終了された場合は何も消さない
- 終了コード: 子プロセスの値。シグナル終了は 128+番号。コマンドが見つからなければ 127。`wtsh` 自身のエラーは 125

## 終了時の後片付け

`-w` では行わない。同じ worktree で別の `run` が実行中なら行わない (最後に終了した `run` が行う。最後が `-w` なら残る)。

上から順に判定する。

1. **失われるコミットがある** → worktree を残し、コミットの hash を示して警告する。失われるコミットとは、HEAD の reflog で `commit` (merge や cherry-pick の conflict 解決後の `git commit` を含む)、`cherry-pick`、`revert`、`merge`、`am`、`pull` で作られ (amend と rebase は対象外。`pull --rebase` の rebase も同じ)、どの branch・tag・remote からも届かず (`git rev-list <hash> --not --branches --tags --remotes` に出力がある)、どの branch の reflog にも作成が記録されていないもの (branch の reflog に同じ hash と同じ subject の行がある。fast-forward の行は数えない)。rebase の途中で手で `git commit` したコミット (conflict の解決を含む) も同じ基準で数える。現在 detached の HEAD 自身がどの branch にもない場合も同じ扱い。コミットを branch などから届くようにすれば、次の終了時に削除できる
2. **未コミットの変更、または rebase / merge などの途中** → y/n (既定は n)
   - 質問は stderr に出し、stdin から読む。どちらかが端末でない場合、EOF、Ctrl-C の場合は残す
   - y なら worktree を削除し、branch は下の 3 のルールで扱う (コミットは残る)
3. **変更なし** → worktree を削除。branch は、`wtsh` が作ったもので、起点より先のコミットがなければ削除。それ以外は残す

- 「未コミットの変更」は `git status --porcelain --untracked-files=all` の出力があること
- 「起点より先のコミットがない」は、branch の先端が起点コミットの祖先であること
- 再開した場合も、起点は branch を作った時点のもの
- 削除に失敗した場合 (submodule、lock など) は残して理由を表示する。ディレクトリを直接消すことはしない
- 残した場合は、パス、branch、再開するコマンドを表示する

## 状態の記録と branch の追跡

- 記録先: `<git-common-dir>/wtsh/`。名前、worktree、branch、起点コミット、`wtsh` が作った branch かどうか
- branch 名ではなく worktree を基準に追跡する。`git worktree move` の後も追跡できるようにする
- `git branch -m/-M` による改名: 記録した branch がなく、現在の branch の reflog に改名の記録があれば、改名後の branch を同じものとして扱う
- `git switch` で別の branch に移った場合: 移った先は消さない。記録した branch には 3 のルールを適用する
- worktree を削除して branch を残すときは、最後の branch 名を記録する
- worktree の削除後に改名された branch は追跡しない。`-n` での再開はエラーにして、`-b` を案内する
- `wtsh` を使わずに worktree を消した場合も、branch があれば `-n` で再開できる
- 実行中の判定はファイルロック (`flock`) で行い、異常終了しても残らないようにする。同時実行で記録が壊れないよう、作成と削除も排他する。2 つの `run` が同時に終了する場合に備え、排他ロックを取った後で worktree と記録がまだあるか確認する

## 構成

- `src/wtsh/` に置き、`pyproject.toml` の `[project.scripts]` で `wtsh` を提供する
- Python 3.11 以上 (`tomllib`)。実行時の依存ライブラリはなし
- git は `subprocess` で呼び出す
- 開発: `pytest`、`pytest-cov`、`ruff`、`Taskfile.yml`
- テストは一時ディレクトリに本物の git リポジトリを作って行う
- ソースのコメントとログ、CLI のメッセージは英語

## 既知の制約

- `.gitignore` 対象のファイルは、後片付けで確認なしに消える
- worktree がリポジトリ内にあるため、元の作業ツリーで検索やテストをすると `.wtsh/` の中まで拾うことがある。親ディレクトリの設定を探すツールは、元のリポジトリの設定を読むことがある
- 元の作業ツリーでの `git clean -ff` に `-x` を付けると `.wtsh/` の worktree も消える
- `.gitignore` にないファイルをコピーすると、未コミットの変更とみなされ、毎回 y/n を聞かれる
- 管理下の worktree で `-w` の `run` が最後に終了した場合、変更がなくても worktree は残る
- 失われるコミットの検出は、reflog の `commit` (`commit (amend)` を除く)、`cherry-pick`、`revert`、`merge`、`am`、`pull` の行だけを見る。amend や rebase (`pull --rebase` を含む) 自身が作ったコミット (途中で手で `git commit` したものは含まない) と、この一覧にない操作で作ったコミットは検出しない (終了時に HEAD が detached のままで、どの branch にもなければ検出する)
- rebase の途中で手で `git commit` したコミットが後で破棄され、どの ref からも届かず、branch の reflog にも記録がないと、worktree は残る (コミットを失うよりよいので許容する)
- `.wtsh.toml` の `setup` はそのまま実行される。信頼できないリポジトリでは使わない

## Claude が決めた点 (要確認)

会話で話していない、または細部を補った点。

- 終了コード 125 / 127、シグナルの扱い、`WTSH_*` の環境変数
- `list` の 6 つの状態、`remove` の `-f` と `-D`
- y/n の既定は n。y で削除しても、コミットのある branch は残す
- 名前に使える文字、自動の名前の形式、`-b` だけの場合の名前
- 開始ディレクトリは呼び出し元と同じ相対位置
- Python 3.11 以上、Windows は対象外

## 実装者に任せる範囲

モジュール分割、記録ファイルの形式、表示の体裁、エラーメッセージの文言。
