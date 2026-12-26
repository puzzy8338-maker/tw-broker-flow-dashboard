import sys, unittest
from pathlib import Path
import pandas as pd
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"scripts"))
from history import COLS,BUY,SELL,repair_hits,fill_missing,day_stats,csv_bytes,read_trades
from update import calendar_date_next
class HistoryTest(unittest.TestCase):
    def df(self):
        return pd.DataFrame([
            ["20261224","買超","989F","台積電(2330)","2330","20","100","12000","100","","","False",""],
            ["20261224","賣超","989f","台積電(2330)","2330","-20","100","12000","100","","","","False"],
            ["20261224","買超","9268","台積電(2330)","2330","200","100","99999","100","102","98","False",""],
            ["20261224","買超","8881","台積電(2330)","2330","100","100","12000","100","101","99","True",""],
            ["20261224","買超","8880","ETF(0050)","0050","100","100","100000","","102","98","False",""]
        ],columns=COLS)
    def test_missing_not_false(self):
        d=repair_hits(self.df())
        self.assertEqual(d.loc[0,BUY],"");self.assertEqual(d.loc[1,SELL],"")
        self.assertEqual(d.loc[2,BUY],"True"); self.assertEqual(d.loc[3,BUY],"False")
        self.assertEqual(d.loc[4,BUY],"")
    def test_backfill_precise_price(self):
        px=pd.DataFrame({"股票代碼":["2330","0050"],"當日收盤價":[100.,100.],"當日高":[102.,103.],"當日低":[98.,97.]})
        d=fill_missing(self.df(),px,px)
        self.assertEqual(d.loc[0,BUY],"True");self.assertEqual(d.loc[1,SELL],"True")
        self.assertEqual(d.loc[3,BUY],"False");self.assertEqual(d.loc[4,BUY],"True")
        self.assertEqual(d.loc[4,"股票代碼"],"0050")
        stats=day_stats(d,"20261224")
        self.assertEqual((stats["eligible"],stats["resolved"],stats["hits"],stats["pending"]),(4,4,3,0))
        self.assertIn(["989F","B",1,1,0],stats["brokers"])
        self.assertIn(["989f","S",1,1,0],stats["brokers"])
        self.assertEqual(read_trades(csv_bytes(d)).loc[4,"股票代碼"],"0050")
    def test_calendar(self):
        months={"202612":["20261224","20261228","20261229","20261231"],"202701":["20270104"]}
        self.assertEqual(calendar_date_next("20261224",months,"20261229"),"20261228")
        self.assertEqual(calendar_date_next("20261231",months,"20270104"),"20270104")
        self.assertIsNone(calendar_date_next("20261231",{"202612":months["202612"]},"20270105"))
        self.assertIsNone(calendar_date_next("20261224",months,"20261226"))
        self.assertIsNone(calendar_date_next("20261225",months,"20261229"))
if __name__=="__main__":unittest.main()
