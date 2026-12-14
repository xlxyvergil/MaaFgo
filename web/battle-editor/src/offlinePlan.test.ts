import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {gunzipSync} from 'node:zlib';
import {randomBytes} from 'node:crypto';
import {encodeOfflinePlan} from './offlinePlan';

test('inline source preserves unsaved edits, actions and extensions across compression chunks',async()=>{
 const plan=JSON.parse(readFileSync(new URL('../../../tests/fixtures/battle_editor/chaldea_94255.json',import.meta.url),'utf8'));
 plan.team.name='手机端 · 未保存的修改 🎴';
 plan.maaAdvancedStrategy={enabled:true};
 plan.futureField=[false,0,null,randomBytes(32000).toString('base64')];
 const before=structuredClone(plan);
 const text=await encodeOfflinePlan(plan);
 assert.match(text,/^data=GH4sI[A-Za-z0-9_-]+$/);
 const json=gunzipSync(Buffer.from(text.slice('data=G'.length),'base64url')).toString('utf8');
 assert.deepEqual(JSON.parse(json),before);
 assert.deepEqual(plan,before);
});

test('missing team prompts the user to set up the party before copying',async()=>{
 for(const team of [undefined,null,[],false]){
  await assert.rejects(encodeOfflinePlan({team,actions:[]}),/设置队伍/);
 }
});
