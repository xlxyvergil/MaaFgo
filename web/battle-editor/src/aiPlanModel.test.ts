import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {compilePlan,planMemberLines,planSummary,planTarget,planTurnLines,previewPlan,previewRoster,readPlan,workshopCheck} from './aiPlanModel';
import type {Plan} from './aiPlanModel';
import {EventStreamReader} from './aiTeamModel';
import {members,newBattle,rosterAt,turnsOf} from './model';
import type {Catalog,Json} from './model';

const ids=[11,22,33,44,55,66],names=['甲','乙','丙','丁','戊','己'];
const catalog:Catalog={equips:[{id:9001,name:'礼装'} as any],mysticCodes:[{id:210,name:'换人服',skills:[{id:901,num:1,name:'强化'},{id:902,num:2,name:'回复'},{id:903,num:3,name:'换人'}]},{id:20,name:'魔术礼装'} as any,{id:1,name:'迦勒底'} as any],
 servants:ids.map((id,index)=>({id,name:names[index],image:`/${id}.png`,cards:[1,1,2,2,3],np:{id:id*100,name:`${names[index]}宝具`,cardType:1},skills:[0,1,2].map(skill=>({id:id*10+skill,num:skill+1,name:`${names[index]}技能${skill+1}`,target:'none',coolDown:Array(10).fill(6)}))}))};
const fixture=():Json=>({team:{onFieldSvts:ids.slice(0,3).map(svtId=>({svtId,skillLvs:[10,10,10]})),backupSvts:ids.slice(3).map(svtId=>({svtId,skillLvs:[10,10,10]})),mysticCode:{mysticCodeId:210}},actions:[]});
const plan=(more:Partial<Plan>):Plan=>({team:[],mysticCodeId:null,turns:[],unresolved:[],...more});

test('one member or a CE edit updates directly even when all six members were repeated',()=>{
 const data=fixture();
 const team=ids.map((svtId,i)=>({slot:i+1,svtId,support:false,equipId:i===2?9001:null}));
 const {draft}=previewPlan(data,plan({team}),catalog);
 assert.deepEqual(planTarget(data,draft,catalog),{slot:2,confirm:false});
 assert.equal(members(draft)[2].equip1.id,9001);
 assert.equal(members(data)[2].equip1,undefined);
 const swap=plan({team:[{...team[0],svtId:77}]});
 assert.deepEqual(planTarget(data,previewPlan(data,swap,catalog).draft,catalog),{slot:0,confirm:false});
 assert.deepEqual(planTarget(data,data,catalog),{slot:null,confirm:false});
});

test('a requirement-only edit preserves a fixed or NPC support and does not change the lineup',()=>{
 for(const supportType of ['npc','fixed']){
  const data=fixture();
  data.team.onFieldSvts[1].supportType=supportType;
  const member=planSummary(data).team[1]!;
  const {draft}=previewPlan(data,plan({team:[{...member,equipId:9001}]}),catalog);
  assert.equal(members(draft)[1].supportType,supportType);
  assert.deepEqual(planTarget(data,draft,catalog),{slot:1,confirm:false});
 }
});

test('the first fill is direct and a lineup spanning multiple positions needs confirmation',()=>{
 const empty=newBattle();
 const front=ids.slice(0,3).map((svtId,i)=>({slot:i+1,svtId,support:false,equipId:null}));
 const target=(team:typeof front)=>planTarget(empty,previewPlan(empty,plan({team}),catalog).draft,catalog);
 assert.deepEqual(target([front[1]]),{slot:1,confirm:false});
 assert.deepEqual(target(front),{slot:0,confirm:true});
});

test('the reader accepts the contract shape and rejects drifted actions',()=>{
 const value={team:[{slot:1,svtId:11,support:true,equipId:null}],mysticCodeId:210,turns:[{turn:1,actions:[{kind:'skill',actor:11,skill:3,target:22,enemy:null},{kind:'swap',out:33,in:44},{kind:'np',actor:11}]}],unresolved:[{text:'看情况补刀',slots:[],turn:null}]};
 assert.equal(readPlan(value).turns[0].actions.length,3);
 assert.throws(()=>readPlan({...value,turns:[{turn:1,actions:[{kind:'skill',actor:11,skill:4,target:null,enemy:null}]}]}));
 assert.throws(()=>readPlan({...value,turns:[{turn:1,actions:[{kind:'card',actor:11}]}]}));
 assert.throws(()=>readPlan({...value,team:[...value.team,{slot:1,svtId:22,support:false,equipId:null}]}),'one intent per slot');
});

