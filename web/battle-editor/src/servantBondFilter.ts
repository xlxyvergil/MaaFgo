import type {Servant} from './model';

export type BondRange={min?:number;max?:number};
type BondLevels=Record<string,number>|undefined;

const validLevel=(level:number|undefined):level is number=>
 typeof level==='number'&&Number.isInteger(level)&&level>=0&&level<=15;
const validId=(id:number)=>Number.isSafeInteger(id)&&id>0;

export function hasBondLevels(levels:BondLevels):boolean {
 return !!levels&&Object.entries(levels).some(([key,level])=>
  validId(Number(key))&&String(Number(key))===key&&validLevel(level));
}

/** Alternate forms share a servant. Conflicting records cannot establish a level. */
export function getBondLevel(levels:BondLevels,servant:Servant):number|undefined {
 if(!levels)return undefined;
 let result:number|undefined;
 for(const id of [servant.id,...(servant.aliases??[]).map(Number)]){
  if(!validId(id))continue;
  const level=levels[id];
  if(!validLevel(level))continue;
  if(result!==undefined&&result!==level)return undefined;
  result=level;
 }
 return result;
}

export function matchesBondRange(level:number|undefined,{min,max}:BondRange):boolean {
 if(min===undefined&&max===undefined)return true;
 return validLevel(level)&&(min===undefined||level>=min)&&(max===undefined||level<=max);
}

/** Update the entire filtered list while keeping exclusions outside it in order. */
export function updateBondExclusions(excluded:readonly number[],matches:readonly Servant[],exclude:boolean):number[] {
 const ids=new Set(excluded.filter(validId));
 for(const {id,aliases} of matches){
  if(!validId(id))continue;
  for(const alias of aliases??[])if(Number(alias)!==id)ids.delete(Number(alias));
  if(exclude)ids.add(id);
  else ids.delete(id);
 }
 return [...ids];
}
