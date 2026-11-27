#!/usr/bin/env python3
"""Publish validated 2025 registered-authority CSV snapshots to one repository.

No PDF, SQLite database, index.html, or arbitrary local file is uploaded. This
module does not collect reports or regenerate a snapshot: call the existing
exporter first, then validate_snapshot() and publish_snapshot(). Authentication
is a private file containing a repository-scoped token with Contents read/write.
"""
from __future__ import annotations

import argparse
import base64
import contextlib
import csv
import datetime as dt
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass

from sources import AUTHORITY_HOSTS, AUTHORITY_ORDER, official, ordered_authorities


VERSION = "finance-public-publisher-v3-20261128"
REPOSITORY = "hanedanews-netizen/political-finance"
YEAR = 2025
AUTHORITIES = AUTHORITY_ORDER
HEADERS = ("title", "authority", "report_year", "pages", "pdf_url", "source_url")
FILES = ("data/reports.csv", "data/meta.json")
OFFICIAL_INDEX_FILES = ("data/official_index.csv", "data/official_index.meta.json")
READ_FILES = (*FILES, *OFFICIAL_INDEX_FILES)
META_KEYS = frozenset(("version", "target_report_year", "updated_at", "total",
                      "scope", "regions", "missing_pages", "reports_csv_sha256"))
CSV_LIMIT = 32 * 1024 * 1024
META_LIMIT = 256 * 1024
JSON_LIMIT = 64 * 1024 * 1024
HASH = re.compile(r"[0-9a-f]{64}\Z")
GIT_HASH = re.compile(r"[0-9a-f]{40}\Z")


