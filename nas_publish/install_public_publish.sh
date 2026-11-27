#!/bin/sh
# QNAP public-data publisher; writes only its own app and container.
set -eu
umask 077
finance_publish_self=$(readlink -f "$0")
finance_publish_root=${FINANCE_ARCHIVE_ROOT:-}
finance_publish_name=${FINANCE_PUBLISH_CONTAINER:-public-data-publisher}
finance_publish_image=${FINANCE_PUBLISH_IMAGE:-}
finance_publish_app=${FINANCE_PUBLISH_APP:-"$HOME/.local/share/public-data-publisher"}
finance_publish_digest=404c4cfc2a3e58fe4236bcbb9f8ef61f6266807517605febf5a862b0dcc98355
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

if [ -z "$finance_publish_root" ] || [ -z "$finance_publish_image" ]; then
    echo "ERROR: FINANCE_ARCHIVE_ROOT と FINANCE_PUBLISH_IMAGE を設定してください。" >&2
    exit 2
fi
case "$finance_publish_root" in
    /*) ;;
    *) echo "ERROR: FINANCE_ARCHIVE_ROOT は絶対パスで指定してください。" >&2; exit 2 ;;
esac
case "$finance_publish_app" in
    /*) ;;
    *) echo "ERROR: FINANCE_PUBLISH_APP は絶対パスで指定してください。" >&2; exit 2 ;;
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
mkdir -p "$finance_publish_app/releases" "$finance_publish_app/private"
chmod 700 "$finance_publish_app" "$finance_publish_app/private"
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
    finance_publish_reports=${FINANCE_EXPORT_DIR:-}
    case "$finance_publish_reports" in
        /*) ;;
        *) echo "ERROR: FINANCE_EXPORT_DIR は既存の出力先の絶対パスで指定してください。" >&2; exit 2 ;;
    esac
    if [ ! -d "$finance_publish_reports" ]; then
        echo "ERROR: FINANCE_EXPORT_DIR で指定した出力先が見つかりません。" >&2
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
    echo "ZIP: $finance_publish_reports/finance_public_all_2025.zip"
    echo "件数: $finance_publish_reports/finance_public_all_2025_status.json"
    echo "このモードは公開用ファイルの作成までです。GitHubへの反映は別に行います。"
    exit 0
fi

if [ ! -f "$finance_publish_app/config.json" ]; then
    cp "$finance_publish_release/config.example.json" "$finance_publish_app/config.json"
fi
docker run --rm --memory 128m \
    -v "$finance_publish_app/config.json:/settings/config.json:ro" \
    --entrypoint python "$finance_publish_image" -c '
import json
config=json.load(open("/settings/config.json"))
if config.get("archive_root")!="/archive" or config.get("token_file")!="/run/secrets/publisher_token":
    raise SystemExit("ERROR: 既存設定のコンテナ内パスを config.example.json と合わせてください。既存設定・認証ファイルは変更していません。")
'
echo "=== 最新DBから公開CSVを作成・検査（送信前） ==="
docker run --rm --memory 192m --cpus 0.5 \
    -v "$finance_publish_root:/archive" \
    -v "$finance_publish_release:/app:ro" \
    -v "$finance_publish_app/config.json:/settings/config.json:ro" \
    --entrypoint python "$finance_publish_image" \
    /app/service.py --config /settings/config.json --preflight

if [ ! -s "$finance_publish_app/private/publisher_token" ]; then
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
    printf '%s\n' "$finance_publish_token" > "$finance_publish_app/private/publisher_token.new"
    chmod 600 "$finance_publish_app/private/publisher_token.new"
    mv "$finance_publish_app/private/publisher_token.new" "$finance_publish_app/private/publisher_token"
    unset finance_publish_token
fi

echo "=== GitHub接続と公開ブランチを確認（送信前） ==="
docker run --rm --memory 128m \
    -v "$finance_publish_release:/app:ro" \
    -v "$finance_publish_app/config.json:/settings/config.json:ro" \
    -v "$finance_publish_app/private:/run/secrets:ro" \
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
    -v "$finance_publish_app/private:/run/secrets:ro" \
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
echo "状態ファイル: 設定ファイルの status_file で指定した場所"
echo "確認: docker logs --tail 20 $finance_publish_name"
echo "publication_state=published は公開サイトのCSV照合まで完了したことを示します。"
echo "この起動メッセージだけでは、データ更新や公開成功は確定しません。"
exit 0
__FINANCE_PUBLISH_PAYLOAD__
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
