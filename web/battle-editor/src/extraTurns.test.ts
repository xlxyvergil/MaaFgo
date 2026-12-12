import test from 'node:test';
import assert from 'node:assert/strict';
import {appendNPEntry,appendSkillEntry,assertEditable,clone,newBattle,remapSlots,turnsOf,writeTurns} from './model';
import type {Catalog,Json} from './model';
import {editExtraTurn,editTurnList,extraTurnsOf,locateExtraTurn,projectExtraTurn} from './extraTurns';
import {previewTurn} from './battlePreview';
import {reconcileSpecialSkillChoices,setEntrySpecialSkillChoice} from './specialSkillChoices';
import type {SpecialSkillChoiceGroup} from './specialSkillChoices';

const ids=[11,22,33,44,55,66];
const selection:SpecialSkillChoiceGroup={id:'choose',servantIds:ids,skillNumbers:[2],field:'skillActSelectSelections',options:[{value:0,label:'保留'},{value:1,label:'消耗'}],defaultValue:1};
const catalog:Catalog={
 equips:[],mysticCodes:[{id:210,name:'换人服',skills:[{id:1,num:1,name:'强化',coolDown:Array(10).fill(11)}]}],
 servants:ids.map(id=>({id,name:String(id),cards:[1,1,2,2,3],skills:[0,1,2].map(index=>({id:id*10+index,name:String(index),num:index+1,coolDown:Array(10).fill(6)}))})),
 specialSkillChoices:{schemaVersion:1,groups:[selection]},
};
const attack=(extras?:Json[]):Json=>({type:'attack',attacks:[],...(extras?{maaExtraTurns:extras}:{})});
const skill=(svt:number|null=0,skill=0):Json=>({type:'skill',svt,skill});
const child=(...steps:Json[]):Json=>({actions:[...steps,attack()]});
function fixture(...actions:Json[]) {
 const data=newBattle();
 const party=ids.map(svtId=>({svtId,skillLvs:[10,10,10]}));
 data.team.onFieldSvts=party.slice(0,3);data.team.backupSvts=party.slice(3);
 data.actions=actions;
 return data;
}

test('ordinary imports stay flat. Adding to a trailing skill closes the parent and adding from a child inserts a sibling',()=>{
 const data=fixture(attack(),skill()),turns=clone(turnsOf(data,catalog));
 assert.deepEqual(turns.map(extraTurnsOf),[[],[]]);
 const at={parent:1,extra:null};
 const first=editTurnList(turns,{kind:'addExtra',at})!;
 assert.deepEqual(first,{parent:1,extra:0});
 editTurnList(turns,{kind:'addExtra',at});
 extraTurnsOf(turns[1])[1].future='tail';
 assert.deepEqual(editTurnList(turns,{kind:'addExtra',at:first}),{parent:1,extra:1});
 writeTurns(data,turns,catalog);
 assert.deepEqual(data.actions,[attack(),skill(),attack([child(),child(),{...child(),future:'tail'}])]);
 assertEditable(data);
 assert.deepEqual(locateExtraTurn(turnsOf(data),'actions[2].maaExtraTurns[1].actions[0].attacks[0]'),{parent:1,extra:1,action:0});
 assert.deepEqual(locateExtraTurn(turnsOf(data),'actions[2].maaExtraTurns[2].delegate'),{parent:1,extra:2,action:null});
 assert.equal(locateExtraTurn(turnsOf(data),'actions[1]'),null);
});

test('drag and arrows reorder only siblings, parent operations retain the entire group and removing the final child erases the extension',()=>{
 const data=fixture(attack([child(skill(0)),child(skill(1))]),attack([child(skill(2))]));
 const turns=clone(turnsOf(data)),original=clone(turns);
 const first={parent:0,extra:0},second={parent:0,extra:1},main={parent:0,extra:null};
 for(const [at,to] of [[first,{parent:1,extra:0}],[first,main],[main,first],[main,{parent:20,extra:null}]]){
  assert.equal(editTurnList(turns,{kind:'move',at,to}),null);
  assert.deepEqual(turns,original);
 }
 editTurnList(turns,{kind:'move',at:first,to:second});
 editTurnList(turns,{kind:'duplicate',at:first});
 assert.deepEqual(extraTurnsOf(turns[0]),[child(skill(1)),child(skill(1)),child(skill(0))]);
 editTurnList(turns,{kind:'delete',at:first});
 editTurnList(turns,{kind:'move',at:main,to:{parent:1,extra:null}});
 editTurnList(turns,{kind:'duplicate',at:{parent:1,extra:null}});
 editTurnList(turns,{kind:'delete',at:first});
 editTurnList(turns,{kind:'delete',at:{parent:2,extra:0}});
 writeTurns(data,turns,catalog);
 assert.deepEqual(data.actions,[attack(),attack([child(skill(1)),child(skill(0))]),attack([child(skill(0))])]);
});

