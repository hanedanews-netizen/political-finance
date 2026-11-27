#!/usr/bin/env python3
"""Create the self-contained QNAP installer from the reviewed source files."""
import base64
import gzip
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent
FILES = ["publisher.py", "service.py", "export_data.py", "sources.py",
         "authorities.json", "export_handoff.py", "config.example.json"]

SHELL = r'''#!/bin/sh
# QNAP public-data publisher; writes only its own app and container.
set -eu
umask 077
finance_publish_self=$(readlink -f "$0")
finance_publish_root=${FINANCE_ARCHIVE_ROOT:-}
finance_publish_name=${FINANCE_PUBLISH_CONTAINER:-public-data-publisher}
finance_publish_image=${FINANCE_PUBLISH_IMAGE:-}
finance_publish_app=${FINANCE_PUBLISH_APP:-"$HOME/.local/share/public-data-publisher"}
finance_publish_digest=@@DIGEST@@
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
'''


def build():
    payload = {name: (ROOT / name).read_text(encoding="utf-8") for name in FILES}
    zipped = gzip.compress(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8"), mtime=0)
    digest = hashlib.sha256(zipped).hexdigest()
    body = SHELL.replace("@@DIGEST@@", digest) + base64.encodebytes(zipped).decode("ascii")
    destination = ROOT / "install_public_publish.sh"
    destination.write_text(body, encoding="utf-8", newline="\n")
    destination.chmod(0o755)
    print(json.dumps({"file":str(destination),"sha256":hashlib.sha256(body.encode()).hexdigest(),"size":len(body.encode())}))


if __name__ == "__main__":
    build()
