# 失敗時のエラーメッセージを原因と対処に合わせる (B-032)

worktree を削除するか残すかの判定は変えない。変えるのはメッセージと、作業ディレクトリがない場合の終了コードだけ。

1. `src/wtsh/workspace.py` `_resume`: branch がないときの案内を `wtsh remove <name>` にする。
2. `src/wtsh/runner.py` `run_child`: 起動に失敗して作業ディレクトリがないときは、ディレクトリがないことを示す
   `WtshError` にする (終了コード 125)。この状況は worktree 自体がないときだけで、`after` フックを実行する場所もない。
   コマンドがないときは 127 のまま。
3. `src/wtsh/workspace.py` `_prepare`: `-b` から作った名前が不正で、branch 名と異なるときは、`-n` で名前を指定するように案内する。
4. `src/wtsh/cleanup.py` `remove_worktree_and_branch`: submodule が理由で削除できないときは、`wtsh remove -f <name>` と、
   未コミットの変更が失われることを表示する。

テストは CLI を起動して終了コードと stderr を確かめ、案内した対処が実際に通ることも確かめる。
