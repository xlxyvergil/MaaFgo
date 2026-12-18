import test from 'node:test';
import assert from 'node:assert/strict';
import {createElement} from 'react';
import {renderToStaticMarkup} from 'react-dom/server';
import {BondBreakdown} from './BondBreakdown';
import {ServantBrowser} from './ServantBrowser';
import {bondResultTeam,reservedBondSupport} from './bondOptimizerModel';
import {newBattle,type Catalog} from './model';
import {getBondLevel,hasBondLevels,matchesBondRange,updateBondExclusions} from './servantBondFilter';

const browserCatalog=(servantBondLevels?:Record<string,number>)=>({
 servants:[{id:100,name:'甲从者',aliases:['101']},{id:200,name:'乙从者'},{id:300,name:'丙从者'}],
 equips:[],mysticCodes:[],inventory:{servants:[100,200],servantBondLevels},
});
const renderExclusions=(catalog:ReturnType<typeof browserCatalog>,excluded:number[]=[])=>
 renderToStaticMarkup(createElement(ServantBrowser,{mode:'exclude',catalog,excluded,onChange:()=>{}}));
const visibleText=(html:string)=>html.replace(/<[^>]+>/g,' ').replace(/\s+/g,' ').trim();
const exclusionCards=(html:string)=>html.match(/<button\b[^>]*role="checkbox"[^>]*>.*?<\/button>/gs)??[];

const renderPicker=(catalog:Catalog)=>
 renderToStaticMarkup(createElement(ServantBrowser,{mode:'pick',catalog,onSelect:()=>{},onClose:()=>{}}));

test('the formation picker defaults to owned servants and shows available bond data',()=>{
 const html=renderPicker(browserCatalog({100:0,200:15}));
 assert.match(html,/<input[^>]*checked=""[^>]*\/>仅持有/);
 for(const text of ['甲从者','乙从者','羁绊 0','羁绊 15'])assert.ok(visibleText(html).includes(text));
 assert.doesNotMatch(html,/丙从者|只看已排除/);
});

test('ownership filtering needs servant IDs, not bond data, equipment or a completed empty scan',()=>{
 const catalog=browserCatalog();
 assert.doesNotMatch(renderPicker(catalog),/丙从者|羁绊等级/);
 for(const inventory of [undefined,{equips:[100]},{servants:[],servantsStatus:{available:true,scanComplete:true}}]){
  const html=renderPicker({...catalog,inventory});
  assert.doesNotMatch(html,/<input[^>]*checked=""[^>]*\/>仅持有/);
  for(const text of ['甲从者','乙从者','丙从者'])assert.ok(visibleText(html).includes(text));
 }
});

test('the exclusion browser shows both bond bounds, zero and maximum levels but no unknown badge',()=>{
 const html=renderExclusions(browserCatalog({101:0,200:15}));
 for(const label of ['最低羁绊等级','最高羁绊等级'])assert.ok(html.includes(label));
 const cards=exclusionCards(html).map(visibleText);
 assert.ok(cards.some(text=>/甲从者.*羁绊 0\b/.test(text)));
 assert.ok(cards.some(text=>/乙从者.*羁绊 15\b/.test(text)));
 assert.ok(cards.some(text=>text.includes('丙从者')&&!text.includes('羁绊')));
});

test('the exclusion browser omits bond controls and card levels without usable records',()=>{
 const inventories:(Record<string,number>|undefined)[]=[undefined,{}, {100:-1,200:16}];
 for(const levels of inventories){
  const html=renderExclusions(browserCatalog(levels));
  assert.match(visibleText(html),/甲从者/);
  assert.doesNotMatch(html,/羁绊等级|羁绊\s*\d+/);
 }
});

test('old exclusions select a single canonical servant and keep missing IDs visible for removal',()=>{
 for(const ids of [[101,999],[101,100,999]]){
  const html=renderExclusions(browserCatalog(),ids);
  const checked=exclusionCards(html).filter(card=>card.includes('aria-checked="true"')).map(visibleText);
  assert.equal(checked.length,2);
  assert.ok(checked.some(card=>card.includes('甲从者')));
  assert.ok(checked.some(card=>card.includes('#999')));
  assert.doesNotMatch(visibleText(html),/#101/);
  assert.match(visibleText(html),/批量移出 2\b/);
 }
});

test('bond levels accept zero through fifteen and do not infer a level from ownership or invalid records',()=>{
 const servant={id:100,name:'测试'};
 for(const levels of [undefined,{}, {100:-1}, {100:16}, {100:3.5}, {100:NaN}, {100:'12'} as any, {0:10}, {pending:5}]){
  assert.equal(hasBondLevels(levels),false);
  assert.equal(getBondLevel(levels,servant),undefined);
 }
 for(const level of [0,1,10,15]){
  assert.equal(hasBondLevels({100:level}),true);
  assert.equal(getBondLevel({100:level},servant),level);
 }
});

test('bond levels use known alternate IDs but conflicting valid values remain unknown',()=>{
 const servant={id:100,name:'测试',aliases:[101,'102']};
 assert.equal(getBondLevel({101:0},servant),0);
 assert.equal(getBondLevel({102:11},servant),11);
 assert.equal(getBondLevel({100:8,101:8,102:8},servant),8);
 assert.equal(getBondLevel({100:0,101:8},servant),undefined);
 assert.equal(getBondLevel({101:8,102:9},servant),undefined);
 assert.equal(getBondLevel({100:16,102:10},servant),10);
});

test('bond bounds are inclusive, work independently and exclude unknown levels only when active',()=>{
 assert.equal(matchesBondRange(undefined,{}),true);
 for(const range of [{min:0},{max:15},{min:0,max:15}])assert.equal(matchesBondRange(undefined,range),false);
 const levels=[undefined,0,4,5,6,15];
 assert.deepEqual(levels.filter(level=>matchesBondRange(level,{max:0})),[0]);
 assert.deepEqual(levels.filter(level=>matchesBondRange(level,{min:6})),[6,15]);
 assert.deepEqual(levels.filter(level=>matchesBondRange(level,{min:4,max:6})),[4,5,6]);
 assert.deepEqual(levels.filter(level=>matchesBondRange(level,{min:5,max:5})),[5]);
 assert.deepEqual(levels.filter(level=>matchesBondRange(level,{min:6,max:4})),[]);
});

test('bulk exclusions cover all matches once and preserve other choices on add and remove',()=>{
 const matches=Array.from({length:500},(_,i)=>({id:i+1,name:String(i+1)}));
 const excluded=[800,3,900,3],before=structuredClone(excluded);
 const all=updateBondExclusions(excluded,[...matches,matches[0]],true);
 assert.deepEqual(all,[800,3,900,...matches.map(s=>s.id).filter(id=>id!==3)]);
 assert.deepEqual(updateBondExclusions(all,matches,true),all);
 assert.deepEqual(updateBondExclusions(all,matches,false),[800,900]);
 assert.deepEqual(updateBondExclusions(all,[],false),all);
 assert.deepEqual(excluded,before);
});

test('bulk exclusions replace old alias IDs with the canonical ID and remove both together',()=>{
 const matches=[{id:100,name:'测试',aliases:[101,'102']}];
 assert.deepEqual(updateBondExclusions([5,101,102],matches,true),[5,100]);
 assert.deepEqual(updateBondExclusions([5,100,101,102],matches,false),[5]);
});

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