test('skills, master skills and NP land on the servant’s current front slot with targets',()=>{
 const data=fixture();
 const result=compilePlan(data,plan({turns:[{turn:1,actions:[{kind:'skill',actor:33,skill:2,target:11,enemy:null},{kind:'master',skill:1,target:22},{kind:'np',actor:22}]}]}),catalog);
 assert.deepEqual(result.failed,[]);
 assert.deepEqual(result.turns,[{turn:1,written:3}]);
 assert.deepEqual(data.actions.slice(0,2).map((raw:Json)=>({svt:raw.svt,skill:raw.skill,options:raw.options})),[{svt:2,skill:1,options:{playerTarget:0}},{svt:null,skill:0,options:{playerTarget:1}}]);
 assert.deepEqual(data.actions[2].attacks.map((card:Json)=>[card.svt,card.isTD]),[[1,true]]);
});

test('initial slots distinguish a borrowed copy and append actions without erasing the turn',()=>{
 const data=fixture();
 data.team.onFieldSvts[2]={svtId:22,supportType:'friend'};
 data.actions=[{type:'skill',svt:0,skill:0},{type:'attack',attacks:[]}];
 const actions=([2,3] as const).flatMap(actor=>[1,2,3].map(skill=>({kind:'skill',actor,skill,target:1,enemy:null})));
 const draft=readPlan(plan({turns:[{turn:1,mode:'append',actions:[...actions,{kind:'np',actor:1}] as Plan['turns'][number]['actions']}]}));
 assert.deepEqual(compilePlan(data,draft,catalog).failed,[]);
 assert.deepEqual(data.actions.slice(0,7).map((a:Json)=>a.svt),[0,1,1,1,2,2,2]);
 assert.deepEqual(data.actions.slice(1,7).map((a:Json)=>a.options.playerTarget),[0,0,0,0,0,0]);
 assert.equal(data.actions[7].attacks[0].svt,0);
});

test('initial-slot actions follow the member through an earlier swap',()=>{
 const data=fixture();
 const draft=readPlan(plan({turns:[
  {turn:1,mode:'replace',actions:[{kind:'swap',out:1,in:4}]},
  {turn:2,mode:'append',actions:[{kind:'skill',actor:4,skill:1,target:2,enemy:null}]},
 ]}));
 assert.deepEqual(compilePlan(data,draft,catalog).failed,[]);
 assert.equal(data.actions[2].svt,0);
 assert.equal(data.actions[2].options.playerTarget,1);
});

test('a combined preview applies explicit members, bond fill and equipment in the same edit',()=>{
 const data=fixture();
 data.team.backupSvts[0]=null;
 const draft=readPlan({...plan({team:[{slot:1,svtId:33,support:false,equipId:null}]}),
  bond:{summary:{beforeBond:1200,afterBond:2460,beforeCost:16,afterCost:52,costLimit:117},warnings:[],
   changes:[{slot:4,svtId:44,name:'丁',added:true,equips:[]}],
   patch:[
    {slot:1,svtId:33,added:false,member:null,equips:{equip1:{id:9001,limitBreak:true}}},
    {slot:4,svtId:44,added:true,member:{svtId:44,equip1:{id:9001}},equips:{equip1:{id:9001}}}
   ]}});
 const before=structuredClone(data);
 assert.equal(previewPlan(data,draft,catalog).changed,true);
 assert.deepEqual(data,before);
 assert.deepEqual(compilePlan(data,draft,catalog).failed,[]);
 assert.equal(members(data)[0]?.equip1.id,9001);
 assert.equal(members(data)[3]?.svtId,44);
});

test('a later requirement on a bond-filled slot builds on that fill instead of clashing with it',()=>{
 const data=fixture();
 data.team.backupSvts[0]=null;
 const fill={svtId:44,supportType:'none',equip1:{id:9001,limitBreak:true}};
 const draft=readPlan({...plan({team:[{slot:1,svtId:11,support:false,equipId:null,grandSvt:true},{slot:4,svtId:44,support:false,equipId:null,skillLvs:[10,10,10]}]}),
  bond:{summary:{beforeBond:1,afterBond:2,beforeCost:3,afterCost:4,costLimit:117},warnings:[],changes:[],patch:[
   {slot:1,svtId:11,added:false,member:null,equips:{equip1:{id:9001,limitBreak:true}}},
   {slot:4,svtId:44,added:true,member:fill,equips:{}}]}});
 assert.deepEqual(compilePlan(data,draft,catalog).failed,[]);
 const [first,,,fourth]=members(data);
 assert.deepEqual([first.grandSvt,first.equip1],[true,{id:9001,limitBreak:true}]);
 assert.deepEqual([fourth.svtId,fourth.equip1,fourth.skillLvs],[44,{id:9001,limitBreak:true},[10,10,10]]);
});

