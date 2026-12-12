import {useEffect,useMemo,useRef,useState} from 'react';
import {AlertTriangle,CheckCircle2,FolderOpen,Heart,LoaderCircle,Play,Search,Shield,X} from 'lucide-react';
import {api,apiBondInventory} from './api';
import type {BondInventoryImportResult,BondInventorySettings,BondInventoryStatus} from './api';
import {Modal} from './EditorModal';
import {BondBreakdown} from './BondBreakdown';
import {ServantClassButtons} from './ServantClassButtons';
import {filterCatalog,members,isSupportMember} from './model';
import type {Catalog,Json,Servant} from './model';
import {reservedBondSupport} from './bondOptimizerModel';
import {loadBondOptimizerPreferences,saveBondOptimizerPreferences} from './bondOptimizerPreferences';
import {partyCost,savePartyCostLimit} from './partyCost';
import './bondOptimizer.css';

function ExcludedServantChoice({servant,catalog,checked,onChange}:{servant:Servant;catalog:Catalog;checked:boolean;onChange:(checked:boolean)=>void}) {
 const icon=servant.classIcon||catalog.uiAssets?.classes?.[servant.classKey??''];
 const [faceFailed,setFaceFailed]=useState(false),[classFailed,setClassFailed]=useState(false);
 useEffect(()=>setFaceFailed(false),[servant.image]);useEffect(()=>setClassFailed(false),[icon]);
 const knownRarity=typeof servant.rarity==='number'&&Number.isInteger(servant.rarity)&&servant.rarity>=0&&servant.rarity<=5;
 const rarityLabel=knownRarity?`${servant.rarity}星`:'星级未知',className=servant.className||'职介未知';
 return <label className={`bond-exclusion-card${checked?' selected':''}`}>
  <input type="checkbox" aria-label={`排除${servant.name}，${className}，${rarityLabel}，ID ${servant.id}`} checked={checked} onChange={event=>onChange(event.target.checked)}/>
  <span className="bond-exclusion-visual">
   <span className="bond-exclusion-avatar">{servant.image&&!faceFailed?<img src={servant.image} alt="" loading="lazy" draggable={false} onError={()=>setFaceFailed(true)}/>:<span aria-label="暂无头像">{servant.name.slice(0,1)||'◇'}</span>}</span>
   <span className={`catalog-rarity${knownRarity?'':' unknown'}`} role="img" aria-label={rarityLabel} title={rarityLabel}>{knownRarity?(servant.rarity===0?'☆':'★'.repeat(servant.rarity!)):'—'}</span>
  </span>
  <span className="bond-exclusion-info">
   <strong title={servant.name}>{servant.name}</strong>
   <span className="bond-exclusion-class">{icon&&!classFailed?<img src={icon} alt="" loading="lazy" draggable={false} onError={()=>setClassFailed(true)}/>:<Shield size={20} aria-hidden="true"/>}<span>{className}</span></span>
   <code>{servant.collectionNo!=null?`No.${servant.collectionNo} · `:''}{servant.id}</code>
  </span>
 </label>;
}

const regionName=(region:BondInventoryStatus['region'])=>region==='CN'?'国服':region==='JP'?'日服':'';
const inventoryTime=(value?:string|null)=>value&&Number.isFinite(Date.parse(value))?new Date(value).toLocaleString('zh-CN'):'未知时间';

