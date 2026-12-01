"""O cache PassMark só é gravado quando a página traz uma lista real."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from urllib.error import URLError

from src.modules.bidding.passmark_sync import parse_cpu_list_html, sync_passmark_cache

_SAMPLE = """
<tr id="cpu5865"><td><a href="/cpu_lookup.php?cpu=Intel+Core+i5-14600&amp;id=5865">Intel Core i5-14600</a></td><td>35,746</td><td>451</td></tr>
<tr id="cpu1"><td><a href="/cpu_lookup.php?cpu=AMD+Ryzen+7+7700&amp;id=1">AMD Ryzen 7 7700</a></td><td>34,000</td></tr>
"""


class PassmarkSyncTests(unittest.TestCase):
    def test_parse_reads_the_cpu_mark_column(self) -> None:
        table = parse_cpu_list_html(_SAMPLE * 30)
        self.assertEqual(table["Intel Core i5-14600"], 35746)
        self.assertEqual(table["AMD Ryzen 7 7700"], 34000)

    def test_failed_download_keeps_the_previous_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "passmark_cpu_list.json"
            path.write_text(json.dumps({"Intel Core i5-14600": 35746}), encoding="utf-8")

            def _boom(url: str, timeout: float) -> str:
                raise URLError("offline")

            result = sync_passmark_cache(path=path, fetcher=_boom, minimum_rows=1)
            self.assertFalse(result["ok"])
            self.assertIn("mantido", str(result["message"]))
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["Intel Core i5-14600"], 35746)

    def test_short_page_does_not_replace_the_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "passmark_cpu_list.json"
            path.write_text("{}", encoding="utf-8")
            result = sync_passmark_cache(
                path=path,
                fetcher=lambda url, timeout: _SAMPLE,
                minimum_rows=50,
            )
            self.assertFalse(result["ok"])
            self.assertEqual(path.read_text(encoding="utf-8"), "{}")


if __name__ == "__main__":
    unittest.main()
