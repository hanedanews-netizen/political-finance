import csv
import datetime as dt
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import service


class ServiceIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "database").mkdir()
        catalog = sqlite3.connect(self.root / "database/archive_catalog.sqlite3")
        catalog.execute("CREATE TABLE finance_documents_v1(title,authority,report_year,url,source_page,sha256,status)")
        rows = [
            ("東京対象", "東京都", 2025, "https://www.senkyo.metro.tokyo.lg.jp/a.pdf", "", "a", "done"),
            ("神奈川対象", "神奈川県", 2025, "https://www.pref.kanagawa.jp/b.pdf", "", "b", "done"),
            ("旧年対象外", "東京都", 2024, "https://www.senkyo.metro.tokyo.lg.jp/c.pdf", "", "c", "done"),
            ("総務省対象", "総務省", 2025, "https://www.soumu.go.jp/d.pdf", "", "d", "done"),
            ("総務省旧年対象外", "総務省", 2024, "https://www.soumu.go.jp/old.pdf", "", "old", "done"),
            ("未取得", "東京都", 2025, "https://www.senkyo.metro.tokyo.lg.jp/e.pdf", "", "e", "pending"),
        ]
        catalog.executemany("INSERT INTO finance_documents_v1 VALUES(?,?,?,?,?,?,?)", rows)
        catalog.commit()
        catalog.close()
        counts = sqlite3.connect(self.root / "database/finance_page_count.sqlite3")
        counts.execute("CREATE TABLE page_counts(sha256,authority,pages,status)")
        counts.execute("INSERT INTO page_counts VALUES('a','東京都',4,'done')")
        counts.commit()
        counts.close()
        self.config = dict(archive_root=str(self.root), token_file=str(self.root / "token"),
                           status_file=str(self.root / "logs/status.json"),
                           repository=service.publisher.REPOSITORY, branch="main",
                           interval_seconds=3600)

    def tearDown(self):
        self.tmp.cleanup()

    def test_export_reads_only_expected_scope_and_preserves_databases(self):
        paths = list((self.root / "database").glob("*.sqlite3"))
        before = {p: p.read_bytes() for p in paths}
        result = service.preflight(self.root)
        self.assertEqual(result["total"], 3)
        self.assertEqual(result["regions"], {"東京都": 1, "神奈川県": 1, "総務省": 1})
        self.assertEqual(result["missing_pages"], 2)
        self.assertEqual(before, {p: p.read_bytes() for p in paths})

    def test_future_prefecture_downloads_appear_automatically(self):
        catalog = sqlite3.connect(self.root / "database/archive_catalog.sqlite3")
        catalog.executemany("INSERT INTO finance_documents_v1 VALUES(?,?,?,?,?,?,?)", [
            ("千葉対象", "千葉県", 2025, "https://www.pref.chiba.lg.jp/new.pdf", "", "chiba", "done"),
            ("埼玉未取得", "埼玉県", 2025, "https://www.pref.saitama.lg.jp/pending.pdf", "", "saitama", "pending"),
            ("大阪旧年", "大阪府", 2024, "https://www.pref.osaka.lg.jp/old.pdf", "", "osaka", "done"),
        ])
        catalog.commit()
        catalog.close()
        with tempfile.TemporaryDirectory() as temporary:
            snapshot = service.generate(self.root, Path(temporary))
        self.assertEqual(snapshot.meta["total"], 4)
        self.assertEqual(snapshot.meta["scope"], ["千葉県", "東京都", "神奈川県", "総務省"])
        self.assertNotIn("埼玉県", snapshot.meta["regions"])
        rows = list(csv.DictReader(io.StringIO(snapshot.reports.decode("utf-8-sig"))))
        self.assertEqual("", next(row["pages"] for row in rows if row["authority"] == "総務省"))
        self.assertEqual("", next(row["pages"] for row in rows if row["authority"] == "千葉県"))

    def test_unknown_authority_and_wrong_official_host_stop_export(self):
        for authority, url in (("未登録", "https://www.soumu.go.jp/x.pdf"),
                               ("総務省", "https://www.pref.kanagawa.jp/x.pdf")):
            with self.subTest(authority=authority):
                catalog = sqlite3.connect(self.root / "database/archive_catalog.sqlite3")
                catalog.execute("INSERT INTO finance_documents_v1 VALUES(?,?,?,?,?,?,?)",
                                ("不正対象", authority, 2025, url, "", "bad", "done"))
                catalog.commit()
                catalog.close()
                with self.assertRaises(ValueError):
                    service.preflight(self.root)
                catalog = sqlite3.connect(self.root / "database/archive_catalog.sqlite3")
                catalog.execute("DELETE FROM finance_documents_v1 WHERE sha256='bad'")
                catalog.commit()
                catalog.close()

    def test_repository_update_is_not_marked_published_until_hash_matches(self):
        with patch.object(service.publisher, "read_token", return_value="secret"), \
             patch.object(service.publisher, "GitHub"), \
             patch.object(service.publisher, "publish_snapshot", return_value={
                 "state": "repository_updated", "reports_csv_sha256": "a" * 64}), \
             patch.object(service, "public_matches", return_value=False), \
             patch("builtins.print"):
            result = service.cycle(self.config, threading.Event(), verify_seconds=0)
        self.assertEqual(result["publication_state"], "awaiting_pages")
        self.assertNotIn("published_checked_at", result)
        with patch.object(service.publisher, "read_token", return_value="secret"), \
             patch.object(service.publisher, "GitHub"), \
             patch.object(service.publisher, "publish_snapshot", return_value={
                 "state": "unchanged", "reports_csv_sha256": "a" * 64}), \
             patch.object(service, "public_matches", return_value=True), \
             patch("builtins.print"):
            result = service.cycle(self.config, threading.Event(), verify_seconds=0)
        self.assertEqual(result["publication_state"], "published")
        self.assertIn("published_checked_at", result)

    def test_export_failure_does_not_touch_github(self):
        (self.root / "database/finance_page_count.sqlite3").unlink()
        with patch.object(service.publisher, "GitHub") as github, patch("builtins.print"):
            result = service.cycle(self.config, threading.Event(), verify_seconds=0)
        self.assertEqual(result["code"], "export_error")
        github.assert_not_called()

    def test_live_verification_uses_published_merged_hash(self):
        merged_hash = "b" * 64
        with patch.object(service.publisher, "read_token", return_value="secret"), \
             patch.object(service.publisher, "GitHub"), \
             patch.object(service.publisher, "publish_snapshot", return_value={
                 "state": "repository_updated", "reports_csv_sha256": merged_hash}), \
             patch.object(service, "public_matches", return_value=True) as verify, \
             patch("builtins.print"):
            result = service.cycle(self.config, threading.Event(), verify_seconds=0)
        verify.assert_called_once_with(merged_hash)
        self.assertEqual("published", result["publication_state"])
        self.assertEqual(merged_hash, result["reports_csv_sha256"])

    def test_public_verification_requires_matching_metadata_without_credentials(self):
        with tempfile.TemporaryDirectory() as temporary:
            snapshot = service.generate(self.root, Path(temporary))
        requests = []
        bad_meta = json.loads(snapshot.metadata)
        bad_meta["total"] += 1
        def fake_open(req, **kwargs):
            requests.append(req)
            return io.BytesIO(snapshot.reports if "/reports.csv?" in req.full_url
                              else json.dumps(bad_meta).encode())
        with patch.object(service.urllib.request, "urlopen", side_effect=fake_open):
            self.assertFalse(service.public_matches(snapshot.csv_sha256))
        self.assertEqual(len(requests), 2)
        self.assertTrue(all(not r.has_header("Authorization") for r in requests))

    def test_unexpected_error_does_not_disclose_token(self):
        with patch.object(service.publisher, "read_token", side_effect=RuntimeError("SECRET-TOKEN")), \
             patch("builtins.print"):
            result = service.cycle(self.config, threading.Event(), verify_seconds=0)
        self.assertEqual(result["code"], "unexpected_error")
        self.assertNotIn("SECRET-TOKEN", Path(self.config["status_file"]).read_text())


if __name__ == "__main__":
    unittest.main()
