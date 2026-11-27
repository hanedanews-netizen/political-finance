#!/bin/sh
# QNAP public-data publisher; writes only its own app and container.
set -eu
umask 077
finance_publish_self=$(readlink -f "$0")
finance_publish_root=/share/OtaGikaiAI
finance_publish_name=political-finance-public-publish-v01
finance_publish_image=ota-downloader:v01
finance_publish_app="$HOME/ai_desk/finance_public_publish_v1"
finance_publish_digest=49a5586e9f082352d3753f3fb814672147346927788742ad3aa2992f8df659e3
finance_publish_tty_state=
finance_publish_lock=
finance_publish_previous_id=
finance_publish_previous_running=false
finance_publish_restore=0
finance_publish_mode=publish
case "$#" in
    0) ;;
    1)
        case "$1" in
            --export-only) finance_publish_mode=export ;;
            *) echo "Usage: sh install_public_publish.sh [--export-only]" >&2; exit 2 ;;
        esac
        ;;
    *) echo "Usage: sh install_public_publish.sh [--export-only]" >&2; exit 2 ;;
esac

finance_publish_cleanup() {
    if [ -n "$finance_publish_tty_state" ]; then
        stty "$finance_publish_tty_state" </dev/tty || true
    fi
    if [ "$finance_publish_restore" = 1 ] && [ -n "$finance_publish_previous_id" ]; then
        finance_publish_live_id=$(docker inspect --format '{{.Id}}' "$finance_publish_name" 2>/dev/null || true)
        if [ -n "$finance_publish_live_id" ] && [ "$finance_publish_live_id" != "$finance_publish_previous_id" ]; then
            finance_publish_live_release=$(docker inspect --format '{{index .Config.Labels "finance.release"}}' "$finance_publish_live_id" 2>/dev/null || true)
            if [ "$finance_publish_live_release" = "$finance_publish_digest" ]; then
                docker rm -f "$finance_publish_live_id" >/dev/null 2>&1 || true
            fi
        fi
        finance_publish_old_name=$(docker inspect --format '{{.Name}}' "$finance_publish_previous_id" 2>/dev/null || true)
        if [ "$finance_publish_old_name" != "/$finance_publish_name" ]; then
            docker rename "$finance_publish_previous_id" "$finance_publish_name" >/dev/null 2>&1 || true
        fi
        if [ "$finance_publish_previous_running" = true ]; then
            docker start "$finance_publish_previous_id" >/dev/null 2>&1 || true
        fi
        echo "旧コンテナの名前・稼働状態を復元する処理を実施しました。状態を確認してください。" >&2
    fi
    if [ -n "$finance_publish_lock" ]; then
        rmdir "$finance_publish_lock" 2>/dev/null || true
    fi
}
trap finance_publish_cleanup EXIT
trap 'exit 130' INT TERM HUP

if ! command -v docker >/dev/null 2>&1; then
    if [ -x /sbin/getcfg ]; then
        finance_publish_cs=$(/sbin/getcfg container-station Install_Path -f /etc/config/qpkg.conf)
        PATH="$finance_publish_cs/bin:$finance_publish_cs/usr/bin:$finance_publish_cs/docker/bin:$PATH"
        export PATH
    fi
fi
if ! command -v docker >/dev/null 2>&1; then
    echo "ERROR: Container Stationのdockerが見つかりません。" >&2
    exit 1
fi
if [ ! -f "$finance_publish_root/database/archive_catalog.sqlite3" ]; then
    echo "ERROR: 政治資金のカタログDBが見つかりません。" >&2
    exit 1
fi
docker image inspect "$finance_publish_image" >/dev/null
mkdir -p "$finance_publish_app/releases" "$finance_publish_app/credentials"
chmod 700 "$finance_publish_app" "$finance_publish_app/credentials"
if ! mkdir "$finance_publish_app/install.lock" 2>/dev/null; then
    echo "ERROR: 別の導入処理が実行中です。install.lockを確認してください。" >&2
    exit 1
fi
finance_publish_lock="$finance_publish_app/install.lock"
finance_publish_release="$finance_publish_app/releases/release-$finance_publish_digest"
mkdir -p "$finance_publish_release"

