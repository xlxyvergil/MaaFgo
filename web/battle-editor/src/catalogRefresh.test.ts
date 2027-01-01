import test from 'node:test';
import assert from 'node:assert/strict';
import {LatestCatalogRequest,bondRewardStatus,completeCatalog,extensionInstallMessage} from './catalogRefresh';
import type {Catalog} from './model';
import type {EquipFilterMetadata} from './equipFilters';

test('installation checks actual reward coverage and separates it from inventory coverage',()=>{
 const reward={id:1,name:'雪之城',filters:{kind:'bond'} as EquipFilterMetadata};
 const catalog:Catalog={servants:[],mysticCodes:[],equips:[
  {...reward,recognizable:false,supportImage:'/support.png'},
  {id:2,name:'午餐时光',filters:{kind:'normal'} as EquipFilterMetadata,recognizable:false},
 ],inventory:{equipsStatus:{scanComplete:true,missingTemplateIds:[1,2]}}};
 assert.deepEqual(bondRewardStatus(catalog),{available:0,missing:1,rescan:0});
 assert.match(extensionInstallMessage(catalog,50),/仍有 1 种.*新版扩展包/);
 catalog.equips[0]={...reward,recognizable:true,image:'/team.png'};
 assert.deepEqual(bondRewardStatus(catalog),{available:1,missing:0,rescan:1});
 assert.match(extensionInstallMessage(catalog,51),/重新构建礼装库/);
 catalog.inventory={equipsStatus:{scanComplete:true,missingTemplateIds:[2]}};
 assert.doesNotMatch(extensionInstallMessage(catalog,51),/重新构建|仍有/);
});

test('a background supplement keeps existing facts and cannot merge a different roster',()=>{
 const catalog={servants:[{id:1,name:'从者',skills:[{id:12,name:'技能'}]}],equips:[{id:2,name:'礼装'}],mysticCodes:[]};
 const first={catalog,partial:true,revision:'first'};
 const changes={servants:[{id:1,statusImage:'/media/status/example.png'}],equips:[{id:2,recognizable:true}],mysticCodes:[]};
 const complete=completeCatalog(first,{revision:'next',changes});
 assert.equal(complete.catalog.servants[0].skills,catalog.servants[0].skills);
 assert.equal(complete.catalog.servants[0].statusImage,changes.servants[0].statusImage);
 assert.equal(complete.catalog.equips[0].name,'礼装');
 assert.equal(complete.catalog.equips[0].recognizable,true);
 assert.equal('recognizable' in first.catalog.equips[0],false);
 assert.equal(completeCatalog(complete,{revision:'next'}),complete);
 assert.throws(()=>completeCatalog(first,{revision:'next',changes:{...changes,equips:[{id:3}]}}));
 assert.throws(()=>completeCatalog(first,{revision:'next',changes:{...changes,servants:[]}}));
 assert.throws(()=>completeCatalog(first,{revision:'first'}));
 assert.throws(()=>completeCatalog(complete,{revision:'wrong'}));
 assert.equal(completeCatalog(first,{revision:'replacement',catalog}).catalog,catalog);
});

function deferred<T>(){
 let resolve!:(value:T)=>void,reject!:(error:unknown)=>void;
 const promise=new Promise<T>((yes,no)=>{resolve=yes;reject=no;});
 return {promise,resolve,reject};
}

test('a successful catalog read publishes metadata once',async()=>{
 const requests=new LatestCatalogRequest<string>(),seen:string[]=[];
 assert.equal(await requests.refresh(async signal=>{assert.equal(signal.aborted,false);return 'installed';},value=>seen.push(value)),true);
 assert.deepEqual(seen,['installed']);
});

test('immediate use joins a pending prefetch and a later refresh reads again',async()=>{
 const requests=new LatestCatalogRequest<string>(),pending=deferred<string>(),seen:string[]=[];
 let calls=0;
 const load=()=>{calls++;return pending.promise;};
 const first=requests.join(load,value=>seen.push(value));
 const urgent=requests.join(load,value=>seen.push(value));
 assert.equal(first,urgent);
 assert.equal(calls,1);
 pending.resolve('warm');
 assert.equal(await urgent,true);
 await requests.join(async()=> 'updated',value=>seen.push(value));
 assert.deepEqual(seen,['warm','updated']);
});

test('an invalidated prefetch cannot clear a new in-flight read, and failures can be retried',async()=>{
 const requests=new LatestCatalogRequest<string>(),first=deferred<string>(),next=deferred<string>(),seen:string[]=[];
 const old=requests.join(()=>first.promise,value=>seen.push(value));
 requests.invalidate();
 const current=requests.join(()=>next.promise,value=>seen.push(value));
 first.resolve('old');
 assert.equal(await old,false);
 assert.equal(requests.join(async()=> 'duplicate',value=>seen.push(value)),current);
 next.reject(new Error('failed to load'));
 await assert.rejects(current,/failed to load/);
 await requests.join(async()=> 'recovered',value=>seen.push(value));
 assert.deepEqual(seen,['recovered']);
});

test('a slower earlier response cannot replace the latest catalog',async()=>{
 const requests=new LatestCatalogRequest<string>(),first=deferred<string>(),seen:string[]=[];
 let firstSignal!:AbortSignal;
 const old=requests.refresh(signal=>{firstSignal=signal;return first.promise;},value=>seen.push(value));
 assert.equal(await requests.refresh(async()=> 'new',value=>seen.push(value)),true);
 assert.equal(firstSignal.aborted,true);
 first.resolve('old');
 assert.equal(await old,false);
 assert.deepEqual(seen,['new']);
});

test('closing a selector aborts its read and prevents any later callback',async()=>{
 const requests=new LatestCatalogRequest<string>(),read=deferred<string>(),seen:string[]=[];
 let signal!:AbortSignal;
 const pending=requests.refresh(value=>{signal=value;return read.promise;},value=>seen.push(value));
 requests.invalidate();
 assert.equal(signal.aborted,true);
 read.resolve('closed');
 assert.equal(await pending,false);
 assert.equal(seen.length,0);
});

test('installation invalidation protects its new catalog from an old failing read',async()=>{
 const requests=new LatestCatalogRequest<string>(),read=deferred<string>(),seen:string[]=[];
 const old=requests.refresh(()=>read.promise,value=>seen.push(value));
 requests.invalidate();
 assert.equal(await requests.refresh(async()=> 'after-install',value=>seen.push(value)),true);
 read.reject(new Error('obsolete request failed'));
 assert.equal(await old,false);
 assert.deepEqual(seen,['after-install']);
});

test('an active failure is surfaced and a later retry remains possible',async()=>{
 const requests=new LatestCatalogRequest<string>(),seen:string[]=[];
 await assert.rejects(requests.refresh(async()=>{throw new Error('service unavailable');},value=>seen.push(value)),/service unavailable/);
 assert.equal(seen.length,0);
 assert.equal(await requests.refresh(async()=> 'recovered',value=>seen.push(value)),true);
 assert.deepEqual(seen,['recovered']);
});
