import test from 'node:test';
import assert from 'node:assert/strict';
import {createElement} from 'react';
import {readFileSync} from 'node:fs';
import {renderToStaticMarkup} from 'react-dom/server';
import {gunzipSync} from 'node:zlib';
import {BondRotation} from './BondRotation';
import {applyBondRotation,bondRotationError,isBondRotationActive,readBondRotation,toggleRotationSlot} from './bondRotationModel';
import {newBattle,type Catalog,type Json} from './model';
import {encodeOfflinePlan} from './offlinePlan';
import {prepareImportedBattle} from './chaldeaImport';
import {moveCandidate,parseRotationIds} from './rotationIds';
import {updateBondExclusions} from './servantBondFilter';

const catalog:Catalog={
 servants:[{id:100,name:'甲',aliases:['101'],cost:16},{id:200,name:'乙',cost:12},{id:300,name:'丙'}],
 equips:[],mysticCodes:[],inventory:{servants:[100,200],servantBondLevels:{101:0,200:9}},
};
const active={enabled:true,replaceMax:true,replaceNine:false,slots:[2,4,5,6],servantIds:[200,100]};
const dialog=(data:Json)=>renderToStaticMarkup(createElement(BondRotation,{catalog,data,onApply:()=>{},onClose:()=>{}}));

test('opening the dialog enables the draft only and keeps both conditions unchecked',()=>{
 const data=newBattle(),before=structuredClone(data);
 const settings=readBondRotation(data,catalog);
 assert.deepEqual(settings,{enabled:true,replaceMax:false,replaceNine:false,slots:[1,2,3,4,5,6],servantIds:[]});
 const html=dialog(data);
 assert.match(html,/role="switch" aria-checked="true"/);
 assert.doesNotMatch(html,/<input[^>]*checked=/);
 assert.match(html,/未选择候选从者.*羁绊停止设置仍然有效/);
 assert.doesNotMatch(html,/disabled=""[^>]*aria-describedby="rotation-hint"/);
 assert.equal(html.match(/aria-pressed="true"[^>]*>.*?号位<\/button>/g)?.length,6);
 for(const label of ['羁绊满时停止','任意羁绊9时停止','满羁绊换人','羁绊9换人','只看已选','全选加入','仅持有','最低羁绊等级','高级筛选'])assert.ok(html.includes(label),label);
 assert.doesNotMatch(html,/已排除|全选排除/);
 assert.deepEqual(data,before);
 applyBondRotation(data,settings);
 assert.equal(isBondRotationActive(data.maaBondRotation),false);
 assert.equal(bondRotationError(data.maaBondRotation),'');
});

test('reopening a disabled plan leaves it off until the enabled draft is applied',()=>{
 const data=newBattle();
 const disabled={...active,enabled:false};
 applyBondRotation(data,disabled);
 const draft=readBondRotation(data,catalog);
 assert.deepEqual(draft,active);
 assert.equal(isBondRotationActive(data.maaBondRotation),false);
 const html=dialog(data);
 assert.match(html,/尚未启用自动换人/);
 assert.match(html,/返回设置/);
 assert.match(html,/仅保存配置/);
 assert.deepEqual(data.maaBondRotation,disabled);
 applyBondRotation(data,draft);
 assert.equal(isBondRotationActive(data.maaBondRotation),true);
});

test('rotation buttons keep one-based positions and mark supports independently from the chosen slots',()=>{
 const data=newBattle();
 data.team.onFieldSvts=[{svtId:100}];
 data.team.backupSvts=[null,{svtId:200,supportType:'friend'}];
 data.maaBondRotation=active;
 const html=dialog(data);
 assert.match(html,/aria-pressed="false" title="甲"[^>]*>.*?1号位<\/button>/);
 assert.match(html,/aria-pressed="true" title="助战始终跳过"[^>]*>.*?5号位<small>助战<\/small>/);
 assert.match(html,/同一号位按「喂梦火 → 换人 → 停止」依次判断，只选第一项符合条件的操作/);
 assert.match(html,/若有号位触发停止，整队本轮不喂梦火、不换人/);
 assert.match(html,/未选中的号位不换人，仍按任务设置喂梦火或停止/);
 assert.match(html,/满羁绊自动喂梦火.*其他号位仍可触发停止/);
 data.maaBondRotation={...active,slots:[]};
 const invalid=dialog(data);
 assert.match(invalid,/请至少选择一个参与换人的号位。/);
 assert.match(invalid,/disabled=""[^>]*aria-describedby="rotation-hint"/);
});

