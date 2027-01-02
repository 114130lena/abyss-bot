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
// The homepage uses a centered, borderless schedule preview; keep the real source link.
const preview=schedulePreview(c,selected);
assert.equal(preview.cls,'creator-schedule-preview');
assert.equal(preview.children[0].text,'방송 일정');
assert.equal(preview.children[1].children[0].text,'21:00');
assert.equal(preview.children[1].children[1].text,'오늘 · 12/22');
assert.equal(preview.children[1].href,x);
const future={...entry,date:'2026-12-23',time:'19:00'};
const multiple={...selected,schedule:{hanayo:[future,{...entry,status:'break',time:null}],sakihane:[]}};
const rest=schedulePreview(c,multiple);
assert.equal(rest.children[1].children[0].text,'휴방');
assert.equal(rest.children[2].children[0].text,'다른 일정 1건');
assert.equal(rest.children[2].children[1].href,cafe);
assert.equal(schedulePreview(c,{...selected,schedule:{hanayo:[],sakihane:[]}}).children[1].text,'예정된 방송 없음');
assert.equal(schedulePreview(c,{}).children[1].text,'일정 확인 대기');
const stale=schedulePreview(c,{...selected,schedule_checked_at:-9999});
assert.equal(stale.children[2].text,'이전 일정 · 최신 확인 대기');
const tile=activityTile("cafe","네이버 카페","제목","12/22 · 18:00",cafe);
assert.equal(tile.cls,"creator-extra-row activity-row activity-platform-cafe");
assert.equal(tile.children[0].href,cafe);
assert.deepEqual(tile.children[0].children.map(v=>v.cls),["activity-tag","activity-title","activity-date"]);
assert.equal(tile.children[0].children[2].text,"12/22 · 18:00");
const empty=activityTile("youtube","유튜브","확인된 기록 없음","—");
assert.equal(empty.children[0].tag,"div");
assert.deepEqual(empty.children[0].children.map(v=>v.cls),["activity-tag","activity-title","activity-date"]);



"""
        subprocess.run(["node", "-e", script], check=True, capture_output=True, text=True)

    def test_live_thumbnail_eager_and_retries_same_session(self):
        source = SITE.read_text(encoding="utf-8")
        snippet = source[source.index("function publicImage("):source.index("function channelButton(")]
        script = """
const assert=require('node:assert/strict');
const timers=[];
const setTimeout=(fn,delay)=>timers.push([fn,delay]);
const el=(tag,cls="",text="")=>({tag,cls,text,children:[],isConnected:true,events:{},
 append(...v){this.children.push(...v)},addEventListener(e,fn){this.events[e]=fn},
 classList:{add(){},remove(){}}});
const link=(href)=>Object.assign(el("a"),{href});
""" + snippet + """
const c={key:'hanayo',ch:'test'};
const schedule=el('div'),info=el('div'),stats=el('div');
assert.equal(publicImage('https://livecloud-thumb.akamaized.net/chzzk/thumbnail/image_{type}.jpg'),'https://livecloud-thumb.akamaized.net/chzzk/thumbnail/image_720.jpg');
assert.equal(publicImage('https://livecloud-thumb.akamaized.net.evil.example/chzzk/image.jpg'),'');
assert.equal(publicImage('https://livecloud-thumb.akamaized.net/other/image.jpg'),'');
assert.equal(broadcastSlot(c,{},true,false,true,schedule,info,stats).children[0],schedule);
const live=broadcastSlot(c,{thumbnail_url:'https://livecloud.pstatic.net/live/{type}.jpg'},true,true,false,schedule,info,stats);
const preview=live.children[0],image=preview.children[0];
assert.equal(image.src,'https://livecloud.pstatic.net/live/720.jpg');
assert.equal(image.loading,'eager');assert.equal(image.fetchPriority,'high');
image.events.error();assert.equal(image.hidden,true);assert.equal(timers[0][1],5000);
timers[0][0]();assert.match(image.src,/_mystic_retry=/);
image.events.load();assert.equal(image.hidden,false);
preview.isConnected=false;image.events.error();const prior=image.src;timers[1][0]();assert.equal(image.src,prior);
"""
        subprocess.run(["node", "-e", script], check=True, capture_output=True, text=True)
        self.assertIn("if(homeVisible())refreshLive()},10000)",source)
        self.assertIn("flex:0 0 40%",source)

    def test_home_status_is_after_creator_and_recent_cards(self):
        source = SITE.read_text(encoding="utf-8")
        home = source[source.index('id="creatorHome"'):source.index('id="opsStatusline"')]
        for target in ("creatorUpdated", "homeLiveCount", "creatorAlert", "homeHealthRows"):
            self.assertEqual(home.count(f'id="{target}"'), 1)
            self.assertGreater(home.index(f'id="{target}"'), home.index('id="homeRecent"'))
        self.assertIn("body.home-route .page-heading",source)
        self.assertIn("compactMetricDetails(grid,statsPanel)",source)
        self.assertIn("grid-template-rows:14px 37px 13px",source)
        self.assertIn("activity-platform-",source)
        self.assertIn("grid-template-columns:repeat(4,minmax(0,1fr))",source)

    def test_chart_keeps_missing_days_and_period_details(self):
        source = SITE.read_text(encoding="utf-8")
        for target in ("creatorCards", "homeSchedules", "homeTrends", "homeRecent"):
            self.assertEqual(source.count(f'id="{target}"'), 1)
        chart = source[source.index("function history("):source.index("const scheduleLabels=")]
        script = """
