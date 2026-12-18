import type {ServantBond} from './model';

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

type Target = typeof bondScopes[number][3];
const seven = ['saber','archer','lancer','rider','caster','assassin','berserker'].map(key=>key+'_class');

// Same semantics as agent/custom/bond_matcher.py. Never combine two different forms.
function matches(target:Target, tags:Set<string>) {
 switch(target){
  case 'lawful_good': return tags.has('lawful') && tags.has('good');
  case 'lawful_female': return tags.has('lawful') && tags.has('female');
  case 'star_or_evil': return tags.has('star_power') || tags.has('evil');
  case 'chaotic_seven': return tags.has('chaotic') && seven.some(key=>tags.has(key));
  default: return tags.has(target);
 }
}

// null means ineligible, an empty list means the base tags suffice.
export function eligibleForms(bond:ServantBond|null|undefined,target:Target):string[]|null {
 const base = bond?.tags ?? [];
 if(matches(target,new Set(base))) return [];
 const forms:string[] = [];
 const check = (name:string,tags:string[])=>{
  if(matches(target,new Set([...base,...tags]))) forms.push(name);
 };
 for(const [key,tags] of Object.entries(bond?.tags_by_ascension??{})) check('灵基 '+key,tags);
 const costumes = bond?.tags_by_costume;
 if(Array.isArray(costumes)) check('特定灵衣',costumes);
 else for(const [key,tags] of Object.entries(costumes??{})) check('灵衣 '+key,tags);
 return forms.length ? forms : null;
}
