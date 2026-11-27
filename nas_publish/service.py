#!/usr/bin/env python3
"""Regenerate public data from QNAP SQLite, publish changes, and verify Pages."""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
from pathlib import Path
import signal
import sqlite3
import tempfile
import threading
import time
import urllib.error
import urllib.request

import export_data
import publisher


VERSION = "finance-public-service-v2-20261128"
PUBLIC_CSV = "https://hanedanews-netizen.github.io/political-finance/data/reports.csv"
PUBLIC_META = "https://hanedanews-netizen.github.io/political-finance/data/meta.json"
JST = dt.timezone(dt.timedelta(hours=9))


def now() -> str:
    return dt.datetime.now(JST).isoformat(timespec="seconds")


def generate(root: Path, work: Path) -> publisher.Snapshot:
    export_data.export(root, work / "data", now=dt.datetime.now(JST))
    return publisher.validate_snapshot(work)


def preflight(root: Path) -> dict:
    with tempfile.TemporaryDirectory(prefix="finance-public-check-") as temporary:
        snap = generate(root, Path(temporary))
    return {"ok": True, "stage": "preflight", "version": VERSION,
            "updated_at": now(), "total": snap.meta["total"],
            "regions": snap.meta["regions"], "missing_pages": snap.meta["missing_pages"],
            "reports_csv_sha256": snap.csv_sha256,
            "message": "DBからの公開用CSV生成と検査が完了しました。まだ送信していません。"}


def public_matches(expected: str) -> bool:
    """Verify the published pair; neither request contains GitHub credentials."""
    try:
        files = []
        for url, limit in ((PUBLIC_CSV, publisher.CSV_LIMIT), (PUBLIC_META, publisher.META_LIMIT)):
            request = urllib.request.Request(url + "?sha256=" + expected,
                headers={"User-Agent": VERSION, "Cache-Control": "no-cache"})
            with urllib.request.urlopen(request, timeout=30) as response:
                files.append(response.read(limit + 1))
        snapshot = publisher.validate_bytes(*files)
        return snapshot.csv_sha256 == expected
    except (publisher.PublishError, urllib.error.URLError, OSError, TimeoutError):
        return False


def write(config: dict, result: dict) -> dict:
    result = {"version": VERSION, **result, "updated_at": now()}
    publisher.write_status(Path(config["status_file"]), result)
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return result


def cycle(config: dict, stop: threading.Event, *, verify_seconds: int = 300) -> dict:
    write(config, {"ok": True, "state": "exporting", "message": "公開用CSVをDBから生成しています。"})
    try:
        with tempfile.TemporaryDirectory(prefix="finance-public-export-") as temporary:
            snapshot = generate(Path(config["archive_root"]), Path(temporary))
        client = publisher.GitHub(publisher.read_token(config["token_file"]),
                                  config["repository"], config["branch"])
        result = publisher.publish_snapshot(client, snapshot)
        result = write(config, {"ok": True, **result,
                              "publication_state": "awaiting_pages",
                              "message": "GitHub上のCSVを確認しました。公開サイトへの反映を確認しています。"})
        deadline = time.monotonic() + verify_seconds
        while not stop.is_set():
            # The publisher may retain separately validated official-index URLs
            # that have not reached the NAS catalog yet. Verify the exact merged
            # CSV actually committed, not the input catalog-only export.
            if public_matches(result["reports_csv_sha256"]):
                return write(config, {**result, "publication_state": "published",
                                     "published_checked_at": now(),
                                     "public_url": PUBLIC_CSV,
                                     "message": "公開サイトのCSV・更新情報の整合性と送信データのSHA-256を確認しました。"})
            if time.monotonic() >= deadline:
                break
            stop.wait(min(15, max(0, deadline - time.monotonic())))
        return write(config, {**result, "publication_state": "awaiting_pages",
                              "message": "GitHub上の更新は確認済みです。公開サイトへの反映は次回も確認します。"})
    except publisher.PublishError as exc:
        return write(config, {"ok": False, "state": "error", "code": exc.code,
                              "message": str(exc)})
    except (OSError, ValueError, sqlite3.Error):
        return write(config, {"ok": False, "state": "error", "code": "export_error",
                              "message": "公開CSVの生成に失敗しました。DB・マウント・保存先を確認してください。"})
    except Exception:
        return write(config, {"ok": False, "state": "error", "code": "unexpected_error",
                              "message": "公開更新処理で予期しないエラーが発生しました。"})


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="QNAPの公開CSVを生成しGitHubへ自動更新")
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--preflight", action="store_true", help="DBから生成・検査のみ。認証不要・送信なし")
    parser.add_argument("--once", action="store_true", help="1回だけ実行")
    args = parser.parse_args(argv)
    try:
        config = publisher.load_config(args.config)
        if args.preflight:
            print(json.dumps(preflight(Path(config["archive_root"])), ensure_ascii=False))
            return 0
        stop = threading.Event()
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: stop.set())
        with publisher.single_run(Path(config["status_file"])):
            while not stop.is_set():
                result = cycle(config, stop)
                if args.once:
                    return 0 if result["ok"] else 1
                stop.wait(config["interval_seconds"])
        return 0
    except publisher.PublishError as exc:
        print(json.dumps({"ok": False, "code": exc.code, "message": str(exc)}, ensure_ascii=False))
        return 1
    except (OSError, ValueError, sqlite3.Error):
        print(json.dumps({"ok": False, "code": "preflight_failed",
                          "message": "事前検査に失敗しました。DBの存在とアクセス権を確認してください。"}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