const assert=require('node:assert/strict');
const periodChoice={};
const age=()=>0;
const fmt=v=>Number.isInteger(v)?String(v):"—";
const exactDate=t=>new Date(t*1000).toISOString().slice(0,10);
const validDay=d=>/^\\d{4}-\\d{2}-\\d{2}$/.test(d);
const el=(tag,cls="",text="")=>({tag,cls,text,children:[],dataset:{},attrs:{},append(...v){this.children.push(...v)},replaceChildren(){this.children=[]},setAttribute(k,v){this.attrs[k]=v},addEventListener(k,v){this[k]=v},get firstElementChild(){return this.children[0]}});
const document={createElementNS:(ns,tag)=>Object.assign(el(tag),{namespaceURI:ns})};
const link=(href,text)=>Object.assign(el("a","",text),{href});
""" + chart + """
const c={key:'hanayo',ch:'test'}, now=Math.floor(Date.now()/1000);
const days={};
for (const [offset,value] of [[-5,100],[-4,120],[-2,200]]) days[exactDate(now+offset*86400)]={average_7d:value};
const stats={periods:{'7d':{creators:{hanayo:{rank:5,average_estimate:120}}}},status:{'7d':'ok'}};
const [graph,detail]=history(c,{},stats,days);
assert.equal(graph.tag,'div');
assert.equal(detail.tag,'details');
assert.equal(detail.open,false);
const svg=graph.children.find(v=>v.tag==='svg');
assert.equal(svg.children.filter(v=>v.tag==='circle').length,3);
assert.equal(svg.children.filter(v=>v.tag==='line'&&v.attrs.stroke==='var(--creator-color)').length,1);
assert.equal(history(c,{},stats,{})[0].children.some(v=>v.tag==='svg'),false);
assert.equal(detail.children[2].children[0].children[0].children[1].text,'5위');
const hit=svg.children.find(v=>v.attrs.class==='trend-hitbox');
const tooltip=svg.children.find(v=>v.attrs.class==='trend-hover');
assert.equal(tooltip.attrs.visibility,'hidden');
svg.getScreenCTM=()=>({inverse:()=>({})});
svg.createSVGPoint=()=>({matrixTransform(){return {x:this.x,y:this.y}}});
hit.pointermove({clientX:45,clientY:70});
assert.equal(tooltip.attrs.visibility,'visible');
assert.equal(hit.attrs['aria-valuetext'],exactDate(now-5*86400)+' · 100');
hit.pointermove({clientX:330,clientY:70});
assert.equal(hit.attrs['aria-valuetext'],exactDate(now-2*86400)+' · 200');
hit.keydown({key:'ArrowLeft',preventDefault(){}});
assert.equal(hit.attrs['aria-valuetext'],exactDate(now-4*86400)+' · 120');
hit.pointerleave({pointerType:'mouse'});
assert.equal(tooltip.attrs.visibility,'hidden');
hit.pointerdown({clientX:45,clientY:70,pointerType:'touch'});
hit.pointerleave({pointerType:'touch'});
assert.equal(tooltip.attrs.visibility,'visible');
const [single]=history(c,{},stats,{[exactDate(now)]:{average_7d:555}});
assert.equal(single.children.find(v=>v.tag==='svg').children.find(v=>v.attrs.class==='trend-hitbox').attrs['aria-valuemax'],'1');

"""
        subprocess.run(["node", "-e", script], check=True, capture_output=True, text=True)


if __name__ == "__main__":
    unittest.main()
