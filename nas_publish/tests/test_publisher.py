import base64
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import urllib.error

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import publisher as p


def make_data(extra=False, *, date="2026-11-27T23:00:00+09:00", mic=False, additional_authority=None):
    rows = [
        ["東京テスト後援会", "東京都", "2025", "4", "https://www.senkyo.metro.tokyo.lg.jp/reports/one.pdf", "https://www.senkyo.metro.tokyo.lg.jp/reports/"],
        ["神奈川テスト後援会", "神奈川県", "2025", "", "https://www.pref.kanagawa.jp/reports/two.pdf", ""],
    ]
    if extra:
        rows.append(["追加団体", "神奈川県", "2025", "8", "https://www.pref.kanagawa.jp/reports/three.pdf", ""])
    if mic:
        rows.append(["総務省対象団体", "総務省", "2025", "", "https://www.soumu.go.jp/reports/mic.pdf", "https://www.soumu.go.jp/reports/"])
    if additional_authority:
        domain = p.AUTHORITY_HOSTS[additional_authority][0]
        rows.append(["新しい都道府県の団体", additional_authority, "2025", "5", f"https://www.{domain}/reports/additional.pdf", ""])
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(p.HEADERS)
    writer.writerows(rows)
    reports = stream.getvalue().encode("utf-8-sig")
    meta = {
        "version": "finance-public-year-guard-v1-20261127", "target_report_year": 2025,
        "updated_at": date, "total": len(rows), "scope": p.ordered_authorities(row[1] for row in rows),
        "regions": {name: sum(row[1] == name for row in rows) for name in p.ordered_authorities(row[1] for row in rows)},
        "missing_pages": sum(not row[3] for row in rows),
        "reports_csv_sha256": p.sha256(reports),
    }
    return reports, meta


def encode_meta(meta):
    return (json.dumps(meta, ensure_ascii=False, indent=2) + "\n").encode()


def snapshot(extra=False, **kw):
    reports, meta = make_data(extra, **kw)
    return p.validate_bytes(reports, encode_meta(meta))


def snapshot_rows(rows, date="2026-11-28T10:00:00+09:00"):
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=p.HEADERS)
    writer.writeheader()
    writer.writerows(rows)
    reports = stream.getvalue().encode("utf-8-sig")
    stats = p.parse_reports(reports)
    meta = {"version": "test-official-index", "target_report_year": 2025,
            "updated_at": date, "reports_csv_sha256": p.sha256(reports),
            **{key: stats[key] for key in ("total", "scope", "regions", "missing_pages")}}
    return p.validate_bytes(reports, encode_meta(meta))


def snapshot_records(value):
    return list(csv.DictReader(io.StringIO(value.reports.decode("utf-8-sig"))))


def write_snapshot(folder, extra=False):
    s = snapshot(extra)
    (folder / "data").mkdir(parents=True)
    (folder / p.FILES[0]).write_bytes(s.reports)
    (folder / p.FILES[1]).write_bytes(s.metadata)
    return s


