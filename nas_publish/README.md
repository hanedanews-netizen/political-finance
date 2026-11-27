# QNAPから公開データを自動更新する

このフォルダは、QNAPの政治資金DBから公開用CSVを生成し、GitHub Pagesへ反映する追加プログラムです。**リポジトリにファイルがあるだけでは動作しません。QNAPへの導入と専用の認証設定が一度必要です。**

## 動作

- 起動直後、その後は1時間ごとにDBから公開データを生成します。
- 対象は **2025年分（令和7年分）・47都道府県／総務省のうち、DBで取得済みになっている報告書**です。東京都・神奈川県・総務省に加え、今後ほかの都道府県で取得済みデータが増えた場合も、次の更新で自動的に公開対象へ加わります。
- 届出先は `authorities.json` の48件と各公式ドメインで検証します。未登録の届出先・公式以外のPDFリンクは送信を停止します。ページ数をまだ集計していない報告書は空欄で公開します。
- 更新するファイルは `data/reports.csv` と `data/meta.json` の2つです。一度のコミットで反映し、既存の画面や他のファイルを保持します。
- CSVが同じなら更新コミットを作りません。旧形式のメタデータだけは一度整備します。
- 年分、対象地域、公式HTTPSリンク、ページ数、件数、SHA-256を検査します。既に公開しているPDF URLが消える場合は自動更新を停止します。
- 他の更新と競合した場合は上書きを強制せず、次回に読み直します。
- GitHubへの反映後、公開サイトのCSVとメタデータの整合性を確認します。
- 処理にGPTやOpenAI APIは使いません。

PDF本体、SQLite DB、OCR全文、金額、0円候補、認証情報は公開対象に含めません。この処理は、既に取得した報告書の公開対象を自動的に増やします。都道府県別の収集設定を変更しないため、未指示の都道府県のPDF収集を勝手に開始することはありません。

公開CSVとメタデータの届出先一覧・件数は、その時点で実際に含まれるデータから生成します。既存の東京都・神奈川県のみの公開データを引き継ぎ、総務省などのデータを追加します。公開済みのPDFが新しいCSVから欠落する場合は、自動更新を止めて確認対象にします。

## 一度だけ公開用ZIPを作成する（トークン不要）

総務省や追加された都道府県を含む、最新の取得済み2025年分を取り出すモードです。公開用CSVとメタデータの2ファイルだけをZIPにします。PDF本体・OCR・DB・認証情報は含みません。

Windowsの **PowerShell** に貼り付けます。NASのシェルにPowerShellのコードを貼り付けないでください。

```powershell
& {
    $financePublishFile = 'D:\makan\Downloads\install_public_publish.sh'
    Invoke-WebRequest -UseBasicParsing `
        -Uri 'https://raw.githubusercontent.com/hanedanews-netizen/political-finance/main/nas_publish/install_public_publish.sh' `
        -OutFile $financePublishFile -ErrorAction Stop
    scp "$financePublishFile" 'makana@192.168.1.24:install_public_publish.sh'
    if ($LASTEXITCODE -ne 0) { throw 'NASへの転送に失敗しました。' }
    ssh makana@192.168.1.24 'sh ~/install_public_publish.sh --export-only'
    if ($LASTEXITCODE -ne 0) { throw '公開用ZIPの生成が完了していません。' }
}
```

すでにNASへこのインストーラーを転送済みであれば、QNAPのシェルで次を実行できます。

```sh
sh ~/install_public_publish.sh --export-only
```

生成されるファイル:

- `/share/NASDevelopment/_reports/finance_public_all_2025.zip`
- `/share/NASDevelopment/_reports/finance_public_all_2025_status.json`

ZIPの作成後、そのZIPに含まれる `data/reports.csv` と `data/meta.json` を一組で公開リポジトリへ反映します。**このモードはファイル生成までで、自動公開ジョブの導入・起動は行いません。** 既存のReportsフォルダがDriveへ同期されている場合は、その同期経路も利用できます。

## 自動公開 1. GitHubで専用トークンを用意

GitHubの **Settings → Developer settings → Personal access tokens → Fine-grained tokens** で作成します。

作成画面: https://github.com/settings/personal-access-tokens/new

| 項目 | 設定 |
|---|---|
| Token name | `finance-public-qnap` など |
| Resource owner | `hanedanews-netizen` |
| Repository access | **Only select repositories** |
| 選択するリポジトリ | `political-finance` |
| Repository permissions → Contents | **Read and write** |
| Metadata | 自動的に付く読み取り権限 |
| 有効期限 | 運用に合わせて設定。失効後は更新が停止するため交換が必要 |