test('after a swap the incoming servant is addressed by its new front slot',()=>{
 const data=fixture();
 const result=compilePlan(data,plan({turns:[{turn:1,actions:[{kind:'swap',out:11,in:55},{kind:'skill',actor:55,skill:1,target:null,enemy:null}]}]}),catalog);
 assert.deepEqual(result.failed,[]);
 assert.deepEqual(rosterAt(data,data.actions.length).slice(0,3).map(member=>member?.svtId),[55,22,33]);
 assert.deepEqual([data.actions[1].svt,data.actions[1].skill],[0,0]);
 assert.deepEqual(data.delegate.replaceMemberIndexes,[[0,1]]);
});

test('writing the main turn keeps its extra turns and their local swap choices',()=>{
 const extras=[{actions:[{type:'skill',svt:null,skill:2},{type:'attack',attacks:[]}],delegate:{replaceMemberIndexes:[[0,1]]}}];
 for(const mode of ['replace','append'] as const){
  const data=fixture();
  data.actions=[{type:'attack',attacks:[{svt:0}],maaExtraTurns:structuredClone(extras)}];
  const result=compilePlan(data,plan({turns:[{turn:1,mode,actions:[{kind:'np',actor:2}]}]}),catalog);
  assert.deepEqual(result.failed,[]);
  const attack=data.actions.at(-1);
  assert.deepEqual(attack.attacks.map((card:Json)=>card.svt),mode==='replace'?[1]:[0,1]);
  assert.deepEqual(attack.maaExtraTurns,extras);
 }
});

test('a described turn replaces only that turn; later turns and gaps are kept',()=>{
 const data=fixture();
 compilePlan(data,plan({turns:[{turn:1,actions:[{kind:'np',actor:11}]},{turn:2,actions:[{kind:'np',actor:22}]},{turn:3,actions:[{kind:'np',actor:33}]}]}),catalog);
 compilePlan(data,plan({turns:[{turn:2,actions:[{kind:'skill',actor:11,skill:1,target:null,enemy:null},{kind:'np',actor:11}]}]}),catalog);
 const turns=turnsOf(data,catalog);
 assert.equal(turns.length,3);
 assert.equal(turns[0].entries.at(-1)?.raw.attacks[0].svt,0);
 assert.deepEqual(turns[1].entries.map(entry=>entry.raw.type),['skill','attack']);
 assert.equal(turns[1].entries[1].raw.attacks[0].svt,0);
 assert.equal(turns[2].entries.at(-1)?.raw.attacks[0].svt,2);
 const gap=fixture();compilePlan(gap,plan({turns:[{turn:2,actions:[{kind:'np',actor:11}]}]}),catalog);
 assert.equal(turnsOf(gap,catalog).length,2);
});

test('impossible actions are reported, not guessed: backline actors, swaps without a swap mystic code, ambiguous master skill 3',()=>{
 const data=fixture();
 const result=compilePlan(data,plan({turns:[{turn:1,actions:[{kind:'skill',actor:44,skill:1,target:null,enemy:null},{kind:'master',skill:3,target:null},{kind:'np',actor:11}]}]}),catalog);
 assert.deepEqual(result.turns,[{turn:1,written:1}]);
 assert.match(result.failed[0],/丁 1 技能：丁这时不在前排/);
 assert.match(result.failed[1],/御主技能 3：.*换人/);
 const plain=fixture();plain.team.mysticCode.mysticCodeId=1;
 assert.match(compilePlan(plain,plan({turns:[{turn:1,actions:[{kind:'swap',out:11,in:44}]}]}),catalog).failed[0],/不能换人/);
});

test('team intents fill only the named slots and keep the rest; the summary reports identity only',()=>{
 const data=fixture();
 const result=compilePlan(data,plan({team:[{slot:1,svtId:66,support:true,equipId:null},{slot:4,svtId:11,support:false,equipId:null}],mysticCodeId:20}),catalog);
 assert.deepEqual([result.team,result.mysticCode,result.failed],[2,true,[]]);
 assert.deepEqual(planSummary(data),{team:[{slot:1,svtId:66,support:true},{slot:2,svtId:22,support:false},{slot:3,svtId:33,support:false},{slot:4,svtId:11,support:false},{slot:5,svtId:55,support:false},{slot:6,svtId:66,support:false}],mysticCodeId:20,turns:0});
});

