from __future__ import annotations

import http.client
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from wos_filter.cache import JsonlAuditLog, ResultCache
from wos_filter.deepseek import (
    ABSTRACT_OMITTED_NOTE,
    FALLBACK_MAX_TOKENS,
    INITIAL_MAX_TOKENS,
    DeepSeekClient,
)
from wos_filter.file_drop import expand_txt_inputs
from wos_filter.models import Classification, WosRecord
from wos_filter.wos import build_citespace_text, deduplicate, parse_wos_file
from wos_filter.year_filter import format_year_range, parse_year_range, partition_records_by_year


SAMPLE = """FN Clarivate Web of Science
VR 1.0
PT J
AU Zhang, A
   Li, B
TI Artificial intelligence in higher education
   and student support
SO JOURNAL OF TESTS
AB This study investigates AI-assisted learning.
DE artificial intelligence
   higher education
PY 2025
DI 10.1000/TEST.1
UT WOS:0001
CR Smith J, 2020, TEST J, V1, P1
ER

PT J
AU Zhang, A
TI Artificial intelligence in higher education
SO JOURNAL OF TESTS
DE artificial intelligence
   higher education
PY 2025
DI https://doi.org/10.1000/test.1
UT WOS:0002
ER

PT J
AU Wang, C
TI Medical imaging systems
SO ANOTHER JOURNAL
PY 2024
UT WOS:0003
ER

EF
"""


class FakeHttpResponse:
    def __init__(self, raw: str) -> None:
        self.raw = raw

    def __enter__(self) -> "FakeHttpResponse":
        return self

    def __exit__(self, exc_type, exc_value, traceback) -> None:
        return None

    def read(self) -> bytes:
        return self.raw.encode("utf-8")


def deepseek_api_response(*, finish_reason: str = "stop") -> str:
    content = json.dumps({
        "record_id": "WOS:1",
        "decision": "relevant",
        "confidence": 0.9,
        "reason": "题名和关键词符合主题",
        "evidence": ["AI in education"],
    }, ensure_ascii=False)
    return json.dumps({
        "choices": [{"finish_reason": finish_reason, "message": {"content": content}}]
    }, ensure_ascii=False)


