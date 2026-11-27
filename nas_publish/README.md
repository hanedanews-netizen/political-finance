# 公開データをGitHub Pagesへ更新する

このフォルダは、政治資金DBから公開用CSVを生成し、GitHub Pagesへ反映するプログラムです。**GitHubにファイルを配置・更新しただけではNAS上で動作しません。実行環境への導入と専用の認証設定が必要です。**

この公開版には、個別のNASの接続先、ユーザー名、保存場所、稼働中のコンテナ名を含めていません。導入時に実際の環境に合わせて設定します。

## 動作

- 起動直後、その後は既定で1時間ごとにDBから公開データを生成します。
- NASから抽出する対象は **2025年分（令和7年分）・47都道府県／総務省のうち、DBで取得済みになっている報告書**です。ほかの都道府県で取得済みデータが増えた場合も、次の更新で公開対象へ加わります。
- 届出先は `authorities.json` の48件と各公式ドメインで検証します。未登録の届出先・公式以外のリンクでは送信を停止します。未集計のページ数は空欄にします。
- 更新するファイルは `data/reports.csv` と `data/meta.json` の2つです。一度のコミットで反映し、既存画面や他のファイルを保持します。
- CSVが同じなら、更新日時だけのコミットを作りません。旧形式のメタデータは一度整備します。
- 年分、地域、公式HTTPSリンク、ページ数、件数、SHA-256を検査します。公開済みURLが統合後のCSVから消える場合は自動更新を停止します。
- 他のGitHub更新と競合した場合は強制上書きをせず、次回に読み直します。
- GitHubへの反映後、公開サイトのCSVとメタデータを実際に送信したデータのSHA-256で照合します。
- 処理にGPTやOpenAI APIは使いません。

PDF本体、SQLite DB、OCR全文、金額、0円候補、認証情報を公開データへ含めません。このプログラムは収集設定を変更せず、PDF収集を新しく開始することもありません。

## 公式掲載一覧から先に追加したリンクの保持

公開サイトには、NASのダウンロードに先行して公式掲載一覧で確認したPDFリンクを追加できます。そのため、公開サイトの掲載件数とNASの取得済み件数は一致しない場合があります。ページ数が未集計でも公式PDFのリンクは利用できます。

公式一覧を使用する場合は、リポジトリに次の2ファイルを一組で配置します。

- `data/official_index.csv`：通常の `reports.csv` と同じ6列・2025年分・登録済みの公式URLのみ。
- `data/official_index.meta.json`：通常の `meta.json` と同じ厳密な項目、CSVのSHA-256、件数、届出先別件数。

公開ジョブは公開CSVと同じコミットからこれらを読み、内容を検査してNASのデータと統合します。同じPDFがNASにも入った場合はNASの値を優先します。ページ数が空欄の場合は、公式一覧または現在の公開CSVにある既知のページ数を保持します。同じURLの届出先・年分が矛盾した場合は停止します。

補助ファイルが両方とも404の場合は、従来どおりNASの抽出結果だけで更新します。片方だけない、内容が壊れている、通信が失敗した場合は停止します。補助ファイルに登録していない既存PDFがNASの抽出結果から消えた場合も停止し、任意の過去データを黙って残すことはありません。

**書き換えるファイルは引き続き `data/reports.csv` と `data/meta.json` の2つだけです。** 補助ファイルは読み取り専用で使用します。この対応をNASで使うには、実行プログラムも最新版へ更新する必要があります。

## 実行環境の設定

Python 3.12以上とSQLiteを利用できる、ローカルに存在するDockerイメージを指定します。QNAPの場合はContainer StationのDockerを自動検出します。インストーラー自身は新しいイメージをビルドしません。

| 環境変数 | 設定内容 |
|---|---|
| `FINANCE_ARCHIVE_ROOT` | アーカイブの実際のルート。絶対パス・必須 |
| `FINANCE_PUBLISH_IMAGE` | 使用する既存のPythonイメージ名。必須 |
| `FINANCE_EXPORT_DIR` | ZIP出力先の既存ディレクトリ。絶対パス・`--export-only` のとき必須 |
| `FINANCE_PUBLISH_APP` | この公開ジョブの配置先。絶対パス。省略時はユーザーの標準ローカルデータ領域 |
| `FINANCE_PUBLISH_CONTAINER` | この公開ジョブ専用のコンテナ名。省略時は `public-data-publisher` |

