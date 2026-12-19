import unittest
from datetime import date, datetime
from scripts.subscriber_daily_metrics import daily, parse_page, KST

TODAY=date(2026,12,19)
NOW=int(datetime(2026,12,19,9,30,tzinfo=KST).timestamp())
SB='<h3>하나요 히요리 HANAYO HIYORI@hanayohiyori</h3><div>subscribers</div><b>115K</b><div>views</div><h2>Daily Channel Metrics</h2><table><tr><td>Fri 2026-12-18</td><td>--</td><td>115K</td><td>19,082</td></tr></table>'
KURVE='<h1>사키하네 후야</h1><p>구독자 수는 2026년 12월 15일(화) 기준 15.8만 명(158,000명)이에요</p><code>UC0YQnenKBCu5sGb7H61n6HA</code>'
KOREA='<div>CREATOR TELEMETRY DOSSIER 2026.12.19 00:12 KST</div><h1>사키하네 후야</h1><p>공식 구독자 수 <b>15.9만명</b></p>'
class Tests(unittest.TestCase):
    def test_sources(self):
        self.assertEqual(parse_page('Social Blade','hanayo',SB,TODAY)['count'],115000)
        self.assertEqual(parse_page('Kurve','sakihane',KURVE,TODAY)['count'],158000)
        self.assertEqual(parse_page('korea.stream','sakihane',KOREA,TODAY)['count'],159000)
    def test_wrong_source_or_identity(self):
        for html in ('<html>Access Denied</html>',SB.replace('115K</td>','114K</td>'),SB.replace('@hanayohiyori','@different'),SB.replace('2026-12-18','2026-12-20')):
            with self.assertRaises(ValueError):
                parse_page('Social Blade','hanayo',html,TODAY)
    def test_daily_fallback_and_retention(self):
        calls=[]
        def get(source,key):
            calls.append((source,key))
            if key=='hanayo' and source=='Social Blade':return SB
            if key=='sakihane' and source=='Kurve':return KURVE
            if key=='sakihane' and source=='korea.stream':return KOREA
            raise OSError()
        self.assertEqual(daily({},NOW-3600,get),{})
        a=daily({},NOW,get)
        self.assertEqual(len(calls),4)
        self.assertEqual(a['creators']['sakihane']['count'],159000)
        self.assertEqual(daily(a,NOW+600,get),a)
        self.assertEqual(len(calls),4)
        def fail(*args):raise OSError()
        b=daily(a,NOW+86400,fail)
        self.assertEqual(b['creators'],a['creators'])
        self.assertEqual(b['status']['hanayo'],'retained')
        self.assertEqual(daily(b,NOW+30*86400,fail)['creators'],{})
if __name__=='__main__':unittest.main()