test('preview is read-only and the compiler applies exactly the same valid actions',()=>{
 const data=fixture(),original=structuredClone(data);
 const edit=plan({team:[{slot:1,svtId:11,support:true,equipId:9001}],
  turns:[{turn:1,actions:[{kind:'skill',actor:44,skill:1,target:null,enemy:null},{kind:'np',actor:11}]}],
  unresolved:[{text:'第二回合看情况',slots:[],turn:2}]});
 const {changed,draft,...preview}=previewPlan(data,edit,catalog);
 assert.equal(changed,true);
 assert.deepEqual(data,original);
 assert.match(preview.failed[0],/丁这时不在前排/);
 assert.deepEqual(compilePlan(data,edit,catalog),preview);
 assert.deepEqual(data,draft,'the preview card draws the workshop exactly as applying leaves it');
 assert.deepEqual(data.actions[0].attacks.map((card:Json)=>[card.svt,card.isTD]),[[0,true]]);
 assert.deepEqual(edit.unresolved.map(item=>item.text),['第二回合看情况']);
});

test('ambiguous identity and out-of-order or out-of-budget actions stay visible as failures',()=>{
 const data=fixture();
 compilePlan(data,plan({turns:[{turn:1,actions:[{kind:'np',actor:22}]}]}),catalog);
 data.team.onFieldSvts[1]={svtId:11};
 const before=structuredClone(data);
 const none=previewPlan(data,plan({turns:[{turn:1,actions:[{kind:'np',actor:11}]},
  {turn:1001,actions:[{kind:'np',actor:33}]}]}),catalog);
 assert.equal(none.changed,false);
 assert.match(none.failed[0],/多个位置/);
 assert.match(none.failed[1],/导入上限/);
 assert.deepEqual(data,before);
 const result=compilePlan(data,plan({turns:[{turn:1,actions:[{kind:'np',actor:33},
  {kind:'master',skill:1,target:null}]}]}),catalog);
 assert.deepEqual(result.turns,[{turn:1,written:1}]);
 assert.match(result.failed[0],/宝具出卡后/);
});

test('the verified AT2 SSE streams replay two turns, a swap and an unresolved name',()=>{
 const identities=[504500,500800,604200,505300];
 const publicCatalog:Catalog={...catalog,servants:identities.map((id,index)=>({...catalog.servants[index],id}))};
 const captured=(basename:string)=>{
  const reader=new EventStreamReader();
  const path=new URL('../../../tests/fixtures/ai_team/'+basename+'.sse',import.meta.url);
  const wire=readFileSync(path,'utf-8');
  const frames=wire.match(/[\s\S]{1,37}/g)?.flatMap(chunk=>reader.feed(chunk))??[];
  reader.finish();
  assert.deepEqual(frames.slice(-3).map(frame=>frame.event),['plan','reply','done']);
  const frame=frames.find(item=>item.event==='plan');
  assert.ok(frame);
  return frame.data;
 };
 const two=newBattle();
 const twoResult=compilePlan(two,captured('plan-two-turns'),publicCatalog);
 assert.deepEqual(twoResult.turns,[{turn:1,written:2},{turn:2,written:2}]);
 assert.equal(twoResult.failed.length,0);
 assert.deepEqual(members(two).slice(0,3).map(member=>member.svtId),identities.slice(0,3));
 const swap=newBattle();
 assert.deepEqual(compilePlan(swap,captured('plan-swap'),publicCatalog).failed,[]);
 assert.deepEqual(swap.delegate.replaceMemberIndexes,[[0,0]]);
 assert.equal(rosterAt(swap,swap.actions.length)[0].svtId,505300);
 const ambiguous=newBattle(),unresolved=captured('plan-ambiguous');
 assert.match(unresolved.unresolved[0].text,/卫宫.+多个从者/);
 assert.deepEqual(unresolved.unresolved[0].slots,[1]);
 assert.deepEqual(compilePlan(ambiguous,unresolved,publicCatalog).failed,[]);
 assert.equal(members(ambiguous)[0],null);
 assert.equal(members(ambiguous)[1].svtId,500800);
});

