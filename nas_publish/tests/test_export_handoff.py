import csv
import fcntl
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import export_handoff
import publisher


class HandoffTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.root = self.base / "archive"
        (self.root / "database").mkdir(parents=True)
        self.reports = self.base / "reports"
        self.reports.mkdir()
        self.output = self.reports / "finance_public_all_2025.zip"
        with sqlite3.connect(self.root / "database/archive_catalog.sqlite3") as db:
            db.execute("CREATE TABLE finance_documents_v1(title,authority,report_year,url,source_page,sha256,status)")
            db.executemany("INSERT INTO finance_documents_v1 VALUES(?,?,?,?,?,?,?)", [
                ("東京", "東京都", 2025, "https://www.senkyo.metro.tokyo.lg.jp/a.pdf", "", "a", "done"),
                ("総務省", "総務省", 2025, "https://www.soumu.go.jp/b.pdf", "", "b", "done"),
                ("過年度", "東京都", 2024, "https://www.senkyo.metro.tokyo.lg.jp/c.pdf", "", "c", "done"),
                ("未取得", "東京都", 2025, "https://www.senkyo.metro.tokyo.lg.jp/d.pdf", "", "d", "pending"),
            ])
        with sqlite3.connect(self.root / "database/finance_page_count.sqlite3") as db:
            db.execute("CREATE TABLE page_counts(sha256,authority,pages,status)")
            db.execute("INSERT INTO page_counts VALUES('a','東京都',4,'done')")

    def tearDown(self):
        self.temp.cleanup()

    def test_real_databases_export_only_public_data_with_verified_hashes(self):
        before = {p: p.read_bytes() for p in (self.root / "database").iterdir()}
        with patch.object(publisher, "GitHub") as github:
            result = export_handoff.export_handoff(self.root, self.output)
        github.assert_not_called()
        self.assertEqual(before, {p: p.read_bytes() for p in before})
        self.assertEqual(result["regions"], {"東京都": 1, "総務省": 1})
        self.assertEqual(result["total"], 2)
        self.assertEqual(result["publication_status"], "not_published")
        self.assertEqual(result["zip_sha256"], hashlib.sha256(self.output.read_bytes()).hexdigest())
        with zipfile.ZipFile(self.output) as archive:
            self.assertEqual(archive.namelist(), ["data/reports.csv", "data/meta.json"])
            reports, metadata = (archive.read(n) for n in archive.namelist())
            publisher.validate_bytes(reports, metadata)
            self.assertEqual(result["reports_csv_sha256"], hashlib.sha256(reports).hexdigest())
            rows = list(csv.DictReader(io.StringIO(reports.decode("utf-8-sig"))))
            self.assertEqual({r["authority"]: r["pages"] for r in rows}, {"東京都": "4", "総務省": ""})
        status = self.reports / "finance_public_all_2025_status.json"
        self.assertEqual(json.loads(status.read_text()), result)
        self.assertEqual(stat.S_IMODE(self.output.stat().st_mode), 0o644)
        self.assertEqual(stat.S_IMODE(status.stat().st_mode), 0o644)
        self.assertEqual({p.name for p in self.reports.iterdir()}, {self.output.name, status.name})

    def test_validation_failure_preserves_previous_handoff_and_cleans_temporaries(self):
        export_handoff.export_handoff(self.root, self.output)
        before = {p.name: p.read_bytes() for p in self.reports.iterdir()}
        with patch.object(publisher, "validate_snapshot", side_effect=publisher.PublishError("hash", "bad")):
            with self.assertRaises(publisher.PublishError):
                export_handoff.export_handoff(self.root, self.output)
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.reports.iterdir()})

    def test_export_failure_does_not_create_output(self):
        (self.root / "database/finance_page_count.sqlite3").unlink()
        with self.assertRaises(sqlite3.Error):
            export_handoff.export_handoff(self.root, self.output)
        self.assertEqual(list(self.reports.iterdir()), [])

    def test_destination_and_status_symlinks_are_rejected(self):
        outside = self.base / "outside"
        outside.write_text("preserve")
        for target in (self.output, self.reports / "finance_public_all_2025_status.json"):
            target.symlink_to(outside)
            with self.assertRaises(ValueError):
                export_handoff.export_handoff(self.root, self.output)
            target.unlink()
        self.assertEqual(outside.read_text(), "preserve")

    def test_symlink_parent_and_traversal_are_rejected(self):
        link = self.base / "linked_reports"
        link.symlink_to(self.reports, target_is_directory=True)
        for output in (str(link / "out.zip"), str(self.reports) + "/../out.zip", "out.zip"):
            with self.assertRaises((ValueError, OSError)):
                export_handoff.export_handoff(self.root, output)
        self.assertEqual(list(self.reports.iterdir()), [])

    def test_repeat_export_retains_only_one_zip_and_optional_status(self):
        for _ in range(2):
            export_handoff.export_handoff(self.root, self.output, write_status=False)
        self.assertEqual([p.name for p in self.reports.iterdir()], [self.output.name])

    def test_concurrent_handoff_is_refused_before_export(self):
        import os
        descriptor = os.open(self.reports, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with patch.object(export_handoff.export_data, "export") as export:
                with self.assertRaises(BlockingIOError):
                    export_handoff.export_handoff(self.root, self.output)
            export.assert_not_called()
            self.assertEqual(list(self.reports.iterdir()), [])
        finally:
            os.close(descriptor)


if __name__ == "__main__":
    unittest.main()