test('cooldowns include the current parent and earlier siblings, never branches of preceding main turns',()=>{
 const data=fixture(attack([child(skill(2))]),skill(),skill(null),attack([child(skill(1)),child()]),attack());
 const original=clone(data),projected=projectExtraTurn(data,1,1,catalog);
 const preview=previewTurn(projected,catalog,3);
 assert.deepEqual(preview.front.map(m=>m.skills[0].remainingMax),[4,5,0]);
 assert.equal(preview.master.skills[0].remainingMax,9);
 assert.equal(preview.front[1].skills[0].usedThisTurn,false);
 assert.deepEqual(previewTurn(data,catalog,2).front.map(m=>m.skills[0].remainingMax),[5,0,0]);
 assert.deepEqual(projected.maaAdvancedStrategy,data.maaAdvancedStrategy);
 assert.deepEqual(data,original);
});

test('the same skill queue, attack and retirement editors modify only the selected child',()=>{
 const data=fixture(skill(),attack([child(),child()]),skill(2),attack()),original=clone(data);
 editExtraTurn(data,0,0,catalog,d=>appendSkillEntry(d,1,{raw:{type:'retire',svt:1},index:0},catalog));
 editExtraTurn(data,0,1,catalog,d=>appendSkillEntry(d,2,{raw:skill(1),index:0},catalog));
 editExtraTurn(data,0,1,catalog,d=>appendNPEntry(d,2,1,catalog));
 const [first,second]=data.actions[1].maaExtraTurns;
 assert.deepEqual(first.actions[0].actor,{initialSlot:1,svtId:22});
 assert.deepEqual(second.actions[0].actor,{initialSlot:3,svtId:44});
 assert.deepEqual(second.actions[1].attacks,[{svt:1,isTD:true,card:-1,actor:{initialSlot:3,svtId:44}}]);
 assert.equal(previewTurn(projectExtraTurn(data,0,1,catalog),catalog,2).front[1].member?.svtId,44);
 assert.equal(previewTurn(data,catalog,1).front[1].member?.svtId,22);
 delete data.actions[1].maaExtraTurns;
 delete original.actions[1].maaExtraTurns;
 assert.deepEqual(data,original);
});

test('swap pairs and special options are scoped independently, preserving defaults, the next main turn and unknown delegate fields',()=>{
 const first={...child(skill(null,2),skill(1,1)),delegate:{replaceMemberIndexes:[[1,1]]}};
 const second={...child(skill(2,1)),delegate:{skillActSelectSelections:[0],future:true}};
 const data=fixture(skill(null,2),skill(0,1),attack([first,second]),skill(null,2),skill(1,1),attack());
 data.delegate={replaceMemberIndexes:[[0,0],[2,2]],skillActSelectSelections:[0,0]};
 const original=clone(data);
 const view=projectExtraTurn(data,0,1,catalog);
 assert.deepEqual(view.delegate,{replaceMemberIndexes:[[0,0],[1,1]],skillActSelectSelections:[0],future:true});
 const choices=turnsOf(view,catalog).flatMap(turn=>turn.entries.flatMap(entry=>entry.specialChoice?[entry.specialChoice]:[]));
 assert.deepEqual(choices.map(item=>[item.value,item.source]),[[0,'queue'],[1,'default'],[0,'queue']]);
 assert.deepEqual(previewTurn(view,catalog,2).front.map(m=>m.member?.svtId),[44,55,33]);
 editExtraTurn(data,0,1,catalog,d=>{
  const list=clone(turnsOf(d,catalog));
  setEntrySpecialSkillChoice(list[2].entries[0],selection,1);
  writeTurns(d,list,catalog);
 });
 editExtraTurn(data,0,1,catalog,d=>appendSkillEntry(d,2,{raw:skill(null,2),index:0,paired:true,replacement:[2,2]},catalog));
 assert.deepEqual(second.delegate,{skillActSelectSelections:[1],future:true,replaceMemberIndexes:[[2,2]]});
 assert.deepEqual(data.delegate,original.delegate);
 assert.deepEqual(first,original.actions[2].maaExtraTurns[0]);
});

test('the first explicit child choice does not activate a queue on the main turn or another child',()=>{
 const data=fixture(skill(0,1),attack([child(skill(1,1)),child(skill(2,1))]));
 editExtraTurn(data,0,1,catalog,d=>{
  const list=clone(turnsOf(d,catalog));
  setEntrySpecialSkillChoice(list[2].entries[0],selection,0);
  writeTurns(d,list,catalog);
 });
 assert.equal(data.delegate,undefined);
 assert.equal(data.actions[1].maaExtraTurns[0].delegate,undefined);
 assert.deepEqual(data.actions[1].maaExtraTurns[1].delegate,{skillActSelectSelections:[0]});
});