class MemoryGitHub(p.GitHub):
    """Git Data and Contents endpoint simulator; never opens a socket."""
    def __init__(self, reports=None, metadata=None, *, index_reports=None, index_metadata=None):
        super().__init__("do-not-log-this-token")
        self.requests = []
        self.blobs = {}
        for data in (reports, metadata, index_reports, index_metadata, b"existing index", b"other file"):
            if data is not None:
                self.blobs[p.git_blob_sha(data)] = data
        entries = {"index.html": p.git_blob_sha(b"existing index"), "other.txt": p.git_blob_sha(b"other file")}
        if reports is not None:
            entries[p.FILES[0]] = p.git_blob_sha(reports)
        if metadata is not None:
            entries[p.FILES[1]] = p.git_blob_sha(metadata)
        if index_reports is not None:
            entries[p.OFFICIAL_INDEX_FILES[0]] = p.git_blob_sha(index_reports)
        if index_metadata is not None:
            entries[p.OFFICIAL_INDEX_FILES[1]] = p.git_blob_sha(index_metadata)
        self.trees = {"1" * 40: entries}
        self.commits = {"2" * 40: {"tree": "1" * 40, "parents": []}}
        self.branch_head = "2" * 40
        self.concurrent_change = False
        self.reject_patch = False
        self.fail_verify = False
        self.has_patched = False

    def request(self, method, suffix, payload=None):
        self.requests.append((method, suffix, payload))
        if method == "GET" and suffix == "/git/ref/heads/main":
            return {"object": {"sha": self.branch_head}}
        if method == "GET" and suffix.startswith("/git/commits/"):
            return {"tree": {"sha": self.commits[suffix.rsplit("/", 1)[-1]]["tree"]}}
        if method == "GET" and suffix.startswith("/contents/"):
            path, commit_sha = suffix[len("/contents/"):].split("?ref=")
            if self.has_patched and self.fail_verify:
                raise p.GitHubError(503)
            entries = self.trees[self.commits[commit_sha]["tree"]]
            if path not in entries:
                raise p.GitHubError(404)
            sha = entries[path]
            # Exercise blob fallback required by the real >1 MB Contents API.
            return {"type": "file", "size": len(self.blobs[sha]), "sha": sha, "encoding": "none", "content": ""}
        if method == "GET" and suffix.startswith("/git/blobs/"):
            data = self.blobs[suffix.rsplit("/", 1)[-1]]
            return {"encoding": "base64", "content": base64.b64encode(data).decode()}
        if method == "POST" and suffix == "/git/blobs":
            data = base64.b64decode(payload["content"])
            sha = p.git_blob_sha(data)
            self.blobs[sha] = data
            return {"sha": sha}
        if method == "POST" and suffix == "/git/trees":
            entries = dict(self.trees[payload["base_tree"]])
            for entry in payload["tree"]:
                entries[entry["path"]] = entry["sha"]
            sha = hashlib.sha1(json.dumps(entries, sort_keys=True).encode()).hexdigest()
            self.trees[sha] = entries
            return {"sha": sha}
        if method == "POST" and suffix == "/git/commits":
            sha = hashlib.sha1(json.dumps(payload, sort_keys=True).encode()).hexdigest()
            self.commits[sha] = {"tree": payload["tree"], "parents": payload["parents"]}
            if self.concurrent_change:
                other_sha = "3" * 40
                self.commits[other_sha] = {"tree": self.commits[self.branch_head]["tree"], "parents": [self.branch_head]}
                self.branch_head = other_sha
            return {"sha": sha}
        if method == "PATCH" and suffix == "/git/refs/heads/main":
            if self.reject_patch:
                raise p.GitHubError(422)
            assert payload["force"] is False
            assert self.branch_head in self.commits[payload["sha"]]["parents"]
            self.branch_head = payload["sha"]
            self.has_patched = True
            return {"object": {"sha": self.branch_head}}
        raise AssertionError((method, suffix))