作成したトークンは、インストーラーが表示する **NASの入力欄** に貼り付けます。入力は画面に表示されません。チャット・GitHubのファイル・設定JSONへ貼り付ける必要はありません。

ChatGPTのGitHubプラグインの認証は、NASへ自動的には引き継がれません。

## 自動公開 2. インストーラーを実行

配布ファイルは、このフォルダの [install_public_publish.sh](install_public_publish.sh) です。

Windows PowerShellで実行する例です。初回導入時だけ必要です。

```powershell
& {
    $financePublishFile = 'D:\makan\Downloads\install_public_publish.sh'
    Invoke-WebRequest -UseBasicParsing `
        -Uri 'https://raw.githubusercontent.com/hanedanews-netizen/political-finance/main/nas_publish/install_public_publish.sh' `
        -OutFile $financePublishFile -ErrorAction Stop
    scp "$financePublishFile" 'makana@192.168.1.24:install_public_publish.sh'
    if ($LASTEXITCODE -ne 0) { throw 'NASへの転送に失敗しました。' }
    ssh -t makana@192.168.1.24 'sh ~/install_public_publish.sh'
    if ($LASTEXITCODE -ne 0) { throw '導入が完了していません。表示されたエラーを確認してください。' }
}
```

Container StationのDockerを自動検出し、既存の `ota-downloader:v01` イメージを使います。新しいイメージのビルドはありません。送信前に実際のDBでCSV生成を検査します。その後、初回だけGitHubトークンを入力します。

プログラムはユーザーのホーム内 `ai_desk/finance_public_publish_v1` に配置します。収集・OCR・管理画面のコンテナを停止する処理はありません。再導入時は、この公開ジョブの旧コンテナだけを停止してバックアップ名へ変更します。

SQLiteの稼働中WALを読み取れるよう、アーカイブをマウントします。DB接続には `mode=ro` と `query_only=ON` を使用します。

## 自動公開 3. 公開結果を確認

QNAPのシェル用です。

```sh
docker logs --tail 20 political-finance-public-publish-v01
cat /share/OtaGikaiAI/logs/finance_public_publish_status.json
```

| 表示 | 意味 |
|---|---|
| `state=exporting` | 最新DBから公開CSVを生成中 |
| `state=repository_updated` | GitHub上のCSVとメタデータを更新した |
| `state=unchanged` | GitHub上の公開CSVに変更がない |
| `publication_state=awaiting_pages` | 公開サイトでの反映確認待ち。最大5分確認し、次回も再確認 |
| `publication_state=published` | 公開サイトのCSV・メタデータと送信対象のSHA-256を照合済み |
| `state=error` | `code` と `message` に停止理由がある |

**コンテナの起動、GitHubへの反映、公開サイトでの確認は別の状態です。起動メッセージだけで公開完了とは判断しません。**

接続検査はGitHubへの読み取りができることを確認します。書き込み権限不足やブランチの保護は、送信時にエラーになることがあります。その場合も強制的な上書きは行いません。

## 運用

設定ファイル: `~/ai_desk/finance_public_publish_v1/config.json`

`interval_seconds` は300～86400秒で設定できます。変更後は公開ジョブを再起動してください。

トークン保存先: `~/ai_desk/finance_public_publish_v1/credentials/github_token`（所有者のみ読み取り）。交換時は公開ジョブを停止し、旧トークンファイルを自分だけが読める場所へ退避してからインストーラーを再実行します。新しいトークンの入力が求められます。

停止:

```sh
docker stop political-finance-public-publish-v01
```

再開:

```sh
docker start political-finance-public-publish-v01
```

## 開発・検証

```sh
python -m unittest discover -s nas_publish/tests -q
python nas_publish/build_installer.py
sh -n nas_publish/install_public_publish.sh
```

検証には年分・地域の除外、メタデータ・ハッシュ照合、公開済みURLの欠落防止、大きいCSVの取得、更新競合、認証情報のログへの混入防止、DBの非変更、公開サイトの2ファイル整合性を含みます。認証を持つNASでの実稼働確認は導入後に行います。

参考:

- https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens
- https://docs.github.com/en/pages/getting-started-with-github-pages/configuring-a-publishing-source-for-your-github-pages-site