test('the preview card draws the six slots applying would leave, with bond fills, issues and one summary line per turn',()=>{
 const data=fixture();
 data.team.backupSvts=[null,null,null];
 for(const member of members(data))if(member)member.supportType='none';
 const value=readPlan(plan({team:[{slot:1,svtId:11,support:false,equipId:null},{slot:2,svtId:22,support:false,equipId:9001},{slot:3,svtId:22,support:true,equipId:null}],mysticCodeId:210,
  turns:[{turn:1,mode:'replace',actions:[{kind:'skill',actor:1,skill:1,target:null,enemy:null},
   {kind:'skill',actor:2,skill:1,target:null,enemy:null},{kind:'skill',actor:2,skill:2,target:2,enemy:null},{kind:'skill',actor:2,skill:3,target:null,enemy:null},
   {kind:'master',skill:1,target:2},{kind:'np',actor:2},{kind:'np',actor:3}]},{turn:2,mode:'append',actions:[]}],
  unresolved:[{text:'第 2 回合第 1 个动作：第 5 位尚未确定从者，请先确认编队。',slots:[],turn:2},{text:'自有从者 乙 出现在第 2、3 位，同一从者只能上场一名。',slots:[2,3],turn:null}],
  bond:{summary:{beforeBond:1,afterBond:2,beforeCost:3,afterCost:4,costLimit:117},changes:[],warnings:[],patch:[
   {slot:2,svtId:22,added:false,member:null,equips:{equip1:{id:9001,limitBreak:true}}},
   {slot:4,svtId:44,added:true,member:{svtId:44,supportType:'none',equip1:{id:9001,limitBreak:true}},equips:{}}]}}));
 const {draft}=previewPlan(data,value,catalog);
 const roster=previewRoster(data,value,draft);
 assert.deepEqual(roster.map(slot=>[slot.member?.svtId??null,slot.changed]),[[11,false],[22,true],[22,true],[44,true],[null,false],[null,false]]);
 assert.equal(roster[2].member?.support,true);
 assert.deepEqual(roster[1].member?.equips[0],{id:9001,lv:null,limitBreak:true});
 assert.deepEqual(roster[3].mark,{tone:'substitute',label:'补位'});
 // Marks come from the slots a note names; the turn note's「第 5 位」marks nothing.
 assert.deepEqual(roster.map(slot=>slot.mark?.label??null),[null,'待确认','待确认','补位',null,null]);
 assert.deepEqual(planTurnLines(value,catalog,members(draft)),[
  {turn:1,issue:false,text:'T1：甲 S1 · 乙 S1/S2→自己/S3 · 御主 S1→2号位 · 宝具 2、3'},
  {turn:2,issue:true,text:'T2（追加）：无动作'}]);
});

test('member fields change only what the preview names and keep the rest of the member',()=>{
 const data=fixture();
 Object.assign(members(data)[0],{lv:80,tdLv:2,equip1:{id:9001,limitBreak:false}});
 members(data)[1].supportType='friend';
 const value=readPlan(plan({team:[
  {slot:1,svtId:11,support:false,equipId:null,grandSvt:true,skillLvs:[10,9,8]},
  {slot:2,svtId:22,support:true,equipId:9001,equips:[{id:9001,lv:null,limitBreak:true},{id:9002,lv:100,limitBreak:null}]},
  {slot:3,svtId:33,support:false,equipId:9001,equips:[{id:9001,lv:null,limitBreak:null},{id:9002,lv:null,limitBreak:null}],tdLv:5,appendLvs:[0,10]},
 ]}));
 const result=compilePlan(data,value,catalog);
 const [first,second,third]=members(data);
 assert.deepEqual({lv:first.lv,tdLv:first.tdLv,grandSvt:first.grandSvt,skillLvs:first.skillLvs,equip1:first.equip1},
  {lv:80,tdLv:2,grandSvt:true,skillLvs:[10,9,8],equip1:{id:9001,limitBreak:false}});
 assert.deepEqual(second.equip1,{id:9001,limitBreak:true,candidates:[{id:9002,lv:100}]});
 assert.equal(third.tdLv,5);
 assert.deepEqual(third.appendLvs,[0,10]);
 assert.deepEqual(third.equip1,{id:9001});
 assert.deepEqual(result.failed,['编队第 3 位礼装 #9002：自有从者只记录首选礼装，这个候选未写入。']);
 // The editor's own rules: a repeated candidate is refused, and clearing 冠位 leaves the grand equipment as the checkbox does.
 const again=fixture();
 Object.assign(members(again)[1],{supportType:'friend',grandSvt:true,equip2:{bondEffect:'np50'},equip3:{id:9002}});
 const repeat=compilePlan(again,readPlan(plan({team:[{slot:2,svtId:22,support:true,equipId:9001,grandSvt:false,
  equips:[{id:9001,lv:null,limitBreak:null},{id:9001,lv:null,limitBreak:null},{id:9002,lv:null,limitBreak:null}]}]})),catalog);
 assert.equal(repeat.failed.length,1);
 assert.match(repeat.failed[0],/编队第 2 位礼装 礼装：.*候选/);
 assert.deepEqual(members(again)[1].equip1,{id:9001,candidates:[{id:9002}]});
 assert.deepEqual([members(again)[1].grandSvt,members(again)[1].equip2,members(again)[1].equip3],[false,{bondEffect:'np50'},{id:9002}]);
 assert.deepEqual(planMemberLines(value,catalog),[
  '1 号位 甲：冠位 ✓，技能 10/9/8',
  '2 号位 乙：礼装 礼装（满破） 或 礼装 #9002 Lv.100',
  '3 号位 丙：宝具 5，追加 0/10，礼装 礼装 或 礼装 #9002']);
 assert.throws(()=>readPlan(plan({team:[{slot:1,svtId:11,support:false,equipId:null,tdLv:'5' as any}]})));
});