class ValidationTests(unittest.TestCase):
    def test_valid_utf8_bom_and_blank_pages(self):
        result = snapshot()
        self.assertEqual(2, result.meta["total"])
        self.assertEqual(1, result.meta["missing_pages"])

    def test_mic_and_new_prefecture_scope_tracks_actual_rows(self):
        sample = snapshot(mic=True, additional_authority="埼玉県")
        self.assertEqual(["埼玉県", "東京都", "神奈川県", "総務省"], sample.meta["scope"])
        self.assertEqual({"埼玉県": 1, "東京都": 1, "神奈川県": 1, "総務省": 1}, sample.meta["regions"])
        self.assertEqual(2, sample.meta["missing_pages"])

    def test_all_registered_sources_have_separate_official_domains(self):
        self.assertEqual(48, len(p.AUTHORITIES))
        for authority, domains in p.AUTHORITY_HOSTS.items():
            for domain in domains:
                with self.subTest(authority=authority, domain=domain):
                    self.assertTrue(p.official(f"https://www.{domain}/example.pdf", authority))
                    self.assertFalse(p.official(f"https://www.{domain}.example.org/example.pdf", authority))
        self.assertFalse(p.official("https://www.soumu.go.jp/a.pdf", "東京都"))
        self.assertFalse(p.official("https://www.pref.kanagawa.jp/a.pdf", "総務省"))
        self.assertFalse(p.official("https://www.soumu.go.jp/a.pdf", "未登録"))

    def test_unknown_authority_and_absent_scope_rejected(self):
        reports, meta = make_data()
        altered = reports.decode("utf-8-sig").replace("東京都", "未登録").encode("utf-8-sig")
        with self.assertRaises(p.PublishError):
            p.parse_reports(altered)
        meta["scope"] = ["埼玉県", *meta["scope"]]
        meta["regions"]["埼玉県"] = 0
        with self.assertRaises(p.PublishError) as caught:
            p.validate_bytes(reports, encode_meta(meta))
        self.assertEqual("meta_counts_mismatch", caught.exception.code)

    def test_wrong_year_rejected_even_with_new_hash(self):
        reports, meta = make_data()
        reports = reports.replace(b",2025,", b",2024,")
        meta["reports_csv_sha256"] = p.sha256(reports)
        with self.assertRaisesRegex(p.PublishError, "対象外"):
            p.validate_bytes(reports, encode_meta(meta))

    def test_private_or_spoofed_url_rejected(self):
        for bad in ("http://198.51.100.24/pdf", "file:///archive/a.pdf", "https://pref.kanagawa.jp.evil.example/a.pdf",
                    "https://user:pass@www.pref.kanagawa.jp/a.pdf", "https://www.pref.kanagawa.jp:8080/a.pdf",
                    "https://www.pref.kanagawa.jp/\na.pdf"):
            with self.subTest(bad=bad):
                self.assertFalse(p.official(bad, "神奈川県"))

    def test_hash_mismatch(self):
        reports, meta = make_data()
        with self.assertRaises(p.PublishError) as caught:
            p.validate_bytes(reports + b"\n", encode_meta(meta))
        self.assertEqual("csv_hash_mismatch", caught.exception.code)

    def test_metadata_counts_and_extra_fields_rejected(self):
        reports, meta = make_data()
        for edit in ({"total": 3}, {"total": True}, {"regions": {"東京都": 2, "神奈川県": 0}},
                     {"private_path": "/archive/database/archive_catalog.sqlite3"}, {"missing_pages": 0}):
            with self.subTest(edit=edit), self.assertRaises(p.PublishError):
                p.validate_bytes(reports, encode_meta({**meta, **edit}))

    def test_additional_csv_column_rejected(self):
        reports, meta = make_data()
        reports = reports.replace(b"source_url\r\n", b"source_url,amount\r\n", 1)
        meta["reports_csv_sha256"] = p.sha256(reports)
        with self.assertRaises(p.PublishError) as caught:
            p.validate_bytes(reports, encode_meta(meta))
        self.assertEqual("csv_columns", caught.exception.code)

    def test_duplicate_and_zero_pages_rejected(self):
        reports, meta = make_data()
        rows = reports.decode("utf-8-sig").splitlines()
        for altered in (("\r\n".join(rows + [rows[1]]) + "\r\n").encode("utf-8-sig"),
                        reports.replace(b",2025,4,", b",2025,0,")):
            with self.assertRaises(p.PublishError):
                p.parse_reports(altered)

    def test_only_data_pair_required(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            expected = write_snapshot(folder)
            actual = p.validate_snapshot(folder)
            self.assertEqual(expected.reports, actual.reports)
            self.assertFalse((folder / "index.html").exists())

    def test_local_path_traversal_and_symlink_rejected(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            for value in ("../other/data/reports.csv", "/etc/passwd", "a/../b", "a\\b", None):
                with self.subTest(value=value), self.assertRaises(p.PublishError):
                    p.safe_path(root, value)
            write_snapshot(root)
            (root / "data/reports.csv").unlink()
            (root / "data/reports.csv").symlink_to("/etc/passwd")
            with self.assertRaises(p.PublishError):
                p.validate_snapshot(root)

    def test_current_pointer_matches_bytes(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            relative = "archive/political_finance_public/releases/test-snapshot"
            folder = root / relative
            sample = write_snapshot(folder)
            pointer = {
                "schema_version": 1, "kind": "political-finance-public-snapshot",
                "target_report_year": 2025, "scope": sample.meta["scope"], "snapshot_path": relative,
                "reports_csv_path": relative + "/data/reports.csv", "metadata_path": relative + "/data/meta.json",
                "total": sample.meta["total"], "regions": sample.meta["regions"],
                "files_sha256": {p.FILES[0]: p.sha256(sample.reports), p.FILES[1]: p.sha256(sample.metadata)},
            }
            current = root / "archive/political_finance_public/current.json"
            current.write_bytes(encode_meta(pointer))
            self.assertEqual(sample.reports, p.load_current_snapshot(root).reports)
            pointer["snapshot_path"] = "../../etc"
            current.write_bytes(encode_meta(pointer))
            with self.assertRaises(p.PublishError):
                p.load_current_snapshot(root)

    def test_token_permissions_and_no_symlink(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "token"
            path.write_text("some-private-token\n")
            path.chmod(0o600)
            self.assertEqual("some-private-token", p.read_token(path))
            path.chmod(0o644)
            with self.assertRaises(p.PublishError):
                p.read_token(path)
            path.chmod(0o600)
            alias = Path(temp) / "alias"
            alias.symlink_to(path)
            with self.assertRaises(p.PublishError):
                p.read_token(alias)


class PublishingTests(unittest.TestCase):
    def make_client(self, extra=False, *, date="2026-11-27T13:05:22.143992+09:00", old_metadata=False):
        reports, meta = make_data(extra, date=date)
        if old_metadata:
            meta = {"updated_at": date, "total": meta["total"], "regions": meta["regions"], "missing_page_count": 1}
        return MemoryGitHub(reports, encode_meta(meta))

    def test_atomic_two_file_commit_preserves_other_files(self):
        client = self.make_client(old_metadata=True)
        result = p.publish_snapshot(client, snapshot(extra=True))
        self.assertEqual("repository_updated", result["state"])
        self.assertEqual(1, sum(method == "PATCH" for method, _, _ in client.requests))
        tree_calls = [payload for method, path, payload in client.requests if path == "/git/trees"]
        self.assertEqual(set(p.FILES), {entry["path"] for entry in tree_calls[0]["tree"]})
        new_tree = client.trees[client.commits[client.branch_head]["tree"]]
        self.assertEqual(p.git_blob_sha(b"existing index"), new_tree["index.html"])
        self.assertEqual(p.git_blob_sha(b"other file"), new_tree["other.txt"])
        self.assertNotIn("do-not-log-this-token", json.dumps(result))

    def test_legacy_two_authorities_accept_mic_then_reject_rollback(self):
        client = self.make_client()
        result = p.publish_snapshot(client, snapshot(mic=True))
        self.assertEqual("repository_updated", result["state"])
        self.assertEqual(1, result["regions"]["総務省"])
        client.requests.clear()
        with self.assertRaises(p.PublishError) as caught:
            p.publish_snapshot(client, snapshot(date="2026-11-28T10:00:00+09:00"))
        self.assertEqual("public_rows_removed", caught.exception.code)
        self.assertFalse(any(method != "GET" for method, _, _ in client.requests))

    def test_future_prefecture_is_added_without_reconfiguration(self):
        client = self.make_client()
        result = p.publish_snapshot(client, snapshot(mic=True, additional_authority="大阪府"))
        self.assertEqual("repository_updated", result["state"])
        self.assertEqual(1, result["regions"]["大阪府"])

    def test_equal_csv_does_not_publish_only_new_timestamp(self):
        client = self.make_client()
        result = p.publish_snapshot(client, snapshot())
        self.assertEqual("unchanged", result["state"])
        self.assertFalse(any(method != "GET" for method, _, _ in client.requests))

    def test_old_metadata_upgraded_once_for_equal_csv(self):
        client = self.make_client(old_metadata=True)
        self.assertEqual("repository_updated", p.publish_snapshot(client, snapshot())["state"])
        client.requests.clear()
        self.assertEqual("unchanged", p.publish_snapshot(client, snapshot())["state"])
        self.assertFalse(any(method != "GET" for method, _, _ in client.requests))

    def test_previously_published_url_cannot_disappear(self):
        client = self.make_client(extra=True)
        old_head = client.branch_head
        with self.assertRaises(p.PublishError) as caught:
            p.publish_snapshot(client, snapshot())
        self.assertEqual("public_rows_removed", caught.exception.code)
        self.assertEqual(old_head, client.branch_head)
        self.assertFalse(any(method != "GET" for method, _, _ in client.requests))

    def test_same_rowcount_cannot_hide_removed_url(self):
        client = self.make_client()
        data, meta = make_data()
        data = data.replace(b"/two.pdf", b"/different.pdf")
        meta["reports_csv_sha256"] = p.sha256(data)
        with self.assertRaises(p.PublishError) as caught:
            p.publish_snapshot(client, p.validate_bytes(data, encode_meta(meta)))
        self.assertEqual("public_rows_removed", caught.exception.code)

    def test_older_timestamp_for_changed_data_rejected(self):
        client = self.make_client(date="2026-11-28T13:00:00+09:00")
        with self.assertRaises(p.PublishError) as caught:
            p.publish_snapshot(client, snapshot(extra=True))
        self.assertEqual("stale_snapshot", caught.exception.code)
        self.assertFalse(any(method != "GET" for method, _, _ in client.requests))

    def test_concurrent_head_change_does_not_overwrite(self):
        client = self.make_client()
        client.concurrent_change = True
        with self.assertRaises(p.PublishError) as caught:
            p.publish_snapshot(client, snapshot(extra=True))
        self.assertEqual("branch_changed", caught.exception.code)
        self.assertEqual("3" * 40, client.branch_head)
        self.assertFalse(any(method == "PATCH" for method, _, _ in client.requests))

    def test_fast_forward_rejection_leaves_existing_branch(self):
        client = self.make_client()
        client.reject_patch = True
        old_head = client.branch_head
        with self.assertRaises(p.GitHubError):
            p.publish_snapshot(client, snapshot(extra=True))
        self.assertEqual(old_head, client.branch_head)
        patch_call = [payload for method, _, payload in client.requests if method == "PATCH"][0]
        self.assertIs(False, patch_call["force"])

    def test_post_push_read_failure_is_not_reported_success(self):
        client = self.make_client()
        client.fail_verify = True
        with self.assertRaises(p.GitHubError):
            p.publish_snapshot(client, snapshot(extra=True))
        self.assertTrue(client.has_patched)
        client.fail_verify = False
        self.assertEqual("unchanged", p.publish_snapshot(client, snapshot(extra=True))["state"])

    def test_partial_remote_pair_rejected(self):
        client = MemoryGitHub(snapshot().reports, None)
        with self.assertRaises(p.PublishError) as caught:
            p.publish_snapshot(client, snapshot(extra=True))
        self.assertEqual("remote_pair_incomplete", caught.exception.code)
        self.assertFalse(any(method != "GET" for method, _, _ in client.requests))

    def test_repository_and_branch_guard(self):
        with self.assertRaises(p.PublishError):
            p.GitHub("private", repository="someone/else")
        for branch in ("../main", "main.lock", "main\r\n", "refs//main", ".hidden"):
            with self.subTest(branch=branch), self.assertRaises(p.PublishError):
                p.GitHub("private", branch=branch)

    def test_failed_run_status_does_not_contain_token(self):
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            write_snapshot(folder / "snapshot", extra=True)
            token = folder / "token"
            token.write_text("do-not-log-this-token")
            token.chmod(0o600)
            config = {"archive_root": str(folder), "token_file": str(token), "status_file": str(folder / "state.json")}
            with patch.object(p, "GitHub", side_effect=p.GitHubError(403)):
                result = p.run_once(config, folder / "snapshot")
            self.assertFalse(result["ok"])
            self.assertEqual("github_http_error", result["code"])
            raw = (folder / "state.json").read_text()
            self.assertNotIn("do-not-log-this-token", raw)
            self.assertEqual("error", json.loads(raw)["state"])

    def test_http_error_body_and_token_are_not_exposed(self):
        client = p.GitHub("never-expose-this-token")
        error = urllib.error.HTTPError("https://api.github.com/", 403,
                                       "never-expose-this-token", {}, io.BytesIO(b"secret body"))
        with patch.object(client._opener, "open", side_effect=error):
            with self.assertRaises(p.GitHubError) as caught:
                client.head()
        self.assertEqual(403, caught.exception.status)
        self.assertNotIn("never-expose", str(caught.exception))
        self.assertNotIn("secret body", str(caught.exception))

    def test_redirect_is_rejected_before_auth_can_be_forwarded(self):
        with self.assertRaises(p.GitHubError) as caught:
            p.NoRedirect().redirect_request(None, None, 302, "redirect", {}, "https://untrusted.example/")
        self.assertEqual(302, caught.exception.status)

    def test_remote_blob_corruption_is_detected(self):
        client = self.make_client()
        sha = client.trees["1" * 40][p.FILES[0]]
        client.blobs[sha] = b"corrupt response"
        with self.assertRaises(p.PublishError) as caught:
            p.publish_snapshot(client, snapshot(extra=True))
        self.assertEqual("remote_file_invalid", caught.exception.code)
        self.assertFalse(any(method != "GET" for method, _, _ in client.requests))


class OfficialIndexFallbackTests(unittest.TestCase):
    def client(self, current, fallback):
        return MemoryGitHub(current.reports, current.metadata,
                            index_reports=fallback.reports, index_metadata=fallback.metadata)

    def published(self, client):
        return p.validate_bytes(client.file(client.branch_head, p.FILES[0]),
                                client.file(client.branch_head, p.FILES[1]))

    def test_retains_only_validated_index_rows_and_recomputes_metadata(self):
        current = snapshot(mic=True)
        fallback = snapshot_rows(snapshot_records(current)[-1:])
        client = self.client(current, fallback)
        base = client.branch_head
        incoming = snapshot(extra=True, date="2026-11-28T11:00:00+09:00")
        result = p.publish_snapshot(client, incoming)
        published = self.published(client)
        self.assertEqual("repository_updated", result["state"])
        self.assertEqual(4, published.meta["total"])
        self.assertEqual({"東京都": 1, "神奈川県": 2, "総務省": 1}, published.meta["regions"])
        self.assertEqual(2, published.meta["missing_pages"])
        self.assertEqual(incoming.meta["updated_at"], published.meta["updated_at"])
        self.assertEqual(set(p.META_KEYS), set(published.meta))
        self.assertEqual(published.csv_sha256, result["reports_csv_sha256"])
        for path in p.OFFICIAL_INDEX_FILES:
            reads = [suffix for method, suffix, _ in client.requests
                     if method == "GET" and suffix.startswith("/contents/" + path + "?")]
            self.assertEqual(["/contents/" + path + "?ref=" + base], reads)
        tree_writes = [body for method, path, body in client.requests if method == "POST" and path == "/git/trees"]
        self.assertEqual(set(p.FILES), {r["path"] for r in tree_writes[0]["tree"]})
        self.assertEqual(fallback.reports, client.file(client.branch_head, p.OFFICIAL_INDEX_FILES[0]))
        self.assertEqual(fallback.metadata, client.file(client.branch_head, p.OFFICIAL_INDEX_FILES[1]))

    def test_fallback_preserves_known_public_pages_until_nas_has_value(self):
        original = snapshot_records(snapshot(mic=True))
        original[-1]["pages"] = "27"
        current = snapshot_rows(original)
        index_row = dict(original[-1], pages="")
        fallback = snapshot_rows([index_row])
        for nas_has_row in (False, True):
            with self.subTest(nas_has_row=nas_has_row):
                client = self.client(current, fallback)
                incoming = snapshot(extra=True, mic=nas_has_row, date="2026-11-28T11:00:00+09:00")
                p.publish_snapshot(client, incoming)
                published = self.published(client)
                mic = next(r for r in snapshot_records(published) if r["authority"] == "総務省")
                self.assertEqual("27", mic["pages"])
                self.assertEqual(1, published.meta["missing_pages"])

    def test_nas_values_overlay_index_and_current_values(self):
        current = snapshot(mic=True)
        index_row = dict(snapshot_records(current)[-1], pages="8", title="公式一覧の旧表記")
        fallback = snapshot_rows([index_row])
        records = snapshot_records(snapshot(extra=True, mic=True))
        records[-1]["pages"] = "12"
        records[-1]["title"] = "NASで更新された団体名"
        incoming = snapshot_rows(records, date="2026-11-28T11:00:00+09:00")
        client = self.client(current, fallback)
        p.publish_snapshot(client, incoming)
        mic = next(r for r in snapshot_records(self.published(client)) if r["authority"] == "総務省")
        self.assertEqual("12", mic["pages"])
        self.assertEqual("NASで更新された団体名", mic["title"])

    def test_known_index_page_count_is_used_when_nas_count_blank(self):
        current = snapshot(mic=True)
        fallback = snapshot_rows([dict(snapshot_records(current)[-1], pages="8")])
        client = self.client(current, fallback)
        p.publish_snapshot(client, snapshot(mic=True, date="2026-11-28T11:00:00+09:00"))
        mic = next(r for r in snapshot_records(self.published(client)) if r["authority"] == "総務省")
        self.assertEqual("8", mic["pages"])

    def test_ordinary_public_row_loss_still_stops_without_any_writes(self):
        current = snapshot(extra=True, mic=True)
        fallback = snapshot_rows(snapshot_records(current)[-1:])
        client = self.client(current, fallback)
        with self.assertRaises(p.PublishError) as caught:
            p.publish_snapshot(client, snapshot(date="2026-11-28T11:00:00+09:00"))
        self.assertEqual("public_rows_removed", caught.exception.code)
        self.assertFalse(any(method != "GET" for method, _, _ in client.requests))

    def test_partial_index_pair_stops(self):
        sample = snapshot()
        for reports, meta in ((sample.reports, None), (None, sample.metadata)):
            with self.subTest(csv_present=reports is not None):
                client = MemoryGitHub(sample.reports, sample.metadata,
                                      index_reports=reports, index_metadata=meta)
                with self.assertRaises(p.PublishError) as caught:
                    p.publish_snapshot(client, snapshot(extra=True))
                self.assertEqual("official_index_pair_incomplete", caught.exception.code)
                self.assertFalse(any(method != "GET" for method, _, _ in client.requests))

    def test_invalid_index_pair_stops_even_when_nas_contains_all_rows(self):
        sample = snapshot(mic=True)
        bad_year = sample.reports.replace(b",2025,", b",2024,")
        bad_year_meta = {**sample.meta, "reports_csv_sha256": p.sha256(bad_year)}
        for reports, meta in ((sample.reports + b"\n", sample.metadata),
                              (bad_year, encode_meta(bad_year_meta)),
                              (sample.reports, encode_meta({**sample.meta, "total": 999})),
                              (sample.reports, b"not-json")):
            with self.subTest(metadata=meta[:60]):
                client = MemoryGitHub(sample.reports, sample.metadata,
                                      index_reports=reports, index_metadata=meta)
                with self.assertRaises(p.PublishError) as caught:
                    p.publish_snapshot(client, snapshot(extra=True, mic=True))
                self.assertEqual("official_index_invalid", caught.exception.code)
                self.assertFalse(any(method != "GET" for method, _, _ in client.requests))

    def test_same_url_authority_or_year_conflict_rejected(self):
        sample = snapshot()
        for field, value in (("authority", "神奈川県"), ("report_year", "2024")):
            with self.subTest(field=field):
                rows = snapshot_records(sample)
                rows[0][field] = value
                stream = io.StringIO(newline="")
                writer = csv.DictWriter(stream, fieldnames=p.HEADERS)
                writer.writeheader()
                writer.writerows(rows)
                # This isolates the identity guard. The HTTP entry point also
                # rejects this content at the strict snapshot-validation gate.
                fallback = p.Snapshot(stream.getvalue().encode("utf-8-sig"), sample.metadata,
                                      sample.meta, sample.urls)
                with self.assertRaises(p.PublishError) as caught:
                    p.merge_official_index(sample, fallback, sample.reports)
                self.assertEqual("official_index_identity_conflict", caught.exception.code)

    def test_transient_index_read_error_is_not_treated_as_absent(self):
        current = snapshot()
        client = MemoryGitHub(current.reports, current.metadata)
        original = client.request
        def request(method, suffix, payload=None):
            if suffix.startswith("/contents/" + p.OFFICIAL_INDEX_FILES[0]):
                raise p.GitHubError(503)
            return original(method, suffix, payload)
        with patch.object(client, "request", side_effect=request), self.assertRaises(p.GitHubError):
            p.publish_snapshot(client, snapshot(extra=True))
        self.assertFalse(any(method != "GET" for method, _, _ in client.requests))

    def test_repeated_merge_does_not_create_timestamp_only_commit(self):
        current = snapshot(mic=True)
        fallback = snapshot_rows(snapshot_records(current)[-1:])
        client = self.client(current, fallback)
        p.publish_snapshot(client, snapshot(extra=True, date="2026-11-28T11:00:00+09:00"))
        client.requests.clear()
        result = p.publish_snapshot(client, snapshot(extra=True, date="2026-11-28T12:00:00+09:00"))
        self.assertEqual("unchanged", result["state"])
        self.assertFalse(any(method != "GET" for method, _, _ in client.requests))


if __name__ == "__main__":
    unittest.main()