echo "=== 配布プログラムの整合性を検査・展開 ==="
docker run --rm -i --user "$(id -u):$(id -g)" \
    -v "$finance_publish_self:/installer.sh:ro" \
    -v "$finance_publish_release:/release" \
    --entrypoint python "$finance_publish_image" - "$finance_publish_digest" <<'PY'
import base64,gzip,hashlib,json,pathlib,sys
raw=pathlib.Path("/installer.sh").read_bytes()
marker=b"\n__FINANCE_PUBLISH_PAYLOAD__\n"
data=base64.b64decode(raw.split(marker,1)[1],validate=False)
if hashlib.sha256(data).hexdigest()!=sys.argv[1]:
    raise SystemExit("ERROR: payload SHA-256 mismatch")
items=json.loads(gzip.decompress(data))
expected={"publisher.py","service.py","export_data.py","sources.py",
          "authorities.json","export_handoff.py","config.example.json"}
if set(items)!=expected:
    raise SystemExit("ERROR: unexpected payload files")
for name,content in items.items():
    path=pathlib.Path("/release")/name
    if path.is_symlink():
        raise SystemExit("ERROR: symlink in release")
    b=content.encode("utf-8")
    if path.exists() and path.read_bytes()!=b:
        raise SystemExit("ERROR: existing release differs")
    if name.endswith(".py"):
        compile(content,name,"exec")
    path.write_bytes(b)
    path.chmod(0o644)
print("PAYLOAD SHA-256 OK / FILES",len(items))
PY

if [ "$finance_publish_mode" = export ]; then
    finance_publish_reports=/share/NASDevelopment/_reports
    if [ ! -d "$finance_publish_reports" ]; then
        echo "ERROR: 出力先 /share/NASDevelopment/_reports が見つかりません。" >&2
        exit 1
    fi
    echo "=== 総務省・都道府県の取得済み2025年分を公開用ZIPへ出力 ==="
    docker run --rm --memory 192m --cpus 0.5 \
        -v "$finance_publish_root:/archive" \
        -v "$finance_publish_release:/app:ro" \
        -v "$finance_publish_reports:/reports" \
        --entrypoint python "$finance_publish_image" \
        /app/export_handoff.py --root /archive \
        --output /reports/finance_public_all_2025.zip
    echo "=== 公開用ZIPの生成・整合性確認が完了 ==="
    echo "ZIP: /share/NASDevelopment/_reports/finance_public_all_2025.zip"
    echo "件数: /share/NASDevelopment/_reports/finance_public_all_2025_status.json"
    echo "このモードは公開用ファイルの作成までです。GitHubへの反映は別に行います。"
    exit 0
fi

if [ ! -f "$finance_publish_app/config.json" ]; then
    cp "$finance_publish_release/config.example.json" "$finance_publish_app/config.json"
fi
echo "=== 最新DBから公開CSVを作成・検査（送信前） ==="
docker run --rm --memory 192m --cpus 0.5 \
    -v "$finance_publish_root:/archive" \
    -v "$finance_publish_release:/app:ro" \
    -v "$finance_publish_app/config.json:/settings/config.json:ro" \
    --entrypoint python "$finance_publish_image" \
    /app/service.py --config /settings/config.json --preflight

if [ ! -s "$finance_publish_app/credentials/github_token" ]; then
    echo
    echo "GitHub専用トークンをNASの端末へ入力します。チャットへの貼り付けは不要です。"
    echo "対象: hanedanews-netizen/political-finance / Contents: Read and write"
    echo "作成先: https://github.com/settings/personal-access-tokens/new"
    if [ ! -r /dev/tty ]; then
        echo "ERROR: 対話端末が必要です。Windowsからはssh -tで実行してください。" >&2
        exit 1
    fi
    finance_publish_tty_state=$(stty -g </dev/tty)
    stty -echo </dev/tty
    printf 'GitHub token（入力内容は表示されません）: ' >/dev/tty
    IFS= read -r finance_publish_token </dev/tty
    stty "$finance_publish_tty_state" </dev/tty
    finance_publish_tty_state=
    printf '\n' >/dev/tty
    case "$finance_publish_token" in
        github_pat_*|ghp_*) ;;
        *) echo "ERROR: GitHubトークンの形式を確認してください。" >&2; exit 1 ;;
    esac
    printf '%s\n' "$finance_publish_token" > "$finance_publish_app/credentials/github_token.new"
    chmod 600 "$finance_publish_app/credentials/github_token.new"
    mv "$finance_publish_app/credentials/github_token.new" "$finance_publish_app/credentials/github_token"
    unset finance_publish_token
