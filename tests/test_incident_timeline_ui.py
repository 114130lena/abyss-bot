"""Verify that diagnosis panels remain separate without changing incident data."""
import shutil
import subprocess
import unittest
from pathlib import Path

SITE = Path(__file__).resolve().parents[1] / "site" / "index.html"


@unittest.skipUnless(shutil.which("node"), "Node.js required for UI regression")
class IncidentTimelineUITests(unittest.TestCase):
    def test_groups_preserve_incident_evidence_and_history(self):
        source = SITE.read_text(encoding="utf-8")
        function = source[source.index("function renderIncidentTimeline("):source.index("let officialRelease")]
        script = """
const assert=require('node:assert/strict');
const root={children:[],replaceChildren(){this.children=[]}};
const $=()=>root;
function node(tag,text,parent){const item={tag,text,children:[]};parent.children.push(item);return item}
const date=t=>String(t);
const durationText=t=>String(t);
""" + function + r"""
const data={
 incident_history:{active:{cafe:{since:10}},events:[{key:'cafe',kind:'detected',at:10},{key:'youtube',kind:'recovered',at:20,duration:3}]},
 diagnosis:{incidents:[{key:'cafe',confirmed:true,label:'카페',cause:'인증',evidence:'근거',action:'조치'},{confirmed:false,label:'보조 실패'}]},
 operational_indicators:{incidents:{service:{detected:3,recovered:2,active:1,mean_observed_recovery_seconds:30}}},
 delivery_evidence:{status:'observed',receipts:{sent:10,pending:1,uncertain:0,unknown:0},outstanding_over_15min:1},
 backup_evidence:{latest_present:2,previous_present:2,expected_databases:2},
 reliability:{week:{observed:3,expected:4,missing:1,services:{cafe:{normal:2,failed:1,unknown:0}}}},
 schedule_quality:{status:'observed',notices:1,with_events:1,without_events:0,local_engine:{configured_mode:'local'},correction:{status:'observed',checked:1,updated:0,unchanged:1,review_required:0,unverified:0}}
};
renderIncidentTimeline(data,false);
const heads=root.children.map(x=>x.children[0].text);
assert.equal(heads.length,9);
assert.match(heads[0],/정상화 확인되지 않은 장애 1건/);
assert.equal(heads.at(-1),'최근 상태 변화');
assert.ok(root.children.every(x=>x.tag==='section'&&x.className==='diagnosis-group'&&x.children[1].className==='diagnosis-body'));
const flatten=n=>[n.text,...(n.children||[]).flatMap(flatten)].filter(Boolean);
const all=flatten(root).join(' ');
assert.match(all,/카페 · 인증 근거 조치/);
assert.doesNotMatch(all,/보조 실패/);
assert.match(all,/전송 승인 10건/);
assert.match(all,/DB 백업 파일 · 최신 2\/2/);
assert.match(all,/정상 2 · 실패 1 · 미확인 0/);
assert.match(all,/YouTube · 정상화 확인.*네이버 카페 · 장애 감지/);
renderIncidentTimeline(data,true);
assert.equal(root.children.length,1);
assert.equal(root.children[0].text,'최신 장애 이력 미확인');
renderIncidentTimeline({incident_history:{active:{},events:[]}},false);
assert.match(flatten(root).join(' '),/미복구로 기록된 항목 없음/);
"""
        subprocess.run(["node", "-e", script], check=True, capture_output=True, text=True)
