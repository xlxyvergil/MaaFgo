import type {Catalog} from './model';

// The editor and MXU exchange canonical servant IDs, never sort positions.
export function parseRotationIds(text:string,catalog:Catalog):number[] {
 const normalized=text.normalize('NFKC').trim().replace(/^\[([\s\S]*)\]$/,'$1');
 const tokens=normalized.split(/[\s,、;|]+/).filter(Boolean);
 if(!tokens.length)throw new Error('没有读到从者 ID。请粘贴用逗号或换行分隔的 ID 列表。');
 const byId=new Map<number,number>(),byNo=new Map<number,number>();
 for(const servant of catalog.servants){
  byId.set(servant.id,servant.id);
  for(const alias of servant.aliases??[])if(Number(alias)>0)byId.set(Number(alias),servant.id);
  if(servant.collectionNo)byNo.set(servant.collectionNo,servant.id);
 }
 const result=new Set<number>();
 for(const token of tokens){
  const match=/^(no\.?|#)?(\d+)$/i.exec(token);
  const number=Number(match?.[2]);
  const id=match?.[1]?byNo.get(number):byId.get(number)??byNo.get(number);
  if(!id)throw new Error('无法识别「'+token.slice(0,24)+'」，已保留原名单。请核对从者 ID 或图鉴编号后重新粘贴。');
  result.add(id);
 }
 return [...result];
}

export function moveCandidate(ids:number[],from:number,to:number):number[] {
 if(from===to||from<0||to<0||from>=ids.length||to>=ids.length)return ids;
 const result=[...ids];
 result.splice(to,0,...result.splice(from,1));
 return result;
}
