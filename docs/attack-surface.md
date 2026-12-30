# セキュリティの前提 (攻撃面のメモ)

`wtsh` は、使い捨ての git worktree の中でコマンドを動かす、ローカルの CLI である。ネットワークの入出力は持たない。
このメモは、`full-review` と `impl` のセキュリティ確認が読む前提である。コードと食い違ったら、コードに合わせて直す。

## 入口 (外から値が入る場所)

- コマンドライン引数
  - `run`: `-n NAME`、`--from REF`、`-b BRANCH`、`-w PATH`、`-- CMD ARG ...` (省略できる)。
  - `list`: `--format`。 `remove`: `NAME ...`、`-f`、`-D`。
  - `NAME` は `validate_name` で検証する。`-b BRANCH` と `--from REF` は wtsh では形を検証せず、git に渡す。
  - `-- CMD ARG ...` はそのまま子プロセスとして実行する (シェルを通さない)。`CMD` がないときは `$SHELL` (未設定か空なら `/bin/sh`) を起動する。
- リポジトリの設定ファイル
  - `.wtsh.toml` の `copy` (glob の配列)、`setup`、`before`、`after`、`teardown` (どれもシェルのコマンドの配列)。読む場所は、実行した場所の worktree のトップ (`repo.toplevel`)。
  - `.wtsh.toml` の `exclude` (gitignore 形式のパターンの配列。`git ls-files` に `--exclude=` として渡し、一致したファイルはコピーしない) と、`[os.linux]`、`[os.darwin]` の節 (同じキーを持ち、その OS でトップレベルに足す)。
  - `.worktreeinclude`: `copy` に加えてコピーするファイルのパターン (git の ignore の書式)。
  - `setup`、`before`、`after`、`teardown` は `sh -c` で実行する。つまり、`.wtsh.toml` を書ける人は、wtsh を動かす人の権限で任意のコマンドを実行できる。`before` と `after` は `-w` を除く `run` で (`-w` では `.wtsh.toml` を読まず、フックも後片付けもしない)、`teardown` は `run` の後片付けと `wtsh remove` で worktree を削除する直前に実行する。`wtsh remove` の `teardown` は、`remove` を実行した場所の `.wtsh.toml` を読む。
- 環境変数
  - `WTSH_LOG_LEVEL`。`GIT_*` (git の呼び出しと子プロセスへ渡す前に、リポジトリ固有のものは取り除く)。`WTSH_*` (子プロセスに渡す前に取り除く)。`SHELL` (`CMD` を省略したときに実行する)。
- git の出力 (`worktree list`、`rev-parse`、`reflog`、`for-each-ref` など)。ブランチ名やパスに任意の文字が入りうる。
- `.git/wtsh/` の中のファイル: 記録の JSON (`records/<name>.json`)、ロックファイル (`locks/`)、`repo.lock`。worktree の管理ディレクトリの目印 (`wtsh-name`)。
- シグナル (SIGINT、SIGQUIT、SIGTERM、SIGHUP)、端末の入力 (確認のプロンプトの `y`)。
- 作業ツリーのファイルの内容 (コピーの対象)。

## 信頼の境界

- 信頼するもの: wtsh を動かす人本人、その人のシェルと環境、`git` の実行ファイル、動かした場所のリポジトリの `.git`。
- 信頼しないもの (内容を検証する): `NAME`、`-b`、`--from`、`copy` のパターン、コピー元のファイルの種類 (シンボリックリンクなど)。
- 信頼の境界をまたぐ操作:
  - 別の人や別のブランチが書いた `.wtsh.toml` を持つリポジトリで `wtsh run` や `wtsh remove` を動かす操作。`setup` などのコマンドが実行されるので、そのリポジトリのコードを動かすのと同じ信頼が要る。wtsh はこれを防がない。
  - `copy` で、リポジトリの外のファイルを worktree にコピーさせたり、worktree の外に書かせたりする操作。
  - `.git/wtsh/` を他のユーザーが書ける状態にすること。

## 既存の防御