class PublishError(Exception):
    """An error with a fixed safe code and user-facing message."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class GitHubError(PublishError):
    def __init__(self, status: int | None = None):
        self.status = status
        code = "github_http_error" if status is not None else "github_network_error"
        message = (f"GitHub API が HTTP {status} を返しました。公開済みデータの状態を再確認してください。"
                   if status is not None else
                   "GitHub API との通信が完了しませんでした。次回にリポジトリの状態を再確認します。")
        super().__init__(code, message)


def check(condition: bool, code: str, message: str) -> None:
    if not condition:
        raise PublishError(code, message)


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def git_blob_sha(data: bytes) -> str:
    return hashlib.sha1(b"blob " + str(len(data)).encode("ascii") + b"\0" + data).hexdigest()


def json_object(data: bytes, name: str) -> dict:
    try:
        value = json.loads(data.decode("utf-8-sig"))
    except (UnicodeError, ValueError) as exc:
        raise PublishError("invalid_json", f"{name} の JSON を読めません。") from exc
    check(isinstance(value, dict), "invalid_json", f"{name} が JSON オブジェクトではありません。")
    return value


def timestamp(value) -> dt.datetime:
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError()
        return parsed.astimezone(dt.timezone.utc)
    except (ValueError, AttributeError, TypeError, OverflowError) as exc:
        raise PublishError("invalid_timestamp", "更新日時にはタイムゾーン付きの日時が必要です。") from exc


def parse_reports(data: bytes) -> dict:
    check(0 < len(data) <= CSV_LIMIT, "csv_size", "公開 CSV のサイズが許容範囲外です。")
    try:
        reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
        check(tuple(reader.fieldnames or ()) == HEADERS, "csv_columns", "公開 CSV の列が一致しません。")
        regions = {}
        urls = set()
        missing = 0
        for row in reader:
            check(set(row) == set(HEADERS) and all(isinstance(v, str) for v in row.values()),
                  "csv_shape", "公開 CSV に列数の異なる行があります。")
            check(row["authority"] in AUTHORITIES and row["report_year"] == str(YEAR),
                  "csv_scope", "公開 CSV に対象外の年分・地域があります。")
            check(bool(row["title"].strip()) and "\0" not in row["title"],
                  "csv_title", "公開 CSV の団体名が空欄または不正です。")
            check(official(row["pdf_url"], row["authority"])
                  and (not row["source_url"] or official(row["source_url"], row["authority"])),
                  "csv_official_url", "公開 CSV に公式サイト以外の URL があります。")
            check(not row["pages"] or re.fullmatch(r"[1-9][0-9]*", row["pages"]) is not None,
                  "csv_pages", "ページ数は正の整数または空欄である必要があります。")
            check(row["pdf_url"] not in urls, "duplicate_url", "公開 CSV の PDF URL が重複しています。")
            urls.add(row["pdf_url"])
            regions[row["authority"]] = regions.get(row["authority"], 0) + 1
            missing += not row["pages"]
    except (UnicodeError, csv.Error) as exc:
        raise PublishError("invalid_csv", "公開 CSV を正常に読めません。") from exc
    check(bool(urls), "empty_csv", "空の公開データは送信できません。")
    scope = ordered_authorities(regions)
    return {"total": len(urls), "scope": scope,
            "regions": {name: regions[name] for name in scope}, "missing_pages": missing,
            "urls": frozenset(urls)}


@dataclass(frozen=True)
class Snapshot:
    reports: bytes
    metadata: bytes
    meta: dict
    urls: frozenset[str]
    snapshot_id: str = "manual"

    @property
    def csv_sha256(self) -> str:
        return sha256(self.reports)


def validate_bytes(reports: bytes, metadata: bytes, snapshot_id: str = "manual") -> Snapshot:
    check(0 < len(metadata) <= META_LIMIT, "meta_size", "公開メタデータのサイズが許容範囲外です。")
    meta = json_object(metadata, "meta.json")
    check(set(meta) == META_KEYS, "meta_columns", "公開メタデータの項目が一致しません。")
    scope = meta.get("scope")
    check(type(meta.get("target_report_year")) is int and meta["target_report_year"] == YEAR
          and isinstance(scope, list) and bool(scope)
          and all(isinstance(name, str) and name in AUTHORITY_HOSTS for name in scope)
          and scope == ordered_authorities(scope),
          "meta_scope", "公開メタデータの対象年・地域が一致しません。")
    check(isinstance(meta.get("version"), str) and 0 < len(meta["version"]) <= 128,
          "meta_version", "公開メタデータの版が不正です。")
    timestamp(meta.get("updated_at"))
    check(isinstance(meta.get("reports_csv_sha256"), str)
          and HASH.fullmatch(meta["reports_csv_sha256"]) is not None
          and meta["reports_csv_sha256"] == sha256(reports),
          "csv_hash_mismatch", "CSV と公開メタデータの SHA-256 が一致しません。")
    stats = parse_reports(reports)
    check(meta["scope"] == stats["scope"]
          and type(meta.get("total")) is int and meta["total"] == stats["total"]
          and type(meta.get("missing_pages")) is int and meta["missing_pages"] == stats["missing_pages"]
          and isinstance(meta.get("regions"), dict) and meta["regions"] == stats["regions"]
          and all(type(n) is int for n in meta["regions"].values()),
          "meta_counts_mismatch", "CSV と公開メタデータの件数が一致しません。")
    return Snapshot(reports, metadata, meta, stats["urls"], snapshot_id)


def regular_bytes(path: Path, limit: int) -> bytes:
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(stream.fileno())
            check(stat.S_ISREG(info.st_mode) and info.st_size <= limit,
                  "unsafe_local_file", "通常ファイルではないか、サイズが許容範囲を超えています。")
            data = stream.read(limit + 1)
        check(len(data) <= limit, "unsafe_local_file", "読み込み中にファイルのサイズが変化しました。")
        return data
    except OSError as exc:
        raise PublishError("local_file_unavailable", "公開データのファイルを開けません。") from exc


def safe_path(base: Path, relative: str) -> Path:
    check(isinstance(relative, str) and "\\" not in relative and "\0" not in relative,
          "unsafe_snapshot_path", "公開データのパスが不正です。")
    pure = PurePosixPath(relative)
    check(not pure.is_absolute() and relative != "" and all(p not in (".", "..") for p in relative.split("/")),
          "unsafe_snapshot_path", "公開データのパスが保管先の外を指しています。")
    target = base
    for part in pure.parts:
        target /= part
        check(not target.is_symlink(), "unsafe_snapshot_path", "公開データのパスにシンボリックリンクがあります。")
    check(target.resolve().is_relative_to(base.resolve()),
          "unsafe_snapshot_path", "公開データのパスが保管先の外を指しています。")
    return target


def validate_snapshot(directory: Path | str) -> Snapshot:
    directory = Path(directory)
    check(directory.is_dir() and not directory.is_symlink(),
          "snapshot_unavailable", "公開スナップショットのディレクトリがありません。")
    directory = directory.resolve()
    reports = regular_bytes(safe_path(directory, FILES[0]), CSV_LIMIT)
    metadata = regular_bytes(safe_path(directory, FILES[1]), META_LIMIT)
    return validate_bytes(reports, metadata, directory.name)


def load_current_snapshot(archive_root: Path | str) -> Snapshot:
    root = Path(archive_root).resolve()
    pointer_path = safe_path(root, "archive/political_finance_public/current.json")
    pointer = json_object(regular_bytes(pointer_path, META_LIMIT), "current.json")
    check(pointer.get("schema_version") == 1
          and pointer.get("kind") == "political-finance-public-snapshot"
          and pointer.get("target_report_year") == YEAR and isinstance(pointer.get("scope"), list),
          "invalid_pointer", "current.json が対象の公開スナップショットを指していません。")
    relative = pointer.get("snapshot_path")
    directory = safe_path(root, relative)
    expected_prefix = root / "archive/political_finance_public/releases"
    check(directory.parent == expected_prefix and directory.name and not directory.name.startswith("."),
          "invalid_pointer", "公開スナップショットの保存場所が不正です。")
    check(pointer.get("reports_csv_path") == relative + "/" + FILES[0]
          and pointer.get("metadata_path") == relative + "/" + FILES[1],
          "invalid_pointer", "current.json のファイルパスが一致しません。")
    result = validate_snapshot(directory)
    hashes = pointer.get("files_sha256", {})
    check(isinstance(hashes, dict) and hashes.get(FILES[0]) == sha256(result.reports)
          and hashes.get(FILES[1]) == sha256(result.metadata)
          and pointer.get("scope") == result.meta["scope"]
          and pointer.get("total") == result.meta["total"]
          and pointer.get("regions") == result.meta["regions"],
          "pointer_mismatch", "current.json と公開スナップショットが一致しません。")
    return result


def read_token(path: Path | str) -> str:
    path = Path(path)
    check(path.is_absolute() and not path.is_symlink(), "token_file", "認証ファイルには通常ファイルの絶対パスを指定してください。")
    try:
        descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(stream.fileno())
            check(stat.S_ISREG(info.st_mode) and info.st_size <= 65536
                  and stat.S_IMODE(info.st_mode) & 0o077 == 0,
                  "token_permissions", "認証ファイルを所有者だけが読める状態（chmod 600）にしてください。")
            data = stream.read(65537)
        token = data.decode("ascii").strip()
        check(0 < len(token) <= 65536 and re.fullmatch(r"[\x21-\x7e]+", token) is not None,
              "token_file", "認証ファイルの内容を確認してください。")
        return token
    except (OSError, UnicodeError) as exc:
        raise PublishError("token_file", "認証ファイルを読めません。") from exc


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Never forward Authorization to a redirected endpoint.
        raise GitHubError(code)


class GitHub:
    def __init__(self, token: str, repository: str = REPOSITORY, branch: str = "main", timeout: int = 45):
        check(repository == REPOSITORY, "repository_scope", "送信先リポジトリが設定対象と一致しません。")
        check(isinstance(branch, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,127}", branch) is not None
              and ".." not in branch and "//" not in branch and not branch.endswith(("/", ".", ".lock"))
              and not any(p.startswith(".") for p in branch.split("/")),
              "invalid_branch", "送信先ブランチが不正です。")
        self.repository, self.branch, self.timeout = repository, branch, timeout
        self._token = token
        self._opener = urllib.request.build_opener(NoRedirect())
        self._prefix = "/repos/" + repository

    def request(self, method: str, suffix: str, payload=None):
        check(suffix.startswith("/") and not suffix.startswith("//"), "api_path", "API のパスが不正です。")
        body = None if payload is None else json.dumps(payload, separators=(",", ":")).encode("utf-8")
        request = urllib.request.Request("https://api.github.com" + self._prefix + suffix,
                                         data=body, method=method, headers={
            "Authorization": "Bearer " + self._token,
            "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": "application/json", "User-Agent": VERSION})
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                raw = response.read(JSON_LIMIT + 1)
            check(len(raw) <= JSON_LIMIT, "api_response_size", "GitHub API の応答が大きすぎます。")
            result = json.loads(raw)
            check(isinstance(result, dict), "github_invalid_response", "GitHub API の応答形式が不正です。")
            return result
        except urllib.error.HTTPError as exc:
            # Server bodies may echo submitted input; do not print them.
            raise GitHubError(exc.code) from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise GitHubError() from None
        except (ValueError, UnicodeError) as exc:
            raise PublishError("github_invalid_response", "GitHub API の応答を読めません。") from None

    def head(self) -> str:
        result = self.request("GET", "/git/ref/heads/" + urllib.parse.quote(self.branch, safe="/"))
        sha = result.get("object", {}).get("sha")
        check(isinstance(sha, str) and GIT_HASH.fullmatch(sha) is not None,
              "github_invalid_response", "公開ブランチのコミットを確認できません。")
        return sha

    def tree(self, commit_sha: str) -> str:
        result = self.request("GET", "/git/commits/" + commit_sha)
        sha = result.get("tree", {}).get("sha")
        check(isinstance(sha, str) and GIT_HASH.fullmatch(sha) is not None,
              "github_invalid_response", "公開ブランチのファイル構成を確認できません。")
        return sha

    def file(self, commit_sha: str, path: str) -> bytes | None:
        check(path in READ_FILES, "public_file_scope", "指定されたファイルは公開更新の対象ではありません。")
        try:
            info = self.request("GET", "/contents/" + path + "?ref=" + commit_sha)
        except GitHubError as exc:
            if exc.status == 404:
                return None
            raise
        limit = CSV_LIMIT if path in (FILES[0], OFFICIAL_INDEX_FILES[0]) else META_LIMIT
        check(isinstance(info, dict) and info.get("type") == "file" and type(info.get("size")) is int
              and 0 <= info["size"] <= limit and isinstance(info.get("sha"), str)
              and GIT_HASH.fullmatch(info["sha"]) is not None,
              "remote_file_invalid", "GitHub 上の公開ファイルを確認できません。")
        blob = info if info.get("encoding") == "base64" else self.request("GET", "/git/blobs/" + info["sha"])
        try:
            check(blob.get("encoding") == "base64" and isinstance(blob.get("content"), str),
                  "remote_file_invalid", "GitHub 上のファイルを読み込めません。")
            data = base64.b64decode("".join(blob["content"].split()), validate=True)
        except (ValueError, TypeError) as exc:
            raise PublishError("remote_file_invalid", "GitHub 上のファイルを読み込めません。") from exc
        check(len(data) == info["size"] and len(data) <= limit and git_blob_sha(data) == info["sha"],
              "remote_file_invalid", "GitHub 上のファイルと SHA が一致しません。")
        return data

    def blob(self, data: bytes) -> str:
        result = self.request("POST", "/git/blobs", {"content": base64.b64encode(data).decode("ascii"), "encoding": "base64"})
        sha = result.get("sha")
        check(sha == git_blob_sha(data), "github_blob_mismatch", "GitHub へのファイル送信を検証できません。")
        return sha

    def commit(self, parent: str, tree: str, blobs: dict[str, str], message: str) -> str:
        check(set(blobs) == set(FILES), "public_file_scope", "公開するファイルの組み合わせが不正です。")
        created_tree = self.request("POST", "/git/trees", {"base_tree": tree, "tree": [
            {"path": path, "mode": "100644", "type": "blob", "sha": blobs[path]} for path in FILES]})
        tree_sha = created_tree.get("sha")
        check(isinstance(tree_sha, str) and GIT_HASH.fullmatch(tree_sha) is not None,
              "github_invalid_response", "GitHub の更新用ツリーを確認できません。")
        result = self.request("POST", "/git/commits", {"message": message, "tree": tree_sha, "parents": [parent]})
        sha = result.get("sha")
        check(isinstance(sha, str) and GIT_HASH.fullmatch(sha) is not None,
              "github_invalid_response", "GitHub の更新用コミットを確認できません。")
        return sha

    def advance(self, expected: str, commit_sha: str) -> None:
        check(self.head() == expected, "branch_changed", "更新中に GitHub のブランチが変更されました。次回に再確認します。")
        result = self.request("PATCH", "/git/refs/heads/" + urllib.parse.quote(self.branch, safe="/"),
                              {"sha": commit_sha, "force": False})
        check(result.get("object", {}).get("sha") == commit_sha,
              "github_invalid_response", "GitHub のブランチ更新を確認できません。")


def official_index_snapshot(client: GitHub, head: str) -> Snapshot | None:
    """Read the optional, explicitly maintained pair at the same immutable head.

    Only two 404 responses mean absence. A partial pair, an invalid snapshot, or
    any other network/API error stops the run; it cannot silently drop links.
    This publisher never writes either fallback file.
    """
    reports = client.file(head, OFFICIAL_INDEX_FILES[0])
    metadata = client.file(head, OFFICIAL_INDEX_FILES[1])
    check((reports is None) == (metadata is None), "official_index_pair_incomplete",
          "公式掲載一覧の CSV とメタデータが一組で存在しないため、公開更新を停止しました。")
    if reports is None:
        return None
    try:
        return validate_bytes(reports, metadata, "official-index-" + head)
    except PublishError as exc:
        raise PublishError("official_index_invalid",
                           "公式掲載一覧の年分・公式リンク・件数・SHA-256 の検査に失敗しました。") from exc


def merge_official_index(snapshot: Snapshot, fallback: Snapshot,
                         current_csv: bytes | None) -> Snapshot:
    """Overlay NAS records on the validated, explicit official-link fallback.

    Current public rows are used only to preserve known page counts for URLs
    in the fallback. They are never an implicit allowlist of retained rows.
    """
    def rows(data: bytes) -> dict[str, dict]:
        return {r["pdf_url"]: r for r in csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline=""))}

    incoming, indexed = rows(snapshot.reports), rows(fallback.reports)
    if current_csv is not None:
        parse_reports(current_csv)
    current = rows(current_csv) if current_csv is not None else {}
    identities = {}
    for collection in (current, indexed, incoming):
        for url, row in collection.items():
            identity = (row["authority"], row["report_year"])
            check(url not in identities or identities[url] == identity,
                  "official_index_identity_conflict",
                  "同じ公式 PDF の届出先または年分が一致しないため、公開更新を停止しました。")
            identities[url] = identity
    merged = {url: dict(row) for url, row in indexed.items()}
    for url, row in incoming.items():
        merged[url] = dict(row)
    for url, row in merged.items():
        if url in indexed and not row["pages"]:
            row["pages"] = indexed[url]["pages"] or current.get(url, {}).get("pages", "")
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=HEADERS)
    writer.writeheader()
    writer.writerows(sorted(merged.values(), key=lambda r: (r["authority"], r["title"], r["pdf_url"])))
    reports = stream.getvalue().encode("utf-8-sig")
    stats = parse_reports(reports)
    meta = {
        "version": "finance-public-merged-v1-20261128", "target_report_year": YEAR,
        "updated_at": snapshot.meta["updated_at"], "total": stats["total"],
        "scope": stats["scope"], "regions": stats["regions"],
        "missing_pages": stats["missing_pages"], "reports_csv_sha256": sha256(reports),
    }
    metadata = (json.dumps(meta, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    return validate_bytes(reports, metadata, snapshot.snapshot_id)


def publish_snapshot(client: GitHub, snapshot: Snapshot) -> dict:
    # Revalidate even when a caller constructed Snapshot itself.
    snapshot = validate_bytes(snapshot.reports, snapshot.metadata, snapshot.snapshot_id)
    head = client.head()
    current_csv = client.file(head, FILES[0])
    current_meta = client.file(head, FILES[1])
    # Never silently repair a partially missing public dataset without review.
    check((current_csv is None) == (current_meta is None),
          "remote_pair_incomplete", "GitHub の CSV とメタデータが一組で存在しません。")
    fallback = official_index_snapshot(client, head)
    if fallback is not None:
        snapshot = merge_official_index(snapshot, fallback, current_csv)
    result = {"repository": client.repository, "branch": client.branch,
              "snapshot_id": snapshot.snapshot_id, "total": snapshot.meta["total"],
              "regions": snapshot.meta["regions"], "reports_csv_sha256": snapshot.csv_sha256}
    if current_csv is not None:
        previous = parse_reports(current_csv)
        missing = previous["urls"] - snapshot.urls
        check(not missing, "public_rows_removed", f"公開済み PDF のうち {len(missing)} 件が新しい CSV にありません。自動送信を停止しました。")
        remote_meta = json_object(current_meta, "GitHub の meta.json")
        if current_csv == snapshot.reports:
            # Do not create a new commit merely to change the export timestamp.
            # Old format metadata is upgraded once; valid new format is retained.
            try:
                validate_bytes(current_csv, current_meta)
            except PublishError:
                pass
            else:
                return {**result, "state": "unchanged", "commit_sha": head,
                        "message": "公開 CSV に変更はありません。"}
        if remote_meta.get("updated_at") is not None:
            check(timestamp(remote_meta["updated_at"]) <= timestamp(snapshot.meta["updated_at"]),
                  "stale_snapshot", "GitHub の公開データより古いスナップショットは送信できません。")
    tree = client.tree(head)
    blobs = {FILES[0]: client.blob(snapshot.reports), FILES[1]: client.blob(snapshot.metadata)}
    commit_sha = client.commit(head, tree, blobs,
        f"Update public 2025 finance data ({snapshot.meta['total']} reports)")
    client.advance(head, commit_sha)
    # Verify exact bytes at the new immutable commit, not a potentially changing branch.
    check(client.file(commit_sha, FILES[0]) == snapshot.reports
          and client.file(commit_sha, FILES[1]) == snapshot.metadata,
          "post_push_verification_failed", "送信後のファイルを検証できません。GitHub の状態を確認してください。")
    return {**result, "state": "repository_updated", "commit_sha": commit_sha,
            "message": "GitHub の公開用データを更新しました。Pages の公開完了は別途確認してください。"}


def write_status(path: Path, result: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.parent / ("." + path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with temporary.open("x", encoding="utf-8") as stream:
            json.dump(result, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


@contextlib.contextmanager
def single_run(status_path: Path):
    status_path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(status_path.parent / (status_path.name + ".lock"),
                         os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise PublishError("already_running", "公開用データの送信が既に実行中です。") from exc
        yield
    finally:
        os.close(descriptor)


def load_config(path: Path) -> dict:
    config = json_object(regular_bytes(path, META_LIMIT), "config.json")
    allowed = {"archive_root", "token_file", "status_file", "repository", "branch", "interval_seconds"}
    check(set(config) <= allowed and {"archive_root", "token_file", "status_file"} <= set(config),
          "config_fields", "設定ファイルの項目が不足しているか、不明な項目があります。")
    for name in ("archive_root", "token_file", "status_file"):
        check(isinstance(config[name], str) and Path(config[name]).is_absolute(),
              "config_path", "設定ファイルのパスは絶対パスで指定してください。")
    interval = config.get("interval_seconds", 3600)
    check(type(interval) is int and 300 <= interval <= 86400,
          "config_interval", "確認間隔は 300～86400 秒で指定してください。")
    config.setdefault("interval_seconds", 3600)
    config.setdefault("repository", REPOSITORY)
    config.setdefault("branch", "main")
    return config


def run_once(config: dict, directory: Path | None = None) -> dict:
    status_path = Path(config["status_file"])
    common = {"version": VERSION, "updated_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}
    with single_run(status_path):
        try:
            snapshot = validate_snapshot(directory) if directory is not None else load_current_snapshot(config["archive_root"])
            token = read_token(config["token_file"])
            client = GitHub(token, config.get("repository", REPOSITORY), config.get("branch", "main"))
            result = {**common, "ok": True, **publish_snapshot(client, snapshot)}
        except PublishError as exc:
            result = {**common, "ok": False, "state": "error", "code": exc.code, "message": str(exc)}
        except Exception:
            # Unexpected exception text is not safe to put in a public status log.
            result = {**common, "ok": False, "state": "error", "code": "unexpected_error",
                      "message": "公開処理で予期しないエラーが発生しました。プログラムと設定を確認してください。"}
        write_status(status_path, result)
        return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="検証済み公開 CSV を GitHub へ送信。PDF や DB は送信しません。")
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--snapshot", type=Path, help="既存スナップショットを指定。省略時は current.json を参照")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="1 回実行（既定）")
    mode.add_argument("--watch", action="store_true", help="current.json の更新を定期確認。CSV 生成は別途必要")
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config)
        while True:
            result = run_once(config, args.snapshot)
            print(json.dumps(result, ensure_ascii=False), flush=True)
            if not args.watch:
                return 0 if result["ok"] else 1
            time.sleep(config["interval_seconds"])
    except PublishError as exc:
        print(json.dumps({"ok": False, "version": VERSION, "state": "error",
                          "code": exc.code, "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