test('a nonempty rotation pool requires a condition but no local cost limit',()=>{
 for(const [replaceMax,replaceNine] of [[true,false],[false,true],[true,true]]){
  assert.equal(bondRotationError({...active,replaceMax,replaceNine}),'');
 }
 assert.equal(bondRotationError({enabled:false}),'');
 assert.match(bondRotationError({...active,replaceMax:false}),/至少勾选/);
 assert.match(bondRotationError({...active,replaceNine:1}),/换人条件/);
 for(const ids of [null,true,'100',[true],[0],[1.1],['1']])assert.match(bondRotationError({...active,servantIds:ids}),/名单/);
 assert.match(bondRotationError({...active,servantIds:Array(1001).fill(1)}),/1000/);
 for(const limit of ['117',0,1.5,301])assert.equal(bondRotationError({...active,costLimit:limit}),'');
 const invalid={...active,replaceMax:false};
 const data={...newBattle(),maaBondRotation:invalid},before=structuredClone(data);
 assert.match(bondRotationError(data.maaBondRotation),/至少勾选/);
 assert.match(dialog(data),/disabled=""[^>]*aria-describedby="rotation-hint"/);
 assert.throws(()=>applyBondRotation(data,invalid),/至少勾选/);
 assert.deepEqual(data,before);
});