アーカイブのルートには `database/archive_catalog.sqlite3` と `database/finance_page_count.sqlite3` が必要です。接続は `mode=ro` と `query_only=ON` を使い、稼働中のWALを読みます。既存システムのDB構造に合わせたプログラムであり、任意のDBへそのまま適用するものではありません。

以下のパスとイメージ名は説明用です。実際の設定値に置き換えて、**NASのシェル**で実行してください。

```sh
export FINANCE_ARCHIVE_ROOT='/absolute/path/to/archive'
export FINANCE_PUBLISH_IMAGE='your-python-image:tag'
export FINANCE_EXPORT_DIR='/absolute/path/to/export'
```

公開版の新しい既定値は、個別環境で使っていた設定を引き継ぎません。旧ジョブを更新する際は、その配置先・コンテナ名を確認して明示的に設定し、既存設定と認証ファイルの配置を合わせてください。旧ジョブと新ジョブを二重起動しないよう、導入対象を確認します。

## 一度だけ公開用ZIPを作成する

トークン不要のモードです。インストーラーを利用する端末へ保存し、上の環境変数を設定して実行します。

```sh
sh install_public_publish.sh --export-only
```

`FINANCE_EXPORT_DIR` で指定した場所に、`finance_public_all_2025.zip` と件数・検証結果のJSONが生成されます。ZIPに含まれるのは `data/reports.csv` と `data/meta.json` だけです。

**このモードはNASからのファイル生成までです。GitHubへの反映や自動公開ジョブの導入・起動は行いません。** 公開済みデータへ追加する際は、公式掲載一覧の補助データも考慮して更新してください。

## 自動公開の導入

専用のGitHub fine-grained personal access tokenを用意します。

作成画面: https://github.com/settings/personal-access-tokens/new

対象リポジトリは `hanedanews-netizen/political-finance` のみに限定し、Repository permissions の Contents を Read and write にします。有効期限を設定し、失効時は交換してください。

設定後、対話端末で実行します。

```sh
sh install_public_publish.sh
```

初回はNASの非表示入力欄にトークンを入力します。チャット、公開リポジトリ、設定JSONへ貼り付ける必要はありません。認証ファイルは所有者のみが読める権限で保存し、コンテナには読み取り専用で渡します。ChatGPTのGitHubプラグインの認証は、このジョブへ自動で引き継がれません。

インストーラーは配布ファイルをSHA-256で検証し、DBからのCSV生成を事前に検査します。再導入時は指定した公開ジョブの管理ラベルを確認し、対象の旧コンテナだけをバックアップ名へ変更します。収集・OCR・管理画面のコンテナを変更する処理はありません。

## 状態の確認

導入時に指定したコンテナ名でDockerログを確認します。詳細な進行状況は設定ファイルの `status_file` に記録します。

| 表示 | 意味 |
|---|---|
| `state=exporting` | 最新DBから公開CSVを生成中 |
| `state=repository_updated` | GitHub上のCSVとメタデータを更新した |
| `state=unchanged` | GitHub上の公開CSVに変更がない |
| `publication_state=awaiting_pages` | 公開サイトへの反映確認待ち。最大5分確認し、次回も再確認 |
| `publication_state=published` | 公開サイトのCSV・メタデータと送信対象のSHA-256を照合済み |
| `state=error` | `code` と `message` に停止理由がある |

コンテナの起動、GitHubへの反映、公開サイトでの確認は別の状態です。起動メッセージだけで公開完了とは判断しません。書き込み権限不足や保護ブランチは送信時にエラーとなり、強制上書きは行いません。

確認間隔は設定JSONの `interval_seconds` で300～86400秒に変更できます。変更後は対象の公開ジョブを再起動してください。認証の交換も公開ジョブを停止してから実施します。

## 開発・検証

```sh
python -m unittest discover -s nas_publish/tests -q
python nas_publish/build_installer.py
sh -n nas_publish/install_public_publish.sh
```

検証には年分・地域の除外、公式URL、メタデータ・ハッシュ照合、公開済みURLの欠落防止、公式掲載一覧との統合、ページ数保持、同一コミットからの読み取り、更新競合、認証情報のログへの混入防止、DBの非変更、公開サイトの整合性を含めています。

参考:

- https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens
- https://docs.github.com/en/pages/getting-started-with-github-pages/configuring-a-publishing-source-for-your-github-pages-site