- 名前: `validate_name` が、文字を `A-Za-z0-9._-` に限り、先頭の `-` を拒み、`git check-ref-format --branch wtsh/<name>` で確かめる。大文字小文字だけが違う名前は、記録と branch の両方で拒む。
- `copy` のパターン: 空、絶対パス、`..` を含むもの、`**` を要素の一部に含むものを拒む。
- worktree の置き場所: メイン worktree の `.wtsh` が git の追跡するシンボリックリンクなら、`run` は何も作らずに失敗する (リポジトリがリンク先を決めて、外に worktree を作らせない)。利用者が置いた追跡していないシンボリックリンクは許す。`.wtsh/<name>` が追跡されたシンボリックリンクの場合も、同じ規則で、新規作成と再開の前に失敗する。
- コピー: コピー元とコピー先の親ディレクトリが、それぞれリポジトリの中に解決されることを確かめる。`.git` と `.wtsh` はコピーしない。シンボリックリンクはたどらない (`follow_symlinks=False`)。ディレクトリのシンボリックリンクは再帰しない。既にあるファイルは上書きしない。macOS ではシンボリックリンク以外を `clonefile` で複製し、できないときは `copy2` を使う。Linux では通常のファイルだけを `FICLONE` で複製する (それ以外はクローンのために開かない)。コピー先は `O_EXCL` と mode `0600` で作り (元の mode にするまで他のユーザーに読ませない)、ioctl が失敗または中断したら削除する。失敗したときは `copy2` を使う。`copy2` の経路でも、通常ファイルのコピー先は `O_EXCL` と mode `0600` で先に作り、umask で書き込みの権限が落とされていても書けるよう `fchmod` で `0600` にしてからコピーし、失敗したら自分が作ったコピー先を消す。シンボリックリンクと特殊ファイルは先に作らない。mode、更新時刻、xattr は `copystat` でコピーする。macOS では、中身がすべてコピー対象のディレクトリを 1 回の `clonefile` で複製する。呼ぶ前に中身を走査し、コピー先にある、`.git`、`.wtsh`、`exclude` の対象、コピー対象でないファイルやシンボリックリンク、特殊ファイル、マウントポイント、フラグ (uchg、uappnd) の付いたディレクトリがあれば複製しない (コピー対象のシンボリックリンクは、リンクのまま複製される)。親ディレクトリの検査はクローンの前にも行う。クローンしたディレクトリのうち、元に `u+rwx` がないものには付ける (元は変えない)。後片付けで削除できるようにするためである。走査とクローンの間にコピー元が書き換わることは想定しない。
- git の呼び出し: 引数のリストで渡し、シェルを通さない。`LC_ALL=C` にする。`GIT_DIR` などリポジトリ固有の環境変数 (`git rev-parse --local-env-vars` の一覧。`GIT_CONFIG_PARAMETERS` と `GIT_CONFIG_COUNT` を除く) を取り除く。
- 子プロセスの環境: `WTSH_*` (`WTSH_LOG_LEVEL` を除く) と同じ `GIT_*` を取り除き、`WTSH_NAME`、`WTSH_PATH`、`WTSH_ROOT`、`WTSH_BRANCH` を足す (`after` には `WTSH_EXIT_CODE` も足す)。
- 排他と一貫性: リポジトリ全体の mutex (`repo.lock`) と、worktree ごとの `flock` (セッションのロック、setup のロック)。記録の保存は一時ファイルに書いてから `os.replace` する。
- 後片付けでの作業の保護: 未コミットの変更、進行中の rebase や merge、worktree で作ったどの branch・tag・remote にもないコミット (commit、cherry-pick、revert、merge、am、pull で作ったもの。conflict を解決した `git commit` を含む。作成が branch の reflog に記録されているもの (branch 上で作った後に amend や reset したもの) は対象外。rebase の途中で手で commit したものは対象。amend や rebase などほかの操作で作ったコミットは検出しない。終了時に HEAD が detached で、どの branch にもなければ検出する) があれば、worktree を消さない (確認するか、残す)。branch は wtsh が作ったものだけを、何も失わないときだけ消す。
- 設定の検査: `.wtsh.toml` の未知のキーと型の誤りを拒む。
- 子プロセスと setup などのコマンド: setup、before、after、teardown は独立したプロセスグループで動かし、中断時はグループ全体を止める。端末を渡しているときに停止 (SIGTSTP、SIGSTOP) した場合は、SIGCONT をグループに送って再開させる (停止の後 2 秒は送り直す)。before、after、teardown の失敗は警告にとどめ、コマンドの終了コードを変えない。teardown は repo の mutex を持たずに実行する (その中から wtsh を呼んでも止まらない)。SIGTERM と SIGHUP は子に転送する。SIGINT と SIGQUIT は、wtsh が端末のフォアグラウンドでないときだけ転送する (フォアグラウンドなら端末が子にも届ける)。
- CI: `permissions: contents: read`。`pull_request_target` は使わない。シークレットは使わない。

## 守るもの

- ユーザーの作業 (未コミットの変更、branch にないコミット)。誤って消さないこと。
- worktree の外のファイル (リポジトリの外、`.git`)。コピーや削除が外に出ないこと。
- 他の worktree や、同時に動いている別の `wtsh` の実行。ロックと mutex で壊さないこと。
- ユーザーの環境の整合 (端末の状態、ユーザーの `git -c` の設定)。

## 対象外

- 悪意のある `.wtsh.toml` や `setup`、`before`、`after`、`teardown` のコマンドからの防御 (書き手を信頼する前提)。
- 悪意のあるローカルユーザーが `.git` の中を書き換える攻撃。
- 悪意のある `git` の実行ファイルや、その設定 (hook、`core.fsmonitor` など) の影響。
- ネットワーク経由の攻撃 (wtsh はネットワークを使わない)。
- Windows (`fcntl.flock` に頼る)。
- 子より長く生きる孫プロセスがロックを持つ間の後片付けの削除 (B-017 で対応しないと決めた。B-009 の既知の制約)。