test('explicitly confirming the default after a parent choice creates only the selected child queue',()=>{
 const data=fixture(skill(0,1),attack([child(skill(1,1)),child(skill(2,1))]));
 data.delegate={skillActSelectSelections:[0]};
 const extra=data.actions[1].maaExtraTurns[0];
 const projected=projectExtraTurn(data,0,0,catalog);
 assert.equal(turnsOf(projected,catalog)[1].entries[0].specialChoice?.source,'default');
 editExtraTurn(data,0,0,catalog,d=>appendNPEntry(d,1,1,catalog));
 assert.equal(extra.delegate,undefined);
 editExtraTurn(data,0,0,catalog,d=>{
  const turns=clone(turnsOf(d,catalog));
  setEntrySpecialSkillChoice(turns[1].entries[0],selection,selection.defaultValue);
  writeTurns(d,turns,catalog);
 });
 assert.deepEqual(extra.delegate,{skillActSelectSelections:[1]});
 assert.deepEqual(data.delegate,{skillActSelectSelections:[0]});
 assert.equal(data.actions[1].maaExtraTurns[1].delegate,undefined);
 const all=turnsOf(projectExtraTurn(data,0,1,catalog),catalog);
 assert.deepEqual(all.map(turn=>turn.entries[0].specialChoice?.source),['queue','queue','default']);
});

test('team changes follow swaps through siblings, preserve independent choices and block menu substitution',()=>{
 const choices:Catalog={...catalog,specialSkillChoices:{schemaVersion:1,groups:[
  {...selection,servantIds:[11,44]},{...selection,id:'other-menu',servantIds:[22]},
 ]}};
 const first={...child(skill(null,2)),delegate:{replaceMemberIndexes:[[0,0]]}};
 const second={...child(skill(0,1)),delegate:{skillActSelectSelections:[0]}};
 const later={...child(skill(0,1)),delegate:{skillActSelectSelections:[1]}};
 const before=fixture(attack([first,second]),attack([later]));
 const changed=clone(before);changed.team.backupSvts[0].svtId=22;
 assert.throws(()=>reconcileSpecialSkillChoices(before,changed,choices),/第 1 回合的额外回合 2/);
 const mainChange=clone(before);mainChange.team.onFieldSvts[0].svtId=22;
 assert.throws(()=>reconcileSpecialSkillChoices(before,mainChange,choices),/第 2 回合的额外回合 1/);
 const safe=clone(before);safe.team.onFieldSvts[2].svtId=55;
 reconcileSpecialSkillChoices(before,safe,choices);
 assert.deepEqual(safe.actions,before.actions);
});

test('a newly eligible skill uses its own default without taking a later explicit choice',()=>{
 const choices:Catalog={...catalog,specialSkillChoices:{schemaVersion:1,groups:[{...selection,servantIds:[22,33]}]}};
 const extra={...child(skill(0,1),skill(1,1)),delegate:{skillActSelectSelections:[0]}};
 const before=fixture(attack([extra]));
 const changed=clone(before);changed.team.onFieldSvts[0].svtId=33;
 reconcileSpecialSkillChoices(before,changed,choices);
 assert.deepEqual(changed.actions[0].maaExtraTurns[0].delegate,{skillActSelectSelections:[1,0]});
 assert.deepEqual(before.actions[0].maaExtraTurns[0].delegate,{skillActSelectSelections:[0]});
 assert.equal(changed.delegate,undefined);
});

test('formation-wide slot remapping reaches child actions and guards against optional swaps',()=>{
 const extra=child({...skill(0),options:{playerTarget:1}});
 extra.actions[1].attacks=[{svt:1,isTD:true,card:-1}];
 const data=fixture(attack([extra]));
 remapSlots(data,0,1);
 assert.deepEqual(extra.actions[0],{...skill(1),options:{playerTarget:0}});
 assert.equal(extra.actions[1].attacks[0].svt,0);
 assert.throws(()=>remapSlots(fixture(attack([child(skill(null,2))])),0,1),/换人/);
});

test('invalid or nested branches cannot crash the editor or silently become ordinary turns',()=>{
 for(const extra of [null,{},[],{actions:[]},{actions:[null,attack()]},{actions:[skill()]},{actions:[attack(),attack()]},{actions:[attack([child()])]},{...child(),maaExtraTurns:[child()]},{actions:[attack()],delegate:[]}]){
  assert.throws(()=>assertEditable(fixture({...attack(),maaExtraTurns:[extra]})),/额外回合/);
 }
 assert.throws(()=>assertEditable(fixture({...skill(),maaExtraTurns:[child()]})),/额外回合/);
 assert.throws(()=>assertEditable(fixture({...attack(),maaExtraTurns:{}})),/额外回合/);
});