test('selection order survives aliases, bulk changes and reopening the dialog',()=>{
 const data={maaBondRotation:{...active,servantIds:[200,101,100,999]}};
 const settings=readBondRotation(data,catalog);
 assert.deepEqual(settings.servantIds,[200,100,999]);
 const html=dialog(data),cards:string[]=html.match(/<button\b[^>]*role="checkbox"[^>]*>.*?<\/button>/gs)??[];
 assert.match(cards[0],/羁绊 0.*COST 16.*候选顺序 2/);
 assert.match(cards[1],/羁绊 9.*候选顺序 1/);
 assert.match(cards[3],/图鉴未收录 #999.*候选顺序 3/);
 const all=updateBondExclusions(settings.servantIds,catalog.servants,true);
 assert.deepEqual(all,[200,100,999,300]);
 const removed=updateBondExclusions(all,[catalog.servants[1]],false);
 assert.deepEqual(updateBondExclusions(removed,[catalog.servants[1]],true),[100,999,300,200]);
});

test('rotation exposes queue controls and ID transfer in the same dialog',()=>{
 const html=dialog({maaBondRotation:active});
 const labels=(html.match(/<button\b[^>]*>.*?<\/button>/gs)??[]).map(button=>button.replace(/<[^>]*>/g,'').trim());
 for(const label of ['换入顺序','粘贴填入','复制 ID 列表'])assert.ok(labels.some(text=>text.startsWith(label)),label);
 assert.match(html,/游戏内的 COST 上限/);
});

test('pasted IDs accept collection numbers and aliases, preserving the first occurrence',()=>{
 const numbered={...catalog,servants:catalog.servants.map((s,i)=>({...s,collectionNo:i+1}))};
 assert.deepEqual(parseRotationIds('［Ｎｏ．３，１０１、1\n002；#2 | 100,300］',numbered),[300,100,200]);
 assert.deepEqual(parseRotationIds(active.servantIds.join(','),numbered),active.servantIds);
 assert.throws(()=>parseRotationIds(' , ；\n',numbered),/没有读到从者 ID/);
 for(const invalid of ['999','-100','2.5','100abc','#100']){
  assert.throws(()=>parseRotationIds('200, '+invalid+', 100',numbered),/已保留原名单/);
 }
});

test('moving a candidate leaves the previous order available for undo',()=>{
 const ids=[100,200,300];
 assert.deepEqual(moveCandidate(ids,0,2),[200,300,100]);
 assert.deepEqual(moveCandidate(ids,2,0),[300,100,200]);
 assert.deepEqual(ids,[100,200,300]);
 for(const [from,to] of [[0,0],[0,-1],[-1,2],[0,3],[3,1]])assert.equal(moveCandidate(ids,from,to),ids);
});

test('a multi-form candidate shows the maximum reserved cost even when her base cost is zero',()=>{
 const bundled=JSON.parse(readFileSync(new URL('../../../agent/battle_editor/data/catalog.json',import.meta.url),'utf8'));
 const mash={...bundled.servants.find((item:Json)=>item.id===800100),name:'玛修',cost:0};
 const html=renderToStaticMarkup(createElement(BondRotation,{
  data:newBattle(),catalog:{...catalog,servants:[mash]},onApply:()=>{},onClose:()=>{},
 }));
 assert.match(html,/预留 COST 16/);
});

test('editing, import and offline export preserve but ignore an old rotation cost limit',async()=>{
 const data:Json={...newBattle(),delegate:{actWeightSelections:[-1]},maaBondRotation:{enabled:false,costLimit:118,future:'keep'}};
 const team=structuredClone(data.team);
 applyBondRotation(data,active);
 assert.deepEqual(readBondRotation(data,catalog),active);
 assert.doesNotMatch(dialog(data),/rotation-limit|同步编队 COST 上限/);
 assert.deepEqual(data.team,team);
 assert.deepEqual(data.maaBondRotation,{...active,costLimit:118,future:'keep'});
 const imported=prepareImportedBattle(data);
 assert.deepEqual(imported.maaBondRotation,data.maaBondRotation);
 const text=await encodeOfflinePlan(imported);
 assert.deepEqual(JSON.parse(gunzipSync(Buffer.from(text.slice(6),'base64url')).toString('utf8')),imported);
});

const rotation = { enabled: true, replaceMax: false, replaceNine: true, servantIds: [100] }
const legacy = { ...rotation, costLimit: 118 }

test('旧方案缺少号位时默认全选，按号位切换并保存，不改动原方案', () => {
  const data = { ...newBattle(), maaBondRotation: legacy }
  const before = structuredClone(data)
  assert.equal(bondRotationError(legacy), '')
  const draft = readBondRotation(data, catalog)
  assert.deepEqual(draft.slots, [1, 2, 3, 4, 5, 6])
  draft.slots = toggleRotationSlot(draft.slots, 2)
  draft.slots = toggleRotationSlot(draft.slots, 1)
  draft.slots = toggleRotationSlot(draft.slots, 2)
  assert.deepEqual(draft.slots, [2, 3, 4, 5, 6])
  assert.deepEqual(data, before)
  const saved = newBattle()
  applyBondRotation(saved, draft)
  draft.slots.pop()
  assert.deepEqual(saved.maaBondRotation, { ...rotation, slots: [2, 3, 4, 5, 6] })
})

test('旧方案的换人 COST 原样保留，但不参与草稿或校验', () => {
  for (const costLimit of [118, 0, 301, '未知', null]) {
    const data = { ...newBattle(), maaBondRotation: { ...legacy, costLimit } }
    const draft = readBondRotation(data, catalog)
    assert.equal('costLimit' in draft, false)
    assert.equal(bondRotationError(data.maaBondRotation), '')
    applyBondRotation(data, { ...draft, servantIds: [200] })
    assert.deepEqual(data.maaBondRotation, { ...draft, servantIds: [200], costLimit })
  }
})

test('空数组及非法号位不会意外改成全选，禁用时可保留选择', () => {
  for (const slots of [[], null, true, '1', [7], [0], [1, 1], [1, '3'], [1.5], [true]]) {
    const value = { ...legacy, slots }
    const data = { ...newBattle(), maaBondRotation: value }
    assert.match(bondRotationError(value), /号位/)
    assert.deepEqual(readBondRotation(data, catalog).slots, [])
  }
  const data = newBattle()
  const draft = readBondRotation(data, catalog)
  draft.enabled = false
  draft.slots = []
  applyBondRotation(data, draft)
  assert.deepEqual(data.maaBondRotation.slots, [])
})

test('候选为空或未配置时，即使开关开启也不接管任务', () => {
  for (const dormant of [{ enabled: true }, { enabled: true, servantIds: [] }, { ...legacy, servantIds: [] }]) {
    const data = { ...newBattle(), maaBondRotation: dormant }
    assert.equal(bondRotationError(dormant), '')
    assert.equal(isBondRotationActive(dormant), false)
    assert.equal('costLimit' in readBondRotation(data, catalog), false)
  }
})

test('清空候选后保留选择，重新加入候选后才生效', () => {
  const data = newBattle()
  const settings = { ...rotation, slots: [1, 6] }
  applyBondRotation(data, settings)
  assert.equal(isBondRotationActive(data.maaBondRotation), true)
  applyBondRotation(data, { ...settings, servantIds: [] })
  assert.equal(isBondRotationActive(data.maaBondRotation), false)
  const draft = readBondRotation(data, catalog)
  assert.deepEqual(draft, { ...settings, servantIds: [] })
  applyBondRotation(data, { ...draft, servantIds: [200] })
  assert.equal(isBondRotationActive(data.maaBondRotation), true)
  assert.equal('costLimit' in data.maaBondRotation, false)
})
