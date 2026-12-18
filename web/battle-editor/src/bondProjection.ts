import type {ServantBond} from './model';

export const stringList=(value:unknown):string[]=>Array.isArray(value)?value.filter((item):item is string=>typeof item==='string'):[];
const alignmentValues=new Set(['lawful','neutral','chaotic']);
const attributeValues=new Set(['good','balanced','evil','summer','madness']);
const genderValues=new Set(['male','female','unknown']);
const subAttributeValues=new Set(['sky','earth','human','star','beast']);
export interface BondProjection {tags:Set<string>;alignment:Set<string>;attribute:Set<string>;gender:Set<string>;subAttribute:Set<string>}
function bondTagProjection(tags:unknown):BondProjection {
 const result:BondProjection={tags:new Set(),alignment:new Set(),attribute:new Set(),gender:new Set(),subAttribute:new Set()};
 for(const raw of stringList(tags)){
  result.tags.add(raw);
  if(alignmentValues.has(raw))result.alignment.add(raw);
  if(attributeValues.has(raw))result.attribute.add(raw);
  if(genderValues.has(raw))result.gender.add(raw);
  // Only known alignment compounds are decomposed. star_power and beast tags
  // must never be mistaken for a sub-attribute or class/species.
  const compound=raw.match(/^(lawful|neutral|chaotic)_(good|neutral|balanced|evil|summer|madness|male|female|unknown)$/);
  if(compound){result.alignment.add(compound[1]);const value=compound[2]==='neutral'?'balanced':compound[2];result.tags.add(compound[1]);result.tags.add(value);if(attributeValues.has(value))result.attribute.add(value);if(genderValues.has(value))result.gender.add(value);}
 }
 return result;
}
export function baseBondProjection(bond:ServantBond|undefined|null):BondProjection {
 const result=bondTagProjection(bond?.tags);
 if(bond?.alignment&&alignmentValues.has(bond.alignment))result.alignment.add(bond.alignment);
 const attribute=bond?.attribute==='neutral'?'balanced':bond?.attribute;
 if(attribute&&attributeValues.has(attribute))result.attribute.add(attribute);
 if(bond?.gender&&genderValues.has(bond.gender))result.gender.add(bond.gender);
 if(bond?.sub_attribute&&subAttributeValues.has(bond.sub_attribute))result.subAttribute.add(bond.sub_attribute);
 return result;
}
function cloneProjection(value:BondProjection):BondProjection {return {tags:new Set(value.tags),alignment:new Set(value.alignment),attribute:new Set(value.attribute),gender:new Set(value.gender),subAttribute:new Set(value.subAttribute)};}
export function conditionalProjections(base:BondProjection,groups:[string,string[]][]):[string,BondProjection][] {
 const conditions=groups.map(([name,tags])=>({name,projection:bondTagProjection(tags)}));
 const seed=cloneProjection(base),touchedTags=new Set(conditions.flatMap(item=>[...item.projection.tags]));
 for(const tag of touchedTags)seed.tags.delete(tag);
 if(conditions.some(item=>item.projection.alignment.size))seed.alignment.clear();
 if(conditions.some(item=>item.projection.attribute.size))seed.attribute.clear();
 // A redundant lawful_female tag does not negate an explicit scalar female in
 // another ascension. Rebuild gender only when conditions give a conflicting
 // value; male/female tags and unknown can legitimately coexist in the base.
 const conflictingGender=conditions.some(item=>[...item.projection.gender].some(value=>!base.gender.has(value)));
 if(conflictingGender)seed.gender.clear();
 return conditions.map(({name,projection})=>{
  const result=cloneProjection(seed);
  for(const key of ['tags','alignment','attribute','gender'] as const)for(const value of projection[key])result[key].add(value);
  return [name,result];
 });
}
// The lookup needs the full set of forms, including those that do not match.
export function bondLookupForms(bond:ServantBond|null|undefined) {
 const base=baseBondProjection(bond);
 const ascensions=conditionalProjections(base,Object.entries(bond?.tags_by_ascension??{}));
 const costumes=bond?.tags_by_costume;
 const groups:[string,string[]][]=Array.isArray(costumes)
  ? (costumes.length?[['特定灵衣',costumes]]:[])
  : Object.entries(costumes??{}).map(([key,tags])=>['灵衣 '+key,tags]);
 return {base,ascensions,costumes:conditionalProjections(base,groups)};
}
