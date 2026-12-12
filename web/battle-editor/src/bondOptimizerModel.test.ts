import test from 'node:test';
import assert from 'node:assert/strict';
import {createElement} from 'react';
import {renderToStaticMarkup} from 'react-dom/server';
import {BondBreakdown} from './BondBreakdown';
import {bondResultTeam,reservedBondSupport} from './bondOptimizerModel';
import {newBattle} from './model';

test('reserve last empty slot but follow an explicitly selected support',()=>{
 const d=newBattle();assert.equal(reservedBondSupport(d),5);
 d.team.onFieldSvts[0]={svtId:100};d.team.backupSvts[2]={svtId:200};assert.equal(reservedBondSupport(d),4);
 d.team.onFieldSvts[1]={svtId:100,supportType:'friend'};assert.equal(reservedBondSupport(d),1);
});
test('a full local roster requires the user to fix its support slot',()=>{
 const d=newBattle();d.team.onFieldSvts=[{svtId:1},{svtId:2},{svtId:3}];d.team.backupSvts=[{svtId:4},{svtId:5},{svtId:6}];
 assert.equal(reservedBondSupport(d),null);
});
test('prefer a valid empty new team support slot before the last empty slot',()=>{
 const d=newBattle(),before=structuredClone(d);
 assert.equal(reservedBondSupport(d,0),0);assert.equal(reservedBondSupport(d,2),2);assert.equal(reservedBondSupport(d,5),5);
 assert.deepEqual(d,before);
 d.team.onFieldSvts[0]={svtId:1};assert.equal(reservedBondSupport(d,0),5);
 for(const preferred of [undefined,null,-1,6,0.5,NaN,Infinity,'0',false])assert.equal(reservedBondSupport(d,preferred as number),5);
 d.team.backupSvts=[{svtId:4},{svtId:5},{svtId:6}];d.team.onFieldSvts[1]={svtId:2};d.team.onFieldSvts[2]={svtId:3};
 assert.equal(reservedBondSupport(d,0),null);
});
test('an existing friend NPC or legacy support always overrides the preferred empty slot',()=>{
 for(const supportType of ['friend','npc','fixed']){
  const d=newBattle();d.team.backupSvts[1]={svtId:9,supportType};const before=structuredClone(d);
  assert.equal(reservedBondSupport(d,0),4);assert.deepEqual(d,before);
 }
});
test('reject a result from a previous editor object including undo or reload',()=>{
 const snapshot=newBattle(),current=structuredClone(snapshot),response={data:snapshot};
 assert.throws(()=>bondResultTeam(current,snapshot,response),/方案已更改/);
});
test('return a cloned team without changing the snapshot or response',()=>{
 const snapshot=newBattle(),response={data:structuredClone(snapshot)};
 response.data.team.backupSvts[0]={svtId:9,future:{keep:1}};
 const team=bondResultTeam(snapshot,snapshot,response);team.backupSvts[0].future.keep=2;
 assert.equal(response.data.team.backupSvts[0].future.keep,1);
 assert.equal(snapshot.team.backupSvts[0],null);
});
test('malformed planning results are not committed',()=>{
 const d=newBattle();for(const r of [{},{data:{}},{data:{team:[]}}, {data:{team:null}}])assert.throws(()=>bondResultTeam(d,d,r),/有效编队/);
});

test('bond details show the recipient, bonuses and change without repeating CE wearers',()=>{
 const catalog={servants:[{id:100,name:'阿尔托莉雅',image:'/face.png'},{id:200,name:'梅林'}],
  equips:[{id:10,name:'迦勒底午茶时光',image:'/tea.png'}],mysticCodes:[]};
 const data=newBattle();
 data.team.onFieldSvts=[{svtId:100},{svtId:200,supportType:'friend'},null];
 const tea={slot:1,equipId:10,equipKey:'equip1' as const,name:null,support:true,limitBreak:true,
  targetLabel:'全体',conditional:false,percent:15,flat:0};
 const portrait={...tea,slot:0,equipId:20,support:false,name:'英灵肖像',limitBreak:null,percent:0,flat:50};
 const row={slot:0,servantId:100,frontPercent:20,basePoints:1488,percent:15,percentPoints:223,flatPoints:0,total:1711,bonuses:[tea]};
 const breakdown={bondBase:1200,frontSupportPercent:4,before:[row],after:[{...row,flatPoints:50,total:1761,bonuses:[portrait,tea]}]};
 const html=renderToStaticMarkup(createElement(BondBreakdown,{data,catalog,breakdown}));
 assert.equal(html.match(/<article/g)?.length,1);
 for(const text of ['阿尔托莉雅','/face.png','前排 +20%','全体 +4%','1,200 × 124%','1,488','223','1,761','+50点','英灵肖像','/tea.png','迦勒底午茶时光','+15%'])assert.ok(html.includes(text),text);
 assert.match(html,/>助战</);
 assert.match(html.replace(/<[^>]+>/g,''),/全体 · 满破/);
 assert.equal(html.match(/第1槽/g)?.length,1);
 assert.doesNotMatch(html,/梅林|第2槽|礼装来源/);
 assert.match(html,/>\+50<\/small>/);
 const nonMlb={...row,percent:3,percentPoints:44,total:1532,bonuses:[{...tea,limitBreak:false,percent:3}]};
 const estimate=renderToStaticMarkup(createElement(BondBreakdown,{data,catalog,breakdown:{...breakdown,after:[nonMlb]}}));
 assert.match(estimate.replace(/<[^>]+>/g,''),/全体 · 按未满破估算/);
 assert.doesNotMatch(estimate,/梅林|第2槽|礼装来源/);
});

test('bond details handle no own servants and no matching CE without inventing any bonuses',()=>{
 const data=newBattle(),catalog={servants:[],equips:[],mysticCodes:[]};
 const breakdown={bondBase:101,frontSupportPercent:0,before:[],after:[]};
 assert.match(renderToStaticMarkup(createElement(BondBreakdown,{data,catalog,breakdown})),/没有自有从者/);
 const row={slot:4,servantId:500,frontPercent:0,basePoints:101,percent:0,percentPoints:0,flatPoints:0,total:101,bonuses:[]};
 const html=renderToStaticMarkup(createElement(BondBreakdown,{data,catalog,breakdown:{...breakdown,after:[row]}}));
 assert.match(html,/从者 #500/);assert.match(html,/候补/);assert.match(html,/无礼装加成/);
 assert.doesNotMatch(html,/展开礼装来源|全体 \+4%/);
});
