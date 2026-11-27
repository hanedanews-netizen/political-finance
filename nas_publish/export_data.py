"""Export downloaded 2025 reports from any registered prefecture or MIC.

This does not publish files or modify either SQLite database.  A blank page
count means not counted; no amount or zero classification is exported.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
from sources import AUTHORITY_HOSTS, AUTHORITY_ORDER, official, ordered_authorities


VERSION = "finance-public-year-guard-v2-20261127"
TARGET_REPORT_YEAR = 2025
AUTHORITIES = AUTHORITY_ORDER
HEADERS = ("title", "authority", "report_year", "pages", "pdf_url", "source_url")


def connect(root: Path, name: str) -> sqlite3.Connection:
    # Keep the live WAL visible. immutable=1 would silently miss recent rows.
    db = sqlite3.connect((root / "database" / name).resolve().as_uri() + "?mode=ro",
                         uri=True, timeout=30)
    db.execute("PRAGMA query_only=ON")
    return db


def collect_rows(root: Path) -> list[list]:
    db = connect(root, "archive_catalog.sqlite3")
    try:
        docs = db.execute("""
            SELECT title,authority,report_year,url,source_page,sha256
            FROM finance_documents_v1
            WHERE status='done' AND report_year=?
            ORDER BY authority,title,url
        """, (TARGET_REPORT_YEAR,)).fetchall()
    finally:
        db.close()
    db = connect(root, "finance_page_count.sqlite3")
    try:
        counts = {(s, a): p for s, a, p in db.execute(
            "SELECT sha256,authority,pages FROM page_counts WHERE status='done'")}
    finally:
        db.close()
    rows = []
    invalid_urls = 0
    for title, authority, year, url, source, sha in docs:
        if authority not in AUTHORITY_HOSTS:
            raise ValueError("Unregistered publication authority; inspect before publishing")
        if not official(url, authority):
            invalid_urls += 1
            continue
        pages = counts.get((sha, authority))
        # Unknown/failed/invalid counts never become numeric zero.
        if not isinstance(pages, int) or isinstance(pages, bool) or pages < 1:
            pages = ""
        rows.append([title, authority, TARGET_REPORT_YEAR, pages, url,
                     source if official(source, authority) else ""])
    if invalid_urls:
        raise ValueError(f"Unexpected official URL: {invalid_urls} rows; inspect before publishing")
    if not rows:
        raise ValueError("No downloaded 2025 reports in the registered public scope")
    return rows


def export(root: Path, output: Path, now: dt.datetime | None = None) -> dict:
    rows = collect_rows(root)
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(HEADERS)
    writer.writerows(rows)
    csv_bytes = stream.getvalue().encode("utf-8-sig")
    now = now or dt.datetime.now(dt.timezone.utc)
    scope = ordered_authorities(row[1] for row in rows)
    meta = {
        "version": VERSION,
        "target_report_year": TARGET_REPORT_YEAR,
        "updated_at": now.isoformat(),
        "total": len(rows),
        "scope": scope,
        "regions": {a: sum(row[1] == a for row in rows) for a in scope},
        "missing_pages": sum(row[3] == "" for row in rows),
        "reports_csv_sha256": hashlib.sha256(csv_bytes).hexdigest(),
    }
    output.mkdir(parents=True, exist_ok=True)
    # Each file is replaced only after extraction and validation have succeeded.
    # Publication of this two-file snapshot is an explicit separate operation.
    csv_temp = output / "reports.csv.tmp"
    meta_temp = output / "meta.json.tmp"
    csv_temp.write_bytes(csv_bytes)
    meta_temp.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    csv_temp.replace(output / "reports.csv")
    meta_temp.replace(output / "meta.json")
    return meta


def main() -> None:
    parser = argparse.ArgumentParser(description="2025年分・47都道府県/総務省の取得済み公開用CSVを作成（公開操作はしません）")
    parser.add_argument("output", nargs="?", type=Path, default=Path("data"))
    parser.add_argument("--root", type=Path, default=Path(os.environ.get("FINANCE_ROOT", "/archive")))
    args = parser.parse_args()
    try:
        meta = export(args.root, args.output)
    except (OSError, sqlite3.Error, ValueError) as exc:
        parser.exit(1, "公開データの生成に失敗: " + str(exc) + "\n")
    print(json.dumps(meta, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