fi

echo "=== GitHub接続と公開ブランチを確認（送信前） ==="
docker run --rm --memory 128m \
    -v "$finance_publish_release:/app:ro" \
    -v "$finance_publish_app/config.json:/settings/config.json:ro" \
    -v "$finance_publish_app/credentials:/credentials:ro" \
    -w /app --entrypoint python "$finance_publish_image" -c '
import publisher
from pathlib import Path
try:
    c=publisher.load_config(Path("/settings/config.json"))
    g=publisher.GitHub(publisher.read_token(c["token_file"]),c["repository"],c["branch"])
    print("GITHUB READ AUTH OK / HEAD",g.head())
except publisher.PublishError as e:
    print("ERROR:",e.code,str(e))
    raise SystemExit(1)
'

echo "=== 自動公開ジョブを導入 ==="
finance_publish_previous=
if docker inspect "$finance_publish_name" >/dev/null 2>&1; then
    finance_publish_owner=$(docker inspect --format '{{index .Config.Labels "finance.component"}}' "$finance_publish_name")
    if [ "$finance_publish_owner" != "public-publisher-v1" ]; then
        echo "ERROR: 同名のコンテナが管理対象ではないため停止しました。" >&2
        exit 1
    fi
    finance_publish_previous_id=$(docker inspect --format '{{.Id}}' "$finance_publish_name")
    finance_publish_previous_running=$(docker inspect --format '{{.State.Running}}' "$finance_publish_name")
    finance_publish_restore=1
    docker stop -t 60 "$finance_publish_name" >/dev/null
    finance_publish_previous="$finance_publish_name-backup-$(date +%Y%m%dT%H%M%S)-$$"
    docker rename "$finance_publish_name" "$finance_publish_previous"
fi
if ! docker run -d --name "$finance_publish_name" \
    --label finance.component=public-publisher-v1 \
    --label "finance.release=$finance_publish_digest" \
    --restart unless-stopped --memory 192m --cpus 0.5 \
    --log-opt max-size=10m --log-opt max-file=3 \
    -v "$finance_publish_root:/archive" \
    -v "$finance_publish_release:/app:ro" \
    -v "$finance_publish_app/config.json:/settings/config.json:ro" \
    -v "$finance_publish_app/credentials:/credentials:ro" \
    --entrypoint python "$finance_publish_image" \
    -u /app/service.py --config /settings/config.json
then
    finance_publish_failed_release=$(docker inspect --format '{{index .Config.Labels "finance.release"}}' "$finance_publish_name" 2>/dev/null || true)
    if [ "$finance_publish_failed_release" = "$finance_publish_digest" ]; then
        docker rm "$finance_publish_name" >/dev/null 2>&1 || true
    fi
    echo "ERROR: 新しいコンテナの起動に失敗しました。" >&2
    exit 1
fi
finance_publish_restore=0
printf '%s\n' "$finance_publish_release" > "$finance_publish_app/current_release.txt"
echo
echo "=== 公開データ自動更新ジョブを起動 ==="
echo "起動後すぐ、その後は1時間ごとに最新DBを確認します。"
echo "対象: 2025年分・47都道府県/総務省の取得済みデータ。公開ファイル: data/reports.csv, data/meta.json"
echo "状態: /share/OtaGikaiAI/logs/finance_public_publish_status.json"
echo "確認: docker logs --tail 20 $finance_publish_name"
echo "publication_state=published は公開サイトのCSV照合まで完了したことを示します。"
echo "この起動メッセージだけでは、データ更新や公開成功は確定しません。"
exit 0
__FINANCE_PUBLISH_PAYLOAD__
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
fwDZCz/EydsAAA==
