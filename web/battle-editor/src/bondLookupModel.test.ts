import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {bondScopes,eligibleForms} from './bondLookupModel';

test('the listed scopes and rates agree with the offline equip catalog',()=>{
 const {equips}=JSON.parse(readFileSync(new URL('../../../agent/custom/equip_list.json',import.meta.url),'utf8'));
 for(const [id,name,,target] of bondScopes){
  const equip=equips.find((e:{id:string})=>Number(e.id)===id);
  assert.equal(equip.bond.target,target,name);
  assert.deepEqual(equip.bond.atlas_effects.map((e:{percent_bonus:number})=>e.percent_bonus),target==='fsn'?[10]:[4,20],name);
 }
});

test('compound conditions require a single eligible form',()=>{
 const bond={tags:['female'],tags_by_ascension:{'1-2':['lawful'],'3-4':['good']},tags_by_costume:['beast_species']};
 assert.equal(eligibleForms(bond,'lawful_good'),null);
 assert.deepEqual(eligibleForms(bond,'lawful_female'),['灵基 1-2']);
 assert.deepEqual(eligibleForms(bond,'beast_species'),['特定灵衣']);
 assert.equal(eligibleForms(undefined,'neutral'),null);
});

test('star or evil, chaotic seven classes and unconditional matches',()=>{
 for(const tag of ['star_power','evil']) assert.deepEqual(eligibleForms({tags:[tag]},'star_or_evil'),[]);
 assert.equal(eligibleForms({tags:['chaotic','ruler_class']},'chaotic_seven'),null);
 assert.deepEqual(eligibleForms({tags:['chaotic','caster_class']},'chaotic_seven'),[]);
 assert.deepEqual(eligibleForms({tags:['neutral'],tags_by_costume:['neutral']},'neutral'),[]);
});
