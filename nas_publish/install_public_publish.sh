#!/bin/sh
# QNAP public-data publisher; writes only its own app and container.
set -eu
umask 077
finance_publish_self=$(readlink -f "$0")
finance_publish_root=/share/OtaGikaiAI
finance_publish_name=political-finance-public-publish-v01
finance_publish_image=ota-downloader:v01
finance_publish_app="$HOME/ai_desk/finance_public_publish_v1"
finance_publish_digest=fadb5c867ab63e8e0b420664817504a5caf6f977f94bcb66b3d4f5682eeb0e3a
finance_publish_tty_state=
finance_publish_lock=
finance_publish_previous_id=
finance_publish_previous_running=false
finance_publish_restore=0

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
expected={"publisher.py","service.py","export_data.py","config.example.json"}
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
echo "対象: 2025年分・東京都/神奈川県。公開ファイル: data/reports.csv, data/meta.json"
echo "状態: /share/OtaGikaiAI/logs/finance_public_publish_status.json"
echo "確認: docker logs --tail 20 $finance_publish_name"
echo "publication_state=published は公開サイトのCSV照合まで完了したことを示します。"
echo "この起動メッセージだけでは、データ更新や公開成功は確定しません。"
exit 0
__FINANCE_PUBLISH_PAYLOAD__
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
