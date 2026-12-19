import {useEffect,useMemo,useRef,useState} from 'react';
import {ArrowDown,ArrowUp,Check,ChevronDown,ChevronLeft,ChevronRight,Heart,ListChecks,RotateCcw,Search,Settings2,Shield,Undo2,X} from 'lucide-react';
import {Avatar} from './Avatar';
import {Modal} from './EditorModal';
import {ServantFormPicker} from './ServantFormPicker';
import type {ServantForm} from './servantForms';
import {AdvancedServantFilters} from './AdvancedServantFilters';
import {ServantClassButtons} from './ServantClassButtons';
import {filterCatalog,matchServantAdvanced,newServantAdvancedFilters,npFilterSummary} from './model';
import type {Catalog,Json,Servant} from './model';
import {SERVANT_SORT_OPTIONS,defaultServantSelectorPreferences,loadServantSelectorPreferences,saveServantSelectorPreferences,sortServants} from './servantSelectorPreferences';
import type {ServantSortKey,SortDirection} from './servantSelectorPreferences';
import {getBondLevel,hasBondLevels,matchesBondRange,updateBondExclusions} from './servantBondFilter';
import type {BondRange} from './servantBondFilter';

type BrowserProps={catalog:Catalog}&({
 mode:'pick';
 title?:string;
 identityOnly?:boolean;
 initialFormServant?:Servant;
 currentMember?:Json|null;
 onSelect:(servant:Servant,form?:ServantForm)=>void;
 onClose:()=>void;
}|{
 mode:'exclude';
 excluded:number[];
 onChange:(ids:number[])=>void;
});

const pageSize=60;
const bondOptions=Array.from({length:16},(_,level)=><option value={level} key={level}>{level}</option>);

function BondRangeControl({value,onChange}:{value:BondRange;onChange:(next:BondRange)=>void}){
 const {min,max}=value;
 const setBound=(key:'min'|'max',raw:string)=>{
  const level=raw===''?undefined:Number(raw);
  const next={...value,[key]:level};
  if(next.min!==undefined&&next.max!==undefined&&next.min>next.max){
   next[key==='min'?'max':'min']=undefined;
  }
  onChange(next);
 };
 return <div className="bond-range" role="group" aria-label="羁绊等级筛选" title="只筛选有羁绊记录的从者。最低与最高相同可筛选指定等级。">
  <span>羁绊等级</span>
  <select aria-label="最低羁绊等级" value={min??''} onChange={e=>setBound('min',e.target.value)}><option value="">最低</option>{bondOptions}</select>
  <span>至</span>
  <select aria-label="最高羁绊等级" value={max??''} onChange={e=>setBound('max',e.target.value)}><option value="">最高</option>{bondOptions}</select>
  <button type="button" aria-label="清除羁绊等级" title="清除羁绊等级" disabled={min===undefined&&max===undefined} onClick={()=>onChange({})}><X size={14}/></button>
 </div>;
}

function CatalogRarity({rarity}:{rarity?:number}) {
 const known=typeof rarity==='number'&&Number.isInteger(rarity)&&rarity>=0&&rarity<=5,label=known?`${rarity}星`:'星级未知';
 return <span className={`catalog-rarity ${known?'':'unknown'}`} role="img" aria-label={label} title={label}>{known?(rarity===0?'☆':'★'.repeat(rarity)):'—'}</span>;
}
function CatalogClassIcon({servant,catalog}:{servant:Servant;catalog:Catalog}) {
 const src=servant.classIcon||catalog.uiAssets?.classes?.[servant.classKey??''];
 const [failed,setFailed]=useState(false);useEffect(()=>setFailed(false),[src]);
 return <span className="catalog-class-icon" title={servant.className??'职阶'} aria-hidden="true">{src&&!failed?<img src={src} alt="" loading="lazy" draggable={false} onError={()=>setFailed(true)}/>:<Shield size={22}/>}</span>;
}

