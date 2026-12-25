"""Verify dashboard selection of live schedule versus delayed Pages snapshot."""
import shutil
import subprocess
import unittest
from pathlib import Path

SITE = Path(__file__).resolve().parents[1] / "site" / "index.html"


@unittest.skipUnless(shutil.which("node"), "Node.js required for dashboard JS regression")
class CreatorScheduleUITests(unittest.TestCase):
    def test_live_schedule_replaces_old_snapshot_and_preserves_activity(self):
        source = SITE.read_text(encoding="utf-8")
        schedule = source[source.index("const scheduleLabels="):source.index("function homeExtras(")]
        script = """
const assert=require('node:assert/strict');
const age=t=>Number.isInteger(t)?1000-t:Infinity;
const exactDate=()=> '2026-12-22';
const validDay=d=>/^\\d{4}-\\d{2}-\\d{2}$/.test(d);
const el=(tag,cls="",text="")=>({tag,cls,text,children:[],append(...v){this.children.push(...v)},setAttribute(k,v){this[k]=v}});
const link=(href,text)=>Object.assign(el("a","",text),{href});

""" + schedule + """
const c={key:'hanayo'};
const cafe='https://cafe.naver.com/f-e/cafes/29424353/articles/123?menuid=431';
const x='https://x.com/HanayoHiyori/status/456';
const entry={date:'2026-12-22',status:'scheduled',time:'18:00',url:cafe};
const home={version:1,checked_at:900,schedule_available:true,schedule:{hanayo:[entry],sakihane:[]},activity:{hanayo:{cafe:{at:800}}}};
const direct={version:1,checked_at:999,schedule_available:true,schedule:{hanayo:[{...entry,time:'21:00',url:x}],sakihane:[]}};
let selected=withLatestSchedule(home,direct);
assert.equal(scheduleRows(selected,c)[0].time,'21:00');
assert.equal(selected.checked_at,900);
assert.equal(selected.schedule_checked_at,999);
assert.equal(scheduleRows(withLatestSchedule({...home,schedule_revision_at:200},{...direct,schedule_revision_at:100}),c)[0].time,'18:00');
assert.equal(scheduleRows(withLatestSchedule({...home,schedule_revision_at:100},{...direct,checked_at:800,schedule_revision_at:200}),c)[0].time,'21:00');

assert.equal(selected.activity,home.activity);
assert.equal(scheduleFresh(selected),true);
assert.equal(scheduleRows(withLatestSchedule(home,{...direct,checked_at:800}),c)[0].time,'18:00');
assert.equal(scheduleRows(withLatestSchedule(home,{...direct,schedule_available:false}),c)[0].time,'18:00');
assert.equal(scheduleRows(withLatestSchedule(home,{...direct,schedule:{hanayo:[],sakihane:[]}}),c).length,0);
assert.equal(publicScheduleUrl(x,{key:'sakihane'}),false);
assert.equal(publicScheduleUrl('https://example.com/x',c),false);
const row=scheduleLink({...entry,time:'21:00'},true);
assert.equal(row.children[0].text,'12/22');
assert.equal(row.children[0].children[0].text,'화요일');
assert.equal(row.children[1].text,'21:00');
assert.equal(row.children[2].text,'방송 예정');
assert.equal(row.href,cafe);
assert.equal(scheduleLink({...entry,status:'break',time:null},true).children[1].text,'—');
assert.equal(scheduleLink({...entry,time:null},true).children[1].text,'시간 미정');

"""
        subprocess.run(["node", "-e", script], check=True, capture_output=True, text=True)


if __name__ == "__main__":
    unittest.main()
