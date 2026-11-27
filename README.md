# 公開手順
QNAPで export.py を実行し data/reports.csv と data/meta.json を生成。GitHubの新規公開リポジトリに index.html と data/ の2ファイルだけを配置し Settings → Pages → Deploy from a branch → main / root を選択。export.py は公開不要。初期CSVはヘッダーのみ。公式URLの許可ドメイン外がある場合は出力を中止する。ページ数未集計は空欄。取得済みレコードのみ対象。CSVは原文を保存するため表計算ソフトでは文字列として読み込むこと。
