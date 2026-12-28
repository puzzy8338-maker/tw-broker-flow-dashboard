import io
import sys
import unittest
from unittest.mock import Mock
from pathlib import Path

import pandas as pd
from openpyxl import Workbook, load_workbook
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import broker_source as source
from history import COLS, RANK_COLS, BUY, SELL, ranks_from_xlsx
from security_codes import parse_stock, display_name, normalize_code, recover_legacy
from migrate_security_codes import migrate_trades, migrate_rank, official_catalog

MASTER = {"2330":"台積電", "3673":"TPK-KY", "00905":"FT臺灣Smart",
          "00631L":"元大台灣50正2", "00632R":"元大台灣50反1",
          "00981A":"主動統一台股增長", "00981B":"第一金優選非投債",
          "2887":"台新新光金", "2887I":"台新新光辛特", "00679B":"元大美債20年"}

class SecurityCodeTest(unittest.TestCase):
    def test_official_isin_catalog_preserves_full_codes(self):
        html = """<table><tr><th>有價證券代號及名稱</th><th>ISIN</th></tr>
        <tr><td>00631L　元大台灣50正2</td><td>TW00000631L8</td></tr>
        <tr><td>00981A　主動統一台股增長</td><td>TW00000981A0</td></tr></table>"""
        fake=Mock()
        fake.requests.get.return_value.content=html.encode("cp950")
        fake._decode_response_content.side_effect=source._decode_response_content
        catalog,errors=official_catalog(fake)
        self.assertEqual(errors,[])
        self.assertEqual(catalog,{"00631L":"元大台灣50正2","00981A":"主動統一台股增長"})

    def test_moneydj_and_histock_identifiers(self):
        for text, expected in [
            ("00631L元大台灣50正2", ("00631L","元大台灣50正2")),
            ("00981A主動統一台股增長", ("00981A","主動統一台股增長")),
            ("00981B第一金優選非投債", ("00981B","第一金優選非投債")),
            ("2887I台新新光辛特", ("2887I","台新新光辛特")),
            ("3673TPK-KY", ("3673","TPK-KY")),
            ("00905FT臺灣Smart", ("00905","FT臺灣Smart")),
            ("2330台積電", ("2330","台積電")),
            ("主動統一台股增長（00981A）", ("00981A","主動統一台股增長")),
            ("GenLink2stk('AS00631L','元大台灣50正2');", ("00631L","元大台灣50正2")),
        ]:
            with self.subTest(text=text):
                self.assertEqual(parse_stock(text,catalog=MASTER),expected)
                self.assertEqual(display_name(text,catalog=MASTER),f"{expected[1]}({expected[0]})")
        # Link query supplies the exact code even if the displayed name differs.
        self.assertEqual(parse_stock("元大台灣50正2", "00631L", MASTER), ("00631L","元大台灣50正2"))
        self.assertEqual(parse_stock("00981A統一台股增長", catalog=MASTER), ("00981A","統一台股增長"))
        self.assertEqual(normalize_code("00631l"),"00631L")
        self.assertEqual(normalize_code("00631LXYZ"),"")
        self.assertEqual(normalize_code("0050"),"0050")

    def test_moneydj_does_not_merge_same_prefix(self):
        html = """<table><tr><th>名稱</th><th>買進金額</th><th>賣出金額</th><th>差額</th></tr>
        <tr><td>00981A主動統一台股增長</td><td>30000</td><td>10000</td><td>20000</td></tr>
        <tr><td>00981B第一金優選非投債</td><td>30000</td><td>10000</td><td>20000</td></tr>
        <tr><td>3673TPK-KY</td><td>30000</td><td>10000</td><td>20000</td></tr>
        </table>"""
        d=source.parse_moneydj_broker_rank_table(html, MASTER)
        self.assertEqual(set(d["股票代碼"]),{"00981A","00981B","3673"})
        self.assertEqual(len(d),3)

    def test_histock_keeps_suffix(self):
        raw=pd.DataFrame({"股票":["元大台灣50正2","00981B第一金優選非投債"],
                          "__href_no":["00631L","00981B"],"買賣超":["200","200"],"現價":["200","200"]})
        d=source._normalize_histock_broker_df(raw,MASTER)
        self.assertEqual(list(d["股票代碼"]),["00631L","00981B"])
        self.assertEqual(list(d["股票"]),["元大台灣50正2(00631L)","第一金優選非投債(00981B)"])

    def test_quote_normalizers_preserve_strings(self):
        raw=pd.DataFrame({"證券代號":["0050","00631L","00981A","00981B","2887","2887I"],
                          "開盤價":[1,2,3,4,5,6],"最高價":[2,3,4,5,6,7],
                          "最低價":[1,2,3,4,5,6],"收盤價":[1,2,3,4,5,6]})
        for normalize in (source._normalize_twse_price_df,source._normalize_tpex_price_df):
            d=normalize(raw)
            self.assertEqual(list(d["股票代碼"]),list(raw["證券代號"]))
            self.assertEqual(list(d["當日收盤價"]),[1,2,3,4,5,6])

    def test_migration_keeps_correct_common_stock_and_replaces_wrong_price(self):
        rows=[
            ["20261224","買超","1001","L元大台灣50正2(00631)","00631","5","5","12000","99","100","98","False",""],
            ["20261224","買超","1001","I台新新光辛特(2887)","2887","5","5","12000","30","32","29","True",""],
            ["20261224","買超","1001","台新新光金(2887)","2887","5","5","12000","30","32","29","True",""],
            ["20261224","買超","1001","FT臺灣Smart(00905)","00905","5","5","12000","20","21","19","True",""],
        ]
        df=pd.DataFrame(rows,columns=COLS)
        today=pd.DataFrame({"股票代碼":["00631L","2887","2887I"],"當日收盤價":[100,30,10]})
        later=pd.DataFrame({"股票代碼":["00631L","2887","2887I"],"當日高":[103,32,10.1],"當日低":[98,29,9.9]})
        out,counts,invalid,verified=migrate_trades(df,MASTER,today,later)
        self.assertEqual(list(out["股票代碼"]),["00631L","2887I","2887","00905"])
        self.assertEqual(list(out["今日收盤價"]),["100","10","30","20"])
        self.assertEqual(list(out[BUY]),["True","False","True","True"])
        self.assertEqual(invalid,2)
        self.assertEqual(verified,2)
        self.assertTrue(out.iloc[2:].equals(df.iloc[2:]))
        again,counts2,_,_=migrate_trades(out,MASTER,today,later)
        self.assertFalse(counts2)
        self.assertTrue(again.equals(out))

    def test_historical_rank_collision_vs_exact_quote(self):
        day="20261224"
        wb=Workbook();ws=wb.active;ws.title="買超";ws.append(RANK_COLS)
        ws.append([day,"買超","00981","A主動統一台股增長(00981)",2,20000,999999,"2.0%","1001"])
        ws.append([day,"買超","00981","B第一金優選非投債(00981)",2,20000,999999,"2.0%","1001"])
        ws.append([day,"買超","2330","台積電(2330)",1,10000,500000,"2.0%","1002"])
        b=io.BytesIO();wb.save(b);wb.close()
        px=pd.DataFrame({"股票代碼":["00981A"],"成交金額":[1000000000]})
        after,counts=migrate_rank(b.getvalue(),MASTER,{"00981":{"00981A","00981B"}},px)
        a=ranks_from_xlsx(after,day)["B"]
        self.assertEqual([x[0] for x in a],["00981A","00981B","2330"])
        self.assertEqual(a[0][4],1000000000)
        self.assertEqual(a[0][5],"2.00%")
        self.assertIsNone(a[1][4])
        self.assertIsNone(a[1][5])
        self.assertEqual(a[2][4],500000)
        self.assertEqual(counts["rank_rows"],2)
        unchanged,c=migrate_rank(after,MASTER,{},None)
        self.assertEqual(unchanged,after)

if __name__ == "__main__":
    unittest.main()