const noExclusions:number[]=[];
export function ServantBrowser(props:BrowserProps){
 const {catalog}=props;
 const excluding=props.mode==='exclude';
 const [formServant,setFormServant]=useState(()=>!excluding?props.initialFormServant:undefined);
 const [remembered]=useState(()=>excluding?defaultServantSelectorPreferences():loadServantSelectorPreferences(catalog.servants.length?catalog.servants.flatMap(s=>s.classKey?[s.classKey]:[]):undefined));
 const [query,setQuery]=useState(''),[classKey,setClassKey]=useState(remembered.classKey),[rarity,setRarity]=useState(remembered.rarity);
 const [ownedOverride,setOwnedOverride]=useState(remembered.ownedOverride),[onlyExcluded,setOnlyExcluded]=useState(false),[range,setRange]=useState<BondRange>({});
 const [sortKey,setSortKey]=useState<ServantSortKey>(remembered.sortKey),[direction,setDirection]=useState<SortDirection>(remembered.direction);
 const [advanced,setAdvanced]=useState(newServantAdvancedFilters);
 const [page,setPage]=useState(0),bodyRef=useRef<HTMLDivElement>(null);
 const ownIds=catalog.inventory?.servants,status=catalog.inventory?.servantsStatus;
 const hasInventory=Array.isArray(ownIds)&&(ownIds.length>0||(status?.available===true&&status?.scanComplete===true));
 const ownedActive=hasInventory&&(ownedOverride??(!excluding&&ownIds.length>0));
 const records=catalog.inventory?.servantBondLevels;
 const levels=useMemo(()=>(excluding||ownedActive)&&hasBondLevels(records)?records:undefined,[records,excluding,ownedActive]);
 const excluded=excluding?props.excluded:noExclusions;
 // Old exclusions may refer to an alternate form or a missing catalog entry.
 const {selected,source}=useMemo(()=>{
  const selected=new Set<number>(),missing=new Set(excluded);
  if(!missing.size)return {selected,source:catalog};
  for(const servant of catalog.servants){
   let found=missing.delete(servant.id);
   for(const alias of servant.aliases??[])if(missing.delete(Number(alias)))found=true;
   if(found)selected.add(servant.id);
  }
  for(const id of missing)selected.add(id);
  const extras=[...missing].map(id=>({id,name:`图鉴未收录 #${id}`}));
  return {selected,source:extras.length?{...catalog,servants:[...catalog.servants,...extras]}:catalog};
 },[catalog,excluded]);
 const filtered=useMemo(()=>{
  const items=filterCatalog('servant',source,{query,classKey,rarity,owned:ownedActive,advanced}) as Servant[];
  const filterBond=levels&&(range.min!==undefined||range.max!==undefined);
  const matches=items.filter(s=>(!onlyExcluded||selected.has(s.id))&&(!filterBond||matchesBondRange(getBondLevel(levels,s),range)));
  return sortServants(matches,sortKey,direction);
 },[source,query,classKey,rarity,ownedActive,advanced,onlyExcluded,selected,levels,range,sortKey,direction]);
 const checkedCount=filtered.filter(s=>selected.has(s.id)).length;
 const pages=Math.max(1,Math.ceil(filtered.length/pageSize)),current=Math.min(page,pages-1);
 const shown=filtered.slice(current*pageSize,(current+1)*pageSize);
 useEffect(()=>setPage(0),[query,classKey,rarity,ownedActive,advanced,range,onlyExcluded,sortKey,direction,levels]);
 useEffect(()=>{if(!excluding)saveServantSelectorPreferences({version:1,classKey,rarity,ownedOverride,sortKey,direction});},[excluding,classKey,rarity,ownedOverride,sortKey,direction]);
 useEffect(()=>{if(catalog.servants.length&&classKey&&!catalog.servants.some(s=>s.classKey===classKey))setClassKey('');},[catalog.servants,classKey]);
 const clearFilters=()=>{
  setQuery('');setClassKey('');setRarity('');setOwnedOverride(false);setOnlyExcluded(false);setRange({});setAdvanced(newServantAdvancedFilters());
  bodyRef.current?.scrollTo({top:0});
 };
 const flip=(delta:number)=>{
  setPage(current+delta);
  if(excluding)bodyRef.current?.querySelector('.catalog-grid')?.scrollIntoView({block:'start'});
  else bodyRef.current?.scrollTo({top:0});
 };
 const select=(item:Servant)=>{
  if(excluding)props.onChange(updateBondExclusions(excluded,[item],!selected.has(item.id)));
  else if(!props.identityOnly&&item.forms?.length)setFormServant(item);
  else props.onSelect(item);
 };
 if(!excluding&&!props.identityOnly&&formServant)return <ServantFormPicker servant={formServant} member={props.currentMember?.svtId===formServant.id?props.currentMember:null} onSelect={form=>props.onSelect(formServant,form)} onBack={()=>setFormServant(undefined)} onClose={props.onClose}/>;
 const timestamp=status?.generatedAt;
 const scannedAt=timestamp?new Date(typeof timestamp==='number'&&timestamp<1e12?timestamp*1000:timestamp).toLocaleString('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'}):'';
 const inventorySummary=[!status?.available?'库存未扫描':!status.scanComplete?'库存部分扫描':'库存完整扫描',scannedAt&&`扫描时间 ${scannedAt}`,!status?.scanComplete&&'仅显示已记录项目，未出现不代表未持有'].filter(Boolean).join(' · ');
 const emptyList=onlyExcluded&&!excluded.length;
 const emptyHelp=emptyList?'取消“只看已排除”即可继续选择从者。'
  :levels&&(range.min!==undefined||range.max!==undefined)?'筛选羁绊等级时只显示有羁绊记录的从者。':'尝试缩短关键词或清除筛选条件。';
 const body=<div className={`selector-body servant-browser${excluding?' bond-browser':''}`} ref={bodyRef}>
  <div className="selector-filters">
   <label className="search-field"><Search size={18} aria-hidden="true"/><input value={query} onChange={e=>setQuery(e.target.value)} placeholder="中文 / 日文 / 别名 / ID / 图鉴编号" aria-label={excluding?'搜索排除从者':'搜索图鉴'}/></label>
   <label className="check-field" title={!hasInventory?'未扫描或没有可靠库存数据':undefined}><input type="checkbox" checked={ownedActive} disabled={!hasInventory} onChange={e=>{setOwnedOverride(e.target.checked);if(!excluding)setRange({});}}/>仅持有</label>
   {excluding&&<label className="check-field"><input type="checkbox" checked={onlyExcluded} onChange={e=>setOnlyExcluded(e.target.checked)}/>只看已排除</label>}
   <button type="button" className="text-button servant-reset" onClick={clearFilters}><RotateCcw size={13}/>重置筛选</button>
  </div>
  <div className="catalog-direct-filters">
   <ServantClassButtons catalog={catalog} selectedKeys={classKey?[classKey]:[]} onToggle={key=>setClassKey(classKey===key?'':key)} onClear={()=>setClassKey('')}/>
   <div className="servant-filter-row">
    <div className="rarity-filters" role="group" aria-label="星级筛选"><span>星级</span><button className={!rarity?'selected':''} aria-pressed={!rarity} onClick={()=>setRarity('')}>全部</button>{[0,1,2,3,4,5].map(n=><button key={n} className={rarity===String(n)?'selected':''} aria-pressed={rarity===String(n)} onClick={()=>setRarity(rarity===String(n)?'':String(n))}>★{n}</button>)}</div>
    {levels&&<BondRangeControl value={range} onChange={setRange}/>}
    <div className="servant-sort-controls" role="group" aria-label="从者排序">
     <label className="servant-sort-key" title={sortKey==='id'?'按内部从者 ID 排序（例如 100100）':sortKey==='collectionNo'?'按图鉴编号（No.）排序':'按从者星级排序'}><Settings2 size={14} aria-hidden="true"/><select aria-label="从者排序依据" value={sortKey} onChange={e=>setSortKey(e.target.value as ServantSortKey)}>{SERVANT_SORT_OPTIONS.map(option=><option key={option.key} value={option.key}>{option.label}顺</option>)}</select><ChevronDown size={13} aria-hidden="true"/></label>
     <button type="button" className="servant-sort-direction" aria-label={`排序方向：${direction==='asc'?'升序，切换为降序':'降序，切换为升序'}`} title={`切换为${direction==='asc'?'降序':'升序'}`} onClick={()=>setDirection(value=>value==='asc'?'desc':'asc')}>{direction==='asc'?<ArrowUp size={15}/>:<ArrowDown size={15}/>}<span>{direction==='asc'?'升序':'降序'}</span></button>
    </div>
   </div>
  </div>
  <AdvancedServantFilters value={advanced} onChange={setAdvanced}/>
  {excluding?<div className="bond-bulk">
   <div role="status">筛选结果 <b>{filtered.length}</b> 名<span>其中已排除 {checkedCount} 名</span></div>
   <div className="bond-bulk-actions">
    <button type="button" className="button" disabled={!checkedCount} onClick={()=>props.onChange(updateBondExclusions(excluded,filtered,false))} title="将筛选结果中已排除的从者移出名单"><Undo2 size={14}/>批量移出 {checkedCount}</button>
    <button type="button" className="button" disabled={checkedCount===filtered.length} onClick={()=>props.onChange(updateBondExclusions(excluded,filtered,true))} title="排除所有页中符合当前筛选的从者"><ListChecks size={16}/>全选排除 {filtered.length-checkedCount}</button>
   </div>
   {pages>1&&<div className="bond-paging"><button type="button" aria-label="上一页" disabled={!current} onClick={()=>flip(-1)}><ChevronLeft size={16}/></button>{current+1} / {pages}<button type="button" aria-label="下一页" disabled={current+1>=pages} onClick={()=>flip(1)}><ChevronRight size={16}/></button></div>}
  </div>:<div className="selector-description"><span>共 {filtered.length} 项 · 离线图鉴</span><span>{inventorySummary}</span></div>}
  <div className="catalog-grid servant-catalog" role="group" aria-label={excluding?'排除补入从者':'选择从者'}>
   {shown.map(item=>{
    const checked=selected.has(item.id),level=getBondLevel(levels,item);
    const advancedMatch=matchServantAdvanced(item,advanced),npSummary=npFilterSummary(item);
    return <button type="button" className={`catalog-card${checked?' selected':''}`} key={item.id} role={excluding?'checkbox':undefined} aria-checked={excluding?checked:undefined} onClick={()=>select(item)}>
     <div className="catalog-visual">
      <Avatar item={item} size="catalog"/>
      {item.id===800100&&item.forms?.length?<span className="catalog-form-rarity" role="img" aria-label="多形态：3至5星">★3–5</span>:<CatalogRarity rarity={item.rarity}/>}
     </div>
     <div>
      <strong title={item.name}>{item.name}</strong>
      <small className="catalog-servant-class"><CatalogClassIcon servant={item} catalog={catalog}/><span>{item.className??'职阶未知'}</span></small>
      {(npSummary||level!==undefined)&&<span className="servant-card-meta">
       {npSummary&&<small className="np-filter-summary" title={npSummary}>{npSummary}</small>}
       {level!==undefined&&<span className="servant-bond-level" title={`羁绊等级 ${level}`}><Heart size={12} fill="currentColor" aria-hidden="true"/>羁绊 {level}</span>}
      </span>}
      {advancedMatch.conditionalOnly&&<em className="conditional-form-match" title={advancedMatch.matchedForms.join(' · ')}>部分灵基 / 灵衣</em>}
      <code>{item.collectionNo?`No.${item.collectionNo} · `:''}{item.id}</code>
     </div>
     {excluding&&<span className="bond-card-check" aria-hidden="true">{checked&&<Check size={13} strokeWidth={3}/>}</span>}
    </button>;
   })}
  </div>
  {!shown.length&&<div className="large-empty"><Search size={30}/><h3>{emptyList?'排除名单为空':'没有找到匹配的从者'}</h3><p>{emptyHelp}</p><button type="button" className="button" onClick={clearFilters}>清除筛选</button></div>}
 </div>;
 if(excluding)return body;
 return <Modal wide title={props.title??'选择从者'} onClose={props.onClose}>
  {body}
  <div className="modal-bottom"><button className="button" disabled={!current} onClick={()=>flip(-1)}>上一页</button><span className="muted">第 {current+1} / {pages} 页</span><button className="button" disabled={current+1>=pages} onClick={()=>flip(1)}>下一页</button></div>
 </Modal>;
}
