import type {ServantBond} from './model';
import {bondLookupForms} from './bondProjection';

// One representative per permanent target. The seven 英灵逢魔 cards share a scope and rate.
export const bondScopes = [
 [9407480,'来自NFF的爱','兽科','beast_species'],
 [9407740,'迦勒底之晨','活在当下的人类','living_human'],
 [9407850,'检查报告','秩序且善','lawful_good'],
 [9408390,'至诚的一针','拥有灵衣之人','has_sprite'],
 [9408590,'献给幸福的新娘','秩序且女性','lawful_female'],
 [9408800,'异星之神','星之力或恶','star_or_evil'],
 [9408990,'迦勒底之人','混沌且七骑士','chaotic_seven'],
 [9409210,'记忆的大图书馆','中立','neutral'],
 [9409320,'流转的剑圣','剑阶','saber_class'],
 [9408220,'秘密任务','骑阶','rider_class'],
 [9408060,'手稿之翼','术阶','caster_class'],
 [9409490,'枪械商人','杀阶','assassin_class'],
 [9409790,'无慈悲而无余地','狂阶','berserker_class'],
 [9308100,'英灵逢魔系列','FSN 从者','fsn'],
] as const;

export type Target = typeof bondScopes[number][3];
const seven = ['saber','archer','lancer','rider','caster','assassin','berserker'].map(key=>key+'_class');

type Forms = ReturnType<typeof bondLookupForms>;
function matches(target:Target,{tags,alignment,attribute,gender}:Forms['base']) {
 switch(target){
  case 'lawful_good': return alignment.has('lawful') && attribute.has('good');
  case 'lawful_female': return alignment.has('lawful') && gender.has('female');
  case 'star_or_evil': return tags.has('star_power') || attribute.has('evil');
  case 'chaotic_seven': return alignment.has('chaotic') && seven.some(key=>tags.has(key));
  case 'neutral': return alignment.has('neutral');
  default: return tags.has(target);
 }
}

// null means ineligible, [] means no form restriction. An aggregate base tag
// cannot override a narrower ascension rule (e.g. U-Olga's star power).
export function matchScope(forms:Forms,target:Target) {
 return matchingForms(forms,projection=>matches(target,projection));
}

export function matchingForms({base,ascensions,costumes}:Forms,test:(form:Forms['base'])=>boolean):string[]|null {
 const stages=ascensions.filter(([,projection])=>test(projection));
 if(ascensions.length ? stages.length===ascensions.length : test(base))return [];
 const forms=stages.map(([key])=>'灵基 '+key);
 for(const [name,projection] of costumes){
  if(!test(base)&&test(projection))forms.push(name);
 }
 return forms.length?forms:null;
}

export function eligibleForms(bond:ServantBond|null|undefined,target:Target) {
 return matchScope(bondLookupForms(bond),target);
}

export function lookupHits(bond:ServantBond|null|undefined) {
 const forms=bondLookupForms(bond);
 return bondScopes.map(([,,,target])=>matchScope(forms,target));
}

// Base matches hold in every form. For an intersection, require one shared form.
export function combineForms(matches:(string[]|null)[],mode:'all'|'any'):string[]|null {
 if(!matches.length)return [];
 const hits=matches.filter((forms):forms is string[]=>forms!==null);
 if(mode==='any'){
  if(!hits.length)return null;
  if(hits.some(forms=>!forms.length))return [];
  return [...new Set(hits.flat())];
 }
 if(hits.length!==matches.length)return null;
 const conditions=hits.filter(forms=>forms.length);
 if(!conditions.length)return [];
 const shared=conditions[0].filter(form=>conditions.every(forms=>forms.includes(form)));
 return shared.length?shared:null;
}
