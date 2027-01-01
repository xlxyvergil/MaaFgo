import type {Catalog} from './model';

export type CatalogSnapshot={catalog:Catalog;revision:string|null;partial?:boolean};

/** A support-only archive may install successfully without adding any team portraits. */
export function bondRewardStatus(catalog:Catalog){
 const missingAtScan=new Set<number>(catalog.inventory?.equipsStatus?.missingTemplateIds??[]);
 let available=0,missing=0,rescan=0;
 for(const equip of catalog.equips){
  if(equip.filters?.kind!=='bond')continue;
  if(equip.recognizable===true&&equip.image){
   available++;
   if(missingAtScan.has(equip.id))rescan++;
  }else if(equip.recognizable===false)missing++;
 }
 return {available,missing,rescan};
}

export function extensionInstallMessage(catalog:Catalog,installed:number){
 const {available,missing,rescan}=bondRewardStatus(catalog);
 let message=`已安装 ${installed} 种礼装的扩展资源，列表已刷新。`;
 if(available)message+=`可选择 ${available} 种羁绊 10 级专属礼装。`;
 if(missing)message+=`仍有 ${missing} 种羁绊 10 级专属礼装缺少编队图或仓库图。请下载与当前主程序配套的新版扩展包重新安装。`;
 if(rescan)message+='上次扫描时有专属礼装缺图，请重新构建礼装库后再使用「仅持有」。';
 return message;
}
type ChangedRow<T extends {id:number}>=Partial<T>&{id:number};
type CatalogChanges=Omit<Catalog,'servants'|'equips'>&{
 servants:ChangedRow<Catalog['servants'][number]>[];
 equips:ChangedRow<Catalog['equips'][number]>[];
};
export type CatalogUpdate={revision:string;catalog?:Catalog;changes?:CatalogChanges};

function completeRows<T extends {id:number}>(rows:T[],updates:ChangedRow<T>[]):T[]{
 if(rows.length!==updates.length)throw new Error('编队资料数量已更改。');
 return rows.map((row,i)=>{
  if(row.id!==updates[i].id)throw new Error('编队资料顺序已更改。');
  return {...row,...updates[i]};
 });
}

export function completeCatalog(base:CatalogSnapshot,update:CatalogUpdate):CatalogSnapshot {
 const {catalog,revision,changes}=update;
 if(!revision)throw new Error('编队资料未完整返回。');
 if(catalog)return {catalog,revision};
 if(!base.partial&&revision===base.revision)return base;
 if(!base.partial||!changes)throw new Error('编队资料未完整返回。');
 return {revision,catalog:{...changes,
  servants:completeRows(base.catalog.servants,changes.servants),
  equips:completeRows(base.catalog.equips,changes.equips)
 }};
}

/** A user opening a view can join its prefetch. Explicit replacements and
 * session changes still supersede all outstanding reads. */
export class LatestRequest<T> {
 private generation=0;
 private controller:AbortController|null=null;
 private pending:Promise<boolean>|null=null;

 invalidate():void {
  this.generation++;
  this.controller?.abort();
  this.controller=null;
  this.pending=null;
 }

 join(load:(signal:AbortSignal)=>Promise<T>,apply:(value:T)=>void):Promise<boolean> {
  return this.pending??this.refresh(load,apply);
 }

 refresh(load:(signal:AbortSignal)=>Promise<T>,apply:(value:T)=>void):Promise<boolean> {
  this.invalidate();
  const generation=this.generation,controller=new AbortController();
  this.controller=controller;
  const request=(async()=>load(controller.signal))();
  this.pending=request.then(value=>{
   if(controller.signal.aborted||generation!==this.generation)return false;
   apply(value);
   return true;
  },error=>{
   if(controller.signal.aborted||generation!==this.generation)return false;
   throw error;
  }).finally(()=>{
   if(generation===this.generation){this.controller=null;this.pending=null;}
  });
  return this.pending;
 }
}

export {LatestRequest as LatestCatalogRequest};
