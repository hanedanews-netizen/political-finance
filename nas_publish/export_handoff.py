#!/usr/bin/env python3
"""Create a validated, data-only ZIP for the existing NAS Reports sync.

No credentials, network request, GitHub update, PDF, or database is included.
The output directory must already exist and must not contain symlink components.
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
import tempfile
import uuid
import zipfile

import export_data
import publisher


VERSION = "finance-public-handoff-v1-20261127"
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*\.zip\Z")


def destination(output: Path | str) -> tuple[Path, int]:
    raw = os.fspath(output)
    path = Path(raw)
    if (not path.is_absolute() or "\\" in raw or "\0" in raw
            or any(part in (".", "..") for part in raw.split("/"))
            or not NAME.fullmatch(path.name)):
        raise ValueError("unsafe_output_path")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    descriptor = os.open(path.anchor, flags)
    try:
        # Open every component relative to its verified parent; no symlink race
        # can redirect the final write outside the selected directory.
        for part in path.parent.parts[1:]:
            child = os.open(part, flags, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
        return path, descriptor
    except BaseException:
        os.close(descriptor)
        raise


def regular_target(descriptor: int, name: str) -> None:
    try:
        info = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
    except FileNotFoundError:
        return
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("unsafe_output_target")


def temporary_file(descriptor: int, names: list[str]):
    name = ".finance-public-handoff-" + uuid.uuid4().hex + ".tmp"
    handle = os.open(name, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600, dir_fd=descriptor)
    names.append(name)
    return name, os.fdopen(handle, "w+b")


def finish_file(stream) -> None:
    stream.flush()
    os.fchmod(stream.fileno(), 0o644)
    os.fsync(stream.fileno())


def export_handoff(root: Path | str, output: Path | str, *, write_status: bool = True) -> dict:
    """Replace one ZIP only after export, metadata, and ZIP byte checks pass."""
    path, descriptor = destination(output)
    temporary_names: list[str] = []
    status_name = path.stem + "_status.json"
    try:
        # Lock the directory itself: no persistent lock file enters Drive sync.
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        regular_target(descriptor, path.name)
        if write_status:
            regular_target(descriptor, status_name)
        with tempfile.TemporaryDirectory(prefix="finance-public-export-") as temporary:
            folder = Path(temporary)
            export_data.export(Path(root), folder / "data")
            snapshot = publisher.validate_snapshot(folder)
        expected = {"data/reports.csv": snapshot.reports,
                    "data/meta.json": snapshot.metadata}
        zip_name, stream = temporary_file(descriptor, temporary_names)
        with stream:
            with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED,
                                 compresslevel=6) as archive:
                for name, data in expected.items():
                    archive.writestr(name, data)
            stream.flush()
            stream.seek(0)
            with zipfile.ZipFile(stream, "r") as archive:
                if archive.namelist() != list(expected):
                    raise ValueError("zip_members_mismatch")
                for name, data in expected.items():
                    if archive.read(name) != data:
                        raise ValueError("zip_bytes_mismatch")
            stream.seek(0)
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
            finish_file(stream)
        result = {
            "version": VERSION,
            "state": "exported_for_handoff",
            "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
            "publication_status": "not_published",
            "target_report_year": snapshot.meta["target_report_year"],
            "total": snapshot.meta["total"],
            "scope": snapshot.meta["scope"],
            "regions": snapshot.meta["regions"],
            "missing_pages": snapshot.meta["missing_pages"],
            "reports_csv_sha256": snapshot.csv_sha256,
            "zip_sha256": digest,
            "zip_file": path.name,
        }
        status_temporary = None
        if write_status:
            status_temporary, stream = temporary_file(descriptor, temporary_names)
            with stream:
                stream.write((json.dumps(result, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
                finish_file(stream)
        # All writes use the opened directory, not a newly resolved symlink.
        regular_target(descriptor, path.name)
        if write_status:
            regular_target(descriptor, status_name)
        os.replace(zip_name, path.name, src_dir_fd=descriptor, dst_dir_fd=descriptor)
        temporary_names.remove(zip_name)
        if status_temporary is not None:
            os.replace(status_temporary, status_name, src_dir_fd=descriptor, dst_dir_fd=descriptor)
            temporary_names.remove(status_temporary)
        os.fsync(descriptor)
        return result
    finally:
        for name in temporary_names:
            try:
                os.unlink(name, dir_fd=descriptor)
            except FileNotFoundError:
                pass
        os.close(descriptor)


def main() -> int:
    parser = argparse.ArgumentParser(description="取得済み2025年分の公開用CSV・メタデータだけを検証してZIP化します。GitHubへの公開はしません。")
    parser.add_argument("--root", type=Path, default=Path("/archive"))
    parser.add_argument("--output", required=True, help="既存の出力ディレクトリ内にあるZIPの絶対パス")
    parser.add_argument("--no-status", action="store_true", help="隣接する状況JSONを作成しない")
    args = parser.parse_args()
    try:
        result = export_handoff(args.root, args.output, write_status=not args.no_status)
    except (OSError, sqlite3.Error, ValueError, publisher.PublishError, zipfile.BadZipFile):
        print(json.dumps({"version": VERSION, "state": "failed", "code": "export_handoff_failed",
                          "message": "公開用ZIPを作成できませんでした。入力DB、公式URL、出力先の権限とパスを確認してください。"},
                         ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