export function BondOptimizer({data,catalog,onApply,onClose,onInventoryImported,initialCostLimit,onCostLimitChange,preferredSupportSlot}:{data:Json;catalog:Catalog;onApply:(response:Json,snapshot:Json)=>void;onClose:()=>void;onInventoryImported:()=>void;initialCostLimit:number;onCostLimitChange:(limit:number)=>void;preferredSupportSlot?:number|null}) {
 const [preferences]=useState(loadBondOptimizerPreferences);
 const [settings,setSettings]=useState<BondInventorySettings|null>(null),[error,setError]=useState(''),[result,setResult]=useState<Json|null>(null);
 const [operation,setOperation]=useState<'optimize'|'import'|null>(null),busy=operation!==null;
 const [importResult,setImportResult]=useState<BondInventoryImportResult['imported']|null>(null),[importError,setImportError]=useState('');
 const [costLimit,setCostLimit]=useState(String(initialCostLimit)),[bondBase,setBondBase]=useState(String(preferences.bondBase)),[rarity,setRarity]=useState(preferences.preferredRarity);
 const [allowedClassKeys,setAllowedClassKeys]=useState(preferences.allowedClassKeys);
 const [preferFullEquips,setPreferFullEquips]=useState(preferences.preferFullEquips);
 const [excludeMaxBondServants,setExcludeMaxBondServants]=useState(preferences.excludeMaxBondServants);
 const [ownedServants,setOwnedServants]=useState(preferences.ownedServantsOnly),[ownedEquips,setOwnedEquips]=useState(preferences.ownedEquipsOnly),[modifyEquips,setModifyEquips]=useState(preferences.modifyEquips),[confirmedMlb,setConfirmedMlb]=useState(preferences.confirmedMlbOnly);
 const [reserved,setReserved]=useState<number|null>(()=>reservedBondSupport(data,preferences.reservedSupportSlot??preferredSupportSlot));
 const [excluded,setExcluded]=useState<number[]>(preferences.excludeServantIds),[query,setQuery]=useState(''),[rememberFailed,setRememberFailed]=useState(false);
 const resultRef=useRef<HTMLDivElement>(null),errorRef=useRef<HTMLDivElement>(null),importFeedbackRef=useRef<HTMLDivElement>(null),inventoryFile=useRef<HTMLInputElement>(null);
 useEffect(()=>{if(result)resultRef.current?.scrollIntoView({block:'start'});},[result]);
 useEffect(()=>{if(error)errorRef.current?.scrollIntoView({block:'nearest'});},[error]);
 useEffect(()=>{if(importResult||importError)importFeedbackRef.current?.scrollIntoView({block:'nearest'});},[importResult,importError]);
 const roster=members(data),support=roster.findIndex(isSupportMember);
 const effectiveReserved=reservedBondSupport(data,reserved);
 const grand=roster.some((m,i)=>i!==support&&m?.grandSvt);
 const costSummary=useMemo(()=>partyCost(data,catalog),[data,catalog]);
 useEffect(()=>{let active=true;api<BondInventorySettings>('/bond/settings').then(value=>{if(active)setSettings(value);}).catch(e=>{if(active)setError(e.message);});return()=>{active=false;};},[]);
 const excludedChoices=useMemo(()=>filterCatalog('servant',catalog,{query}) as Servant[],[catalog,query]);
 const activeFilters=[allowedClassKeys.length?`已选 ${allowedClassKeys.length} 个职阶`:'',excluded.length?`已排除 ${excluded.length} 名从者`:''].filter(Boolean).join(' · ');
 const inventory=settings?.inventory;
 const blocked=!!settings&&((ownedServants&&!inventory?.servants?.available)||(ownedEquips&&!inventory?.equips?.available));
 const validInteger=(value:string,min:number,max:number)=>/^\d+$/.test(value)&&Number(value)>=min&&Number(value)<=max;
 const invalidReason=!validInteger(costLimit,1,300)?'“队伍COST上限”需要填写1～300的整数。'
  :!validInteger(bondBase,1,1000000)?'“关卡基础羁绊”需要填写1～1000000的整数。'
  :allowedClassKeys.some(key=>!catalog.servants.some(servant=>servant.classKey===key))?'上次选择的职阶在当前图鉴中不可用。请展开“从者筛选与满破设置”，点击“不限职阶”后重新选择。'
  :effectiveReserved===null?'没有可用的助战槽位，无法补齐队伍。请先在编队中清出一个空位或将一位成员设为助战。':'';
 const invalid=!!invalidReason;
 const disabledReason=!settings?(error?'羁绊资料读取失败，请关闭弹窗后重新打开。':'正在读取本地羁绊资料和库存…')
  :blocked?'当前库存不可用。请点击“导入抓包文件”、在 Maa 构建库存，或取消对应的“仅使用本地已持有”选项。':invalidReason;
 const importInventory=async(file?:File)=>{
  if(!file||busy||!settings)return;
  setOperation('import');setImportError('');setImportResult(null);
  try{
   const response=await apiBondInventory(file);
   setSettings(response);
   setImportResult(response.imported);
   onInventoryImported();
  }catch(cause){setImportError((cause as Error).message);}
  finally{setOperation(null);}
 };
 const execute=async()=>{
  if(!settings||busy||blocked||invalid)return;
  const options={bondBase:Number(bondBase),preferredRarity:rarity,allowedClassKeys,preferFullEquips,
   ownedServantsOnly:ownedServants,ownedEquipsOnly:ownedEquips,excludeMaxBondServants,modifyEquips,confirmedMlbOnly:confirmedMlb,
   reservedSupportSlot:effectiveReserved,excludeServantIds:excluded};
  const remembered=saveBondOptimizerPreferences({version:1,...options});
  const costRemembered=savePartyCostLimit(Number(costLimit));
  setRememberFailed(!remembered||!costRemembered);onCostLimitChange(Number(costLimit));
  const snapshot=data;setOperation('optimize');setError('');setResult(null);
  try {
   const response=await api('/bond/optimize','POST',{data:snapshot,options:{...options,costLimit:Number(costLimit),currentCost:null}});
   onApply(response,snapshot);setResult(response);
  } catch(e){setError((e as Error).message);} finally {setOperation(null);}
 };
 return <Modal title="自动羁绊最大化" onClose={onClose} wide closeDisabled={busy}>
  <div className="bond-modal-body">
   <div className="bond-intro"><Heart size={21}/><div><strong>补齐空位，让剩余COST发挥作用</strong><p>保留已有从者及助战，使用工程现有羁绊算法搭配从者与常驻羁绊礼装。结果应用到当前草稿，可撤销。</p><p>点击执行后记住本次设置，下次打开编辑器时自动恢复；取消不覆盖已记住的设置。</p></div></div>
   {error&&<div ref={errorRef} className="bond-message error" role="alert"><AlertTriangle size={17}/><span>{error}</span></div>}
   {rememberFailed&&<div className="bond-message" role="status"><AlertTriangle size={17}/><span>当前浏览器无法保存全部设置，本次规划仍可执行；下次打开时可能无法恢复。</span></div>}
   {!settings&&!error&&<p className="muted" role="status">正在读取本地羁绊资料和库存…</p>}
   <fieldset disabled={busy} className="bond-options">
    <div className="bond-option-grid">
     <label className="field"><span>队伍COST上限</span><input aria-label="队伍COST上限" type="number" min={1} max={300} value={costLimit} onChange={e=>setCostLimit(e.target.value)}/><small>执行时同步到编队COST上限，并记住设置</small></label>
     <label className="field"><span>关卡基础羁绊</span><input aria-label="关卡基础羁绊" type="number" min={1} max={1000000} value={bondBase} onChange={e=>setBondBase(e.target.value)}/><small>用于比较固定点数与百分比礼装</small></label>
     <label className="field"><span>补齐从者优先星级</span><select aria-label="补齐从者优先星级" value={rarity} onChange={e=>setRarity(Number(e.target.value))}>{[5,4,3,2,1,0].map(n=><option value={n} key={n}>{n}星</option>)}</select><small>无合适候选时按5→0星回退</small></label>
    </div>
    <label className="check-field"><input type="checkbox" checked={preferFullEquips} aria-describedby="bond-full-equips-help" onChange={e=>setPreferFullEquips(e.target.checked)}/>优先铺满礼装</label>
    <p className="bond-option-help" id="bond-full-equips-help">先选预估总羁绊最高的组合，收益相同时优先让更多自有从者装备礼装，再考虑所选星级。只补入能增加羁绊的礼装，COST 不足时可能选用较低星级的从者。</p>
    <div className="bond-inventories">{([['servants','仅使用本地已持有从者',ownedServants,setOwnedServants],['equips','仅使用本地已持有礼装',ownedEquips,setOwnedEquips]] as const).map(([kind,label,checked,setter])=>{
     const status=inventory?.[kind];
     const source=status?.source==='capture'?`${regionName(status.region)}抓包导入于`:'扫描于';
     return <div className="bond-inventory" key={kind}>
      <label className="check-field"><input type="checkbox" checked={checked} onChange={e=>setter(e.target.checked)}/>{label}</label>
      <small>{!settings?'正在读取…':status?.available?`${status.count} 项 · ${source} ${inventoryTime(status.generatedAt)}`:'没有可用的完整本地库存'}</small>
      {status?.available&&status.capturedAt&&<small>抓包时间 {inventoryTime(status.capturedAt)}</small>}
      {status?.catalogComplete===false&&<small>{status.source==='capture'?'抓包中部分卡片未归入从者或礼装':'库存可能遗漏缺模板的对象'}</small>}
     </div>;
    })}</div>
    <div className="bond-inventory-import">
     <input ref={inventoryFile} type="file" accept=".json,application/json" aria-label="选择登录抓包 JSON" hidden tabIndex={-1} onChange={e=>{const file=e.currentTarget.files?.[0];e.currentTarget.value='';void importInventory(file);}}/>
     <button type="button" className="button" aria-describedby="bond-inventory-import-help" disabled={!settings||busy} onClick={()=>inventoryFile.current?.click()}>
      {operation==='import'?<LoaderCircle size={16} className="bond-spinner" aria-hidden="true"/>:<FolderOpen size={16} aria-hidden="true"/>}
      {operation==='import'?'正在导入抓包…':'导入抓包文件'}
     </button>
     <p id="bond-inventory-import-help">选择国服或日服的登录抓包 JSON。导入成功后会替换本地从者库和礼装库，只计入背包中的卡。</p>
    </div>
    {operation==='import'&&<p className="bond-option-help" role="status">正在读取抓包并更新本地库存…</p>}
    {importError&&<div ref={importFeedbackRef} className="bond-message error" role="alert"><AlertTriangle size={16} aria-hidden="true"/><span>{importError}</span></div>}
    {importResult&&<div ref={importFeedbackRef} className="bond-message success" role="status">
     <CheckCircle2 size={17} aria-hidden="true"/>
     <div>已导入{regionName(importResult.region)}库存，包含 {importResult.servants} 种从者、{importResult.equips} 种礼装，已记录 {importResult.bondKnown} 名从者的羁绊等级与上限。
      {!!importResult.unmatchedCardCount&&<div>{importResult.unmatchedCardCount} 张卡片未归入库存，可能包括强化素材或图鉴尚未收录的卡片。</div>}
      {importResult.backupCreated&&<div>原有库存已备份。</div>}
     </div>
    </div>}
    <label className="check-field"><input type="checkbox" checked={excludeMaxBondServants} aria-describedby="bond-exclude-max-help" onChange={e=>setExcludeMaxBondServants(e.target.checked)}/>排除已达羁绊上限的从者</label>
    <p className="bond-option-help" id="bond-exclude-max-help">补齐空位时，按当前库存中的羁绊记录跳过已达上限的从者。羁绊未知的从者仍可补入，已有成员会保留。</p>
    {(!ownedServants||!ownedEquips)&&<div className="bond-message"><AlertTriangle size={16}/><span>已取消部分持有限制，可能补入尚未持有的从者或礼装；礼装仍限工程可识别范围，请在执行后核对。</span></div>}
    <div className="bond-option-grid two">
     <label className="field"><span>助战槽位</span><select aria-label="助战槽位" value={effectiveReserved??''} disabled={support>=0} onChange={e=>setReserved(Number(e.target.value))}>{effectiveReserved===null&&<option value="">请先清出一个空位或指定助战</option>}{roster.map((m,i)=>(!m?.svtId||i===support)&&<option value={i} key={i}>第{i+1}槽{support===i?' · 沿用当前助战':' · 保留空位，稍后选择助战'}</option>)}</select><small>优先沿用当前助战；记住的槽位已占用时自动选择空位</small></label>
     {grand&&<div className="field"><span>已有编队COST（自动计算）</span><strong>{costSummary.complete?costSummary.knownTotal:'部分资料待确认'}</strong><small>冠位从者按原COST计费；普通礼装计费，羁绊礼装与报酬提升礼装免费；助战不计费。</small></div>}
    </div>
    <label className="check-field"><input type="checkbox" checked={modifyEquips} onChange={e=>setModifyEquips(e.target.checked)}/>允许更换已有普通礼装</label>
    <p className="bond-option-help">默认保留已选礼装，只填未要求礼装的位置。开启后会重新搭配普通礼装，请核对战斗所需礼装；冠位三礼装和助战始终保留。</p>
    <details className="bond-advanced">
     <summary>从者筛选与满破设置{activeFilters&&<span className="bond-filter-count">{activeFilters}</span>}</summary>
     <div className="bond-servant-filters">
      <div className="bond-class-filter">
       <h3>允许出战的职阶</h3>
       <ServantClassButtons catalog={catalog} selectedKeys={allowedClassKeys} label="允许出战的职阶" descriptionId="bond-class-help" allLabel="不限职阶"
        onToggle={key=>setAllowedClassKeys(keys=>keys.includes(key)?keys.filter(item=>item!==key):[...keys,key])} onClear={()=>setAllowedClassKeys([])}/>
       <small id="bond-class-help">可多选。选定后只从这些职阶中补人，已有成员也须符合限制。</small>
      </div>
      <div className="bond-servant-exclusion">
       <h3>排除补入从者</h3>
       <label className="search-field"><Search size={16} aria-hidden="true"/><input aria-label="搜索排除从者" value={query} onChange={e=>setQuery(e.target.value)} placeholder="搜索名称、别名、ID或图鉴编号"/></label>
       {excluded.length>0&&<div className="bond-excluded-chips">{excluded.map(id=>{const servant=catalog.servants.find(s=>s.id===id),label=servant?`${servant.name}${servant.className?` · ${servant.className}`:''}`:`#${id}`;return <button type="button" className="chip" key={id} title={`${label} · ID ${id}`} aria-label={`取消排除${label}，ID ${id}`} onClick={()=>setExcluded(ids=>ids.filter(i=>i!==id))}><span>{label}</span><X size={12}/></button>;})}</div>}
       <div className="bond-exclusion-list" role="group" aria-label="排除补入从者">{excludedChoices.length?excludedChoices.map(s=><ExcludedServantChoice key={s.id} servant={s} catalog={catalog} checked={excluded.includes(s.id)} onChange={checked=>setExcluded(ids=>checked?[...ids,s.id]:ids.filter(id=>id!==s.id))}/>):<p className="bond-exclusion-empty" role="status">没有找到匹配的从者</p>}</div>
      </div>
     </div>
     <label className="check-field"><input type="checkbox" checked={confirmedMlb} onChange={e=>setConfirmedMlb(e.target.checked)}/>需满破的礼装只选库存已确认满破者</label>
     <p className="bond-option-help">新增礼装采用工程满破效果并写入满破要求。库存未记录满破时，勾选会排除这些候选；未勾选需自行确认实际满破情况。</p>
    </details>
   </fieldset>
   <p className="bond-footnote">预估总羁绊统计自有从者。助战礼装各槽按首选的已知羁绊效果估算，冠位助战的追加礼装也计入。</p>
   {operation==='optimize'&&<div className="bond-running" role="status"><LoaderCircle size={18}/>正在规划从者与礼装组合，请稍候…</div>}
   {result&&<div ref={resultRef} className="bond-result">
    <div role="status">
     <h3><CheckCircle2 size={19}/>已应用到当前草稿</h3>
     <div className="bond-result-grid">
      <span>COST<strong>{result.summary.beforeCost} → {result.summary.afterCost}<small> / {result.summary.costLimit}</small></strong></span>
      <span>预估总羁绊<strong>{result.summary.beforeBond.toLocaleString()} → {result.summary.afterBond.toLocaleString()}</strong></span>
      <span>预计变化<strong>{result.summary.gain.toLocaleString(undefined,{signDisplay:'exceptZero'})}</strong></span>
     </div>
    </div>
    <p>补入{result.summary.addedServants}名从者，调整{result.summary.changedSlots}个槽位。关闭弹窗后可用Ctrl+Z撤销本次结果。</p>
    {result.breakdown&&<BondBreakdown breakdown={result.breakdown} data={result.data} catalog={catalog}/>}
    <ul>{result.warnings.map((text:string)=><li key={text}>{text}</li>)}</ul>
   </div>}
  </div>
  <div className="modal-bottom bond-modal-footer"><p id="bond-disabled-reason" className="bond-disabled-reason" role="status">{!busy&&disabledReason}</p><div className="bond-footer-actions"><button className="button" disabled={busy} onClick={onClose}>{result||importResult?'完成':'取消'}</button><button className="button primary" aria-describedby={!busy&&disabledReason?'bond-disabled-reason':undefined} disabled={!settings||busy||blocked||invalid} onClick={()=>void execute()}>{operation==='optimize'?<LoaderCircle className="bond-spinner" size={16}/>:<Play size={16}/>}执行羁绊最大化</button></div></div>
 </Modal>;
}