test('a turn-only preview names the workshop members it leaves in place',()=>{
 const party=[{svtId:11},{svtId:22},{svtId:33}];
 const value=plan({turns:[{turn:1,mode:'replace',actions:[{kind:'master',skill:2,target:1},{kind:'np',actor:2}]}]});
 assert.deepEqual(planTurnLines(value,catalog,party).map(line=>line.text),['T1：御主 S2→1号位 · 宝具 2']);
 const skills=plan({turns:[{turn:1,mode:'replace',actions:[{kind:'skill',actor:2,skill:1,target:1,enemy:null}]}]});
 assert.deepEqual(planTurnLines(skills,catalog,party).map(line=>line.text),['T1：乙 S1→1号位']);
});

test('the preview roster shows workshop slots as they stand and keeps what a field-only change leaves',()=>{
 const data=fixture();
 Object.assign(members(data)[0],{equip1:{id:900,limitBreak:true}});
 members(data)[1].supportType='friend';
 members(data)[3].grandSvt=true;
 data.team.onFieldSvts[2]=null;
 const value=plan({team:[{slot:1,svtId:11,support:false,equipId:null,grandSvt:true}]});
 const roster=previewRoster(data,value,previewPlan(data,value,catalog).draft);
 assert.deepEqual(roster.map(slot=>[slot.member?.svtId??null,slot.changed]),[[11,true],[22,false],[null,false],[44,false],[55,false],[66,false]]);
 // Naming only a field keeps the workshop's equipment; the support and grand badges come from the members themselves.
 assert.equal(roster[0].member!.equips[0]!.id,900);
 assert.equal(roster[0].member!.grandSvt,true);
 assert.equal(roster[1].member!.support,true);
 assert.equal(roster[3].member!.grandSvt,true);
});

test('workshop checks preview real actions on a copy, distinguish failed actions and cooldown notices',()=>{
 const data=fixture(),original=structuredClone(data);
 const skill={kind:'skill',actor:1,skill:1,target:null,enemy:null} as const;
 const change=plan({turns:[
  {turn:1,mode:'replace',actions:[skill]},
  {turn:2,mode:'replace',actions:[skill,{kind:'np',actor:4}]},
 ]});
 const check=workshopCheck(data,change,catalog,117);
 assert.deepEqual(data,original);
 assert.equal(check.failed.length,1);
 assert.match(check.failed[0],/第 2 回合/);
 assert.equal(check.warnings.length,1);
 assert.match(check.warnings[0],/第 2 回合.*基础 CD/);
 const applied=structuredClone(data);
 compilePlan(applied,change,catalog);
 assert.deepEqual(check.data,applied);
});

test('an over-budget preview stays editable and reports the editor COST warning',()=>{
 const priced={...catalog,servants:catalog.servants.map(row=>({...row,cost:16}))};
 const check=workshopCheck(fixture(),plan({}),priced,50);
 assert.equal(check.failed.length,0);
 assert.ok(check.warnings.some(x=>x.includes('COST')));
});