class CoreTests(unittest.TestCase):
    def test_expand_dropped_txt_files_and_folders(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            first = root / "文献 1.txt"
            first.write_text("first", encoding="utf-8")
            nested = root / "nested"
            nested.mkdir()
            second = nested / "SECOND.TXT"
            second.write_text("second", encoding="utf-8")
            ignored = root / "notes.csv"
            ignored.write_text("ignored", encoding="utf-8")
            missing = root / "missing.txt"

            accepted, warnings = expand_txt_inputs([first, root, ignored, missing])

        self.assertEqual(accepted, [str(first.resolve()), str(second.resolve())])
        self.assertEqual(len(warnings), 2)
        self.assertTrue(any("不是 TXT" in warning for warning in warnings))
        self.assertTrue(any("路径不存在" in warning for warning in warnings))

    def test_parse_multiline_and_deduplicate(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "savedrecs.txt"
            path.write_text(SAMPLE, encoding="utf-8")
            parsed = parse_wos_file(path)
        self.assertEqual(len(parsed.records), 3)
        self.assertEqual(parsed.records[0].values("AU"), ["Zhang, A", "Li, B"])
        self.assertIn("higher education", parsed.records[0].text("DE"))
        self.assertEqual(parsed.records[0].title, "Artificial intelligence in higher education and student support")
        unique, logs = deduplicate(parsed.records)
        self.assertEqual(len(unique), 2)
        self.assertEqual(len(logs), 1)
        self.assertEqual(unique[0].record_id, "WOS:0001")

    def test_citespace_preserves_record_blocks(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "savedrecs.txt"
            path.write_text(SAMPLE, encoding="utf-8")
            parsed = parse_wos_file(path)
        output = build_citespace_text(parsed.header, [parsed.records[0], parsed.records[2]])
        self.assertEqual(output.count("PT J"), 2)
        self.assertEqual(output.count("\nEF\n"), 1)
        self.assertIn("CR Smith J, 2020", output)
        self.assertNotIn("WOS:0002", output)

    def test_deepseek_retries_connection_reset(self) -> None:
        record = WosRecord(
            fields={"TI": ["AI in education"], "UT": ["WOS:1"]},
            raw_block="PT J\nTI AI in education\nER",
            source_file="x.txt",
            source_index=1,
        )
        responses = [
            ConnectionResetError(10054, "remote host reset the connection"),
            FakeHttpResponse(deepseek_api_response()),
        ]
        with (
            patch("wos_filter.deepseek.urllib.request.urlopen", side_effect=responses) as urlopen,
            patch("wos_filter.deepseek.time.sleep"),
        ):
            result = DeepSeekClient(api_key="sk-test", retries=1).classify(
                record, "TS=(AI AND education)"
            )

        self.assertEqual(urlopen.call_count, 2)
        self.assertEqual(result.decision, "relevant")

    def test_deepseek_max_token_fallback_is_preserved(self) -> None:
        record = WosRecord(
            fields={
                "TI": ["AI in education"],
                "AB": ["A long abstract that is removed only on the final fallback."],
                "DE": ["AI"],
                "UT": ["WOS:1"],
            },
            raw_block="PT J\nTI AI in education\nER",
            source_file="x.txt",
            source_index=1,
        )
        responses = [
            FakeHttpResponse(deepseek_api_response(finish_reason="length")),
            FakeHttpResponse(deepseek_api_response(finish_reason="length")),
            FakeHttpResponse(deepseek_api_response()),
        ]

        with patch("wos_filter.deepseek.urllib.request.urlopen", side_effect=responses) as urlopen:
            result = DeepSeekClient(api_key="sk-test", retries=0).classify(record, "TS=(AI AND education)")

        payloads = [json.loads(call.args[0].data.decode("utf-8")) for call in urlopen.call_args_list]
        self.assertEqual(urlopen.call_count, 3)
        self.assertEqual((payloads[0]["reasoning_effort"], payloads[0]["max_tokens"]), ("high", INITIAL_MAX_TOKENS))
        self.assertEqual((payloads[1]["reasoning_effort"], payloads[1]["max_tokens"]), ("low", FALLBACK_MAX_TOKENS))
        self.assertEqual((payloads[2]["reasoning_effort"], payloads[2]["max_tokens"]), ("low", FALLBACK_MAX_TOKENS))
        final_record = json.loads(payloads[2]["messages"][1]["content"].split("\n", 1)[1])["record"]
        self.assertEqual(final_record["abstract"], "")
        self.assertIn(ABSTRACT_OMITTED_NOTE, result.missing_information)

    def test_year_range_validation_and_formatting(self) -> None:
        self.assertEqual(parse_year_range("", ""), (None, None))
        self.assertEqual(parse_year_range("2015", ""), (2015, None))
        self.assertEqual(parse_year_range("", "2024"), (None, 2024))
        self.assertEqual(parse_year_range("2015", "2024"), (2015, 2024))
        self.assertEqual(format_year_range(2015, 2024), "2015–2024 年")
        self.assertEqual(format_year_range(2015, None), "2015 年及以后")
        self.assertEqual(format_year_range(None, 2024), "2024 年及以前")
        with self.assertRaisesRegex(ValueError, "四位数字"):
            parse_year_range("15", "2024")
        with self.assertRaisesRegex(ValueError, "不能晚于"):
            parse_year_range("2025", "2024")

    def test_year_partition_keeps_unknown_years_for_screening(self) -> None:
        records = [
            WosRecord(
                fields={"TI": ["Old"], "PY": ["2014"], "UT": ["WOS:OLD"]},
                raw_block="PT J\nTI Old\nPY 2014\nER", source_file="x.txt", source_index=1,
            ),
            WosRecord(
                fields={"TI": ["Current"], "PY": ["2020"], "UT": ["WOS:CURRENT"]},
                raw_block="PT J\nTI Current\nPY 2020\nER", source_file="x.txt", source_index=2,
            ),
            WosRecord(
                fields={"TI": ["Unknown"], "UT": ["WOS:UNKNOWN"]},
                raw_block="PT J\nTI Unknown\nER", source_file="x.txt", source_index=3,
            ),
        ]

        included, excluded, unknown = partition_records_by_year(records, 2015, 2024)

        self.assertEqual([record.record_id for record in included], ["WOS:CURRENT", "WOS:UNKNOWN"])
        self.assertEqual([(record.record_id, year) for record, year in excluded], [("WOS:OLD", 2014)])
        self.assertEqual([record.record_id for record in unknown], ["WOS:UNKNOWN"])


if __name__ == "__main__":
    unittest.main()
