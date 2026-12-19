from datetime import datetime
import unittest
from scripts.kurve_daily_metrics import KST, parse_rankings, daily, due

HIYORI="49d2c3cf8f0b2843d934ec15e82bb54c"
HUYA="36ddb9bb4f17593b60f1b63cec86611d"
def html(period="30d", huya=True):
    return f"""<html><body><p>최근 {period[:-1]}일 동안 끝난 방송을 기준으로</p>
    <p>12월 19일(토) 오전 9시 기준</p><table>
    <thead><tr><th>순위</th><th>스트리머</th><th>뷰어십</th><th>최고 시청자</th><th>방송 시간</th></tr></thead><tbody>
    <tr><td>3</td><td><a href="/chzzk/{HIYORI}"><span>하나요 히요리</span><span>팔로워 17.8만</span></a></td><td>214만</td><td>22,086</td><td>187.4시간</td></tr>
    {f'<tr><td>47</td><td><a href="/chzzk/{HUYA}">사키하네 후야</a></td><td>33.8만</td><td>6,096</td><td>138.1시간</td></tr>' if huya else ''}
    </tbody></table></body></html>"""

class KurveTests(unittest.TestCase):
    def test_data(self):
        result=parse_rankings(html(),"30d")
        self.assertEqual(result["creators"]["hanayo"]["rank"],3)
        self.assertEqual(result["creators"]["hanayo"]["average_estimate"],11419)
        self.assertEqual(result["creators"]["sakihane"]["rank"],47)
        self.assertEqual(result["creators"]["sakihane"]["viewer_hours"],338000)
        self.assertEqual(result["creators"]["sakihane"]["average_estimate"],2448)
        self.assertEqual(result["source_date"],"12월 19일(토) 오전 9시 기준")
    def test_period_mismatch_and_bad_page(self):
        with self.assertRaises(ValueError):parse_rankings(html(),"7d")
        with self.assertRaises(ValueError):parse_rankings("<html>Access denied</html>","30d")
    def test_no_fabricated_rank(self):
        result=parse_rankings(html(huya=False),"30d")
        self.assertNotIn("sakihane",result["creators"])
    def test_daily_gate_and_failure_keeps_previous(self):
        now=int(datetime(2026,12,19,9,17,tzinfo=KST).timestamp())
        calls=[]
        def get(period):calls.append(period);return html(period)
        self.assertFalse(due({},now-3600))
        a=daily({},now,get)
        self.assertEqual(calls,["7d","30d"])
        self.assertEqual(daily(a,now+3600,get),a)
        self.assertEqual(calls,["7d","30d"])
        def fail(period):raise OSError("blocked")
        b=daily(a,now+86400,fail)
        self.assertEqual(b["periods"],a["periods"])
        self.assertEqual(b["status"],{"7d":"unavailable","30d":"unavailable"})
        self.assertFalse(due(b,now+86400+600))
if __name__=="__main__":unittest.main()
