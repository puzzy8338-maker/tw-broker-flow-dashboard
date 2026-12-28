"""Regression tests for lossy Big5/CP950 decoding of broker source pages."""
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import broker_source as source


class BrokerEncodingTest(unittest.TestCase):
    def test_decode_traditional_chinese_without_loss(self):
        html = "<html>台積電 聯發科 世芯-KY 健策 日月光投控</html>"
        for enc in ("utf-8", "utf-8-sig", "cp950", "big5"):
            with self.subTest(encoding=enc):
                self.assertEqual(source._decode_response_content(html.encode(enc)), html)

    def test_invalid_bytes_are_not_silently_discarded(self):
        with self.assertRaises(UnicodeDecodeError):
            source._decode_response_content(b"\xff")

    def test_moneydj_stock_names_survive_parsing(self):
        html = """<table><tr><th>券商名稱</th><th>買進金額</th><th>賣出金額</th><th>差額</th></tr>
        <tr><td>2330台積電</td><td>25000</td><td>10000</td><td>15000</td></tr>
        <tr><td>3711日月光投控</td><td>30000</td><td>10000</td><td>20000</td></tr>
        <tr><td><!-- GenLink2stk('AS3653','健策'); --></td><td>30000</td><td>15000</td><td>15000</td></tr>
        </table>"""
        # MoneyDJ can serve the stock code/name as direct text; verify both
        # direct display names and the source's JavaScript label formatter.
        parsed = source.parse_moneydj_broker_rank_table(
            source._decode_response_content(html.encode("cp950")))
        names = dict(zip(parsed["股票代碼"], parsed["股票"]))
        self.assertEqual(names["2330"], "台積電(2330)")
        self.assertEqual(names["3711"], "日月光投控(3711)")
        label = source._decode_response_content("GenLink2stk('AS3653','健策');".encode("cp950"))
        self.assertEqual(source._format_stock_display_name(label), "健策(3653)")

    def test_histock_uses_response_bytes_not_guessed_encoding(self):
        html = "<html>健策(3653)</html>"
        response = Mock(status_code=200, content=html.encode("cp950"), text="corrupted")
        with patch.object(source.requests, "get", return_value=response):
            self.assertEqual(source.fetch_with_retries("https://histock.tw/", {}, max_retries=1), html)


if __name__ == "__main__":
    unittest.main()
