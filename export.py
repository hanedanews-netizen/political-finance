#!/usr/bin/env python3
"""Compatibility entry point for the shared 2025 public-data exporter.

Usage remains ``python export.py [output]`` with FINANCE_ROOT (default /archive).
The shared exporter also accepts ``--root``. Keep this file together with the
repository's nas_publish directory; it generates local CSV and metadata only.
"""
from pathlib import Path
import runpy
import sys


def main() -> None:
    source = Path(__file__).resolve().parent / "nas_publish"
    required = ("export_data.py", "sources.py", "authorities.json")
    if any(not (source / name).is_file() for name in required):
        raise SystemExit(
            "公開CSV生成プログラムが不足しています。export.py と同じ階層に "
            "nas_publish フォルダ（export_data.py・sources.py・authorities.json）を配置してください。"
        )
    sys.path.insert(0, str(source))
    try:
        runpy.run_path(str(source / "export_data.py"), run_name="__main__")
    finally:
        sys.path.pop(0)


if __name__ == "__main__":
    main()
