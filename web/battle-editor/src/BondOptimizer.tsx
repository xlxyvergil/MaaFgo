import {useEffect,useMemo,useRef,useState} from 'react';
import {AlertTriangle,ChartNoAxesColumn,CheckCircle2,ChevronDown,ChevronRight,Database,FolderOpen,Heart,Layers,LoaderCircle,Play,Shield,SlidersHorizontal,UserRound,UserRoundMinus,Users} from 'lucide-react';
import {api,apiBondInventory} from './api';
import type {BondInventoryImportResult,BondInventorySettings,BondInventoryStatus} from './api';
import {Modal} from './EditorModal';
import {BondBreakdown} from './BondBreakdown';
import {BondSlotExclusions} from './BondSlotExclusions';
import {ServantClassButtons,shortClassName} from './ServantClassButtons';
import {ServantBrowser} from './ServantBrowser';
import {members,isSupportMember,servantFor} from './model';
import type {Catalog,Json} from './model';
import {reservedBondSupport} from './bondOptimizerModel';
import {loadBondOptimizerPreferences,saveBondOptimizerPreferences} from './bondOptimizerPreferences';
import type {BondOptimizerPreferences} from './bondOptimizerPreferences';
import {partyCost,savePartyCostLimit} from './partyCost';
import './bondOptimizer.css';

const regionName=(region:BondInventoryStatus['region'])=>region==='CN'?'国服':region==='JP'?'日服':'';
const inventoryTime=(value?:string|null)=>value&&Number.isFinite(Date.parse(value))?new Date(value).toLocaleString('zh-CN'):'未知时间';

export function BondOptimizer({data,catalog,onApply,onClose,onInventoryImported,initialCostLimit,onCostLimitChange,preferredSupportSlot}:{data:Json;catalog:Catalog;onApply:(response:Json,snapshot:Json)=>void;onClose:()=>void;onInventoryImported:()=>void;initialCostLimit:number;onCostLimitChange:(limit:number)=>void;preferredSupportSlot?:number|null}) {
 const [preferences,setPreferences]=useState(()=>{
  const saved=loadBondOptimizerPreferences();
  const excludeServantIds=[...new Set(saved.excludeServantIds.map(id=>servantFor(catalog,id)?.id??id))];
  return {...saved,excludeServantIds};
 });
 const {ownedServantsOnly:ownedServants,excludeMaxBondServants,ownedEquipsOnly:ownedEquips,preferFullEquips,modifyEquips,confirmedMlbOnly:confirmedMlb,excludeServantIds:excluded}=preferences;
 const [settings,setSettings]=useState<BondInventorySettings|null>(null),[error,setError]=useState(''),[result,setResult]=useState<Json|null>(null);
 const [operation,setOperation]=useState<'optimize'|'import'|null>(null),busy=operation!==null;
 const [importResult,setImportResult]=useState<BondInventoryImportResult['imported']|null>(null),[importError,setImportError]=useState('');
 const [costLimit,setCostLimit]=useState(String(initialCostLimit)),[bondBase,setBondBase]=useState(String(preferences.bondBase)),[rarity,setRarity]=useState(preferences.preferredRarity);
 const [allowedClassKeys,setAllowedClassKeys]=useState(preferences.allowedClassKeys);
 // Slot numbers refer to this party only. Never carry them into browser preferences.
 const [excludeBondSlots,setExcludeBondSlots]=useState<number[]>([]);
 const [reserved,setReserved]=useState<number|null>(()=>reservedBondSupport(data,preferences.reservedSupportSlot??preferredSupportSlot));
 const [rememberFailed,setRememberFailed]=useState(false),[costSaveFailed,setCostSaveFailed]=useState(false);
 // Merge immediate changes with the last saved settings, never with half-edited form fields.
 const remember=(patch:Partial<BondOptimizerPreferences>)=>{
  const next={...preferences,...patch};
  setPreferences(next);
  setRememberFailed(!saveBondOptimizerPreferences(next));
 };
 const [panel,setPanel]=useState<'settings'|'exclude'|'result'>('settings');
 const errorRef=useRef<HTMLDivElement>(null),importFeedbackRef=useRef<HTMLDivElement>(null),inventoryFile=useRef<HTMLInputElement>(null);

 useEffect(()=>{if(error)errorRef.current?.scrollIntoView({block:'nearest'});},[error]);
 useEffect(()=>{if(importResult||importError)importFeedbackRef.current?.scrollIntoView({block:'nearest'});},[importResult,importError]);
 const roster=members(data),support=roster.findIndex(isSupportMember);
 const effectiveReserved=reservedBondSupport(data,reserved);
 const grand=roster.some((m,i)=>i!==support&&m?.grandSvt);
 const costSummary=useMemo(()=>partyCost(data,catalog),[data,catalog]);
 useEffect(()=>{let active=true;api<BondInventorySettings>('/bond/settings').then(value=>{if(active)setSettings(value);}).catch(e=>{if(active)setError(e.message);});return()=>{active=false;};},[]);
 const inventory=settings?.inventory;
 const missing=[ownedServants&&!inventory?.servants?.available&&'从者',ownedEquips&&!inventory?.equips?.available&&'礼装'].filter(Boolean);
 const blocked=!!settings&&missing.length>0;
 const validInteger=(value:string,min:number,max:number)=>/^\d+$/.test(value)&&Number(value)>=min&&Number(value)<=max;
 const invalidReason=!validInteger(costLimit,1,300)?'“队伍COST上限”需要填写1～300的整数。'
  :!validInteger(bondBase,1,1000000)?'“关卡基础羁绊”需要填写1～1000000的整数。'
  :allowedClassKeys.some(key=>!catalog.servants.some(servant=>servant.classKey===key))?'上次选择的职阶在当前图鉴中不可用。请在“规划设置”中展开“允许出战的职阶”，点击“不限职阶”后重新选择。'
  :excluded.length>1000?'排除名单超过 1000 名，无法执行。请在“排除补入从者”中勾选“只看已排除”，筛选后用“批量移出”缩短名单。'
  :effectiveReserved===null?'没有可用的助战槽位，无法补齐队伍。请先在编队中清出一个空位或将一位成员设为助战。':'';
 const invalid=!!invalidReason;
 const disabledReason=!settings?(error?'羁绊资料读取失败，请关闭弹窗后重新打开。':'正在读取本地羁绊资料和库存…')
  :blocked?`本地${missing.join('和')}库存不可用，无法按持有范围补齐。请在“规划设置”中点击“导入抓包文件”，或取消${missing.map(kind=>`“仅使用本地已持有${kind}”`).join('和')}。`:invalidReason;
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
  remember(options);
  setCostSaveFailed(!savePartyCostLimit(Number(costLimit)));
  onCostLimitChange(Number(costLimit));
  const snapshot=data;setPanel('settings');setOperation('optimize');setError('');setResult(null);
  try {
   const response=await api('/bond/optimize','POST',{data:snapshot,options:{...options,costLimit:Number(costLimit),currentCost:null,
    ...(excludeBondSlots.length?{excludeBondSlots}:{})}});
   onApply(response,snapshot);setResult(response);setPanel('result');
  } catch(e){setError((e as Error).message);} finally {setOperation(null);}
 };
 const saveWarning=(rememberFailed||costSaveFailed)&&<div className="bond-message" role="status"><AlertTriangle size={17}/><span>浏览器未能保存全部设置。本次仍可执行，下次打开时请核对选项和排除名单。</span></div>;
 const vacancy=roster.filter((m,i)=>!m?.svtId&&i!==effectiveReserved).length;
 const classSummary=allowedClassKeys.length?allowedClassKeys.map(key=>shortClassName(key,catalog.servants.find(s=>s.classKey===key)?.className)).join('、'):'不限职阶';
 return <Modal title="自动羁绊最大化" onClose={onClose} wide closeDisabled={busy}>
  <nav className="bond-nav" aria-label="羁绊规划">
   <button type="button" disabled={busy} aria-pressed={panel==='settings'} onClick={()=>setPanel('settings')}><SlidersHorizontal size={16}/>规划设置</button>
   <button type="button" disabled={busy} aria-pressed={panel==='exclude'} onClick={()=>setPanel('exclude')}><UserRoundMinus size={16}/>排除补入从者 <b>{excluded.length}</b></button>
   {result&&<button type="button" disabled={busy} aria-pressed={panel==='result'} onClick={()=>setPanel('result')}><ChartNoAxesColumn size={16}/>规划结果</button>}
   <span>{panel==='exclude'?'勾选即排除，仅影响补入的从者':'保留已有从者和助战，自动补齐空位'}</span>
  </nav>
  {saveWarning}
  <div className="bond-modal-body" hidden={panel!=='settings'}>
   {error&&<div ref={errorRef} className="bond-message error" role="alert"><AlertTriangle size={17}/><span>{error}</span></div>}
   <fieldset disabled={busy} className="bond-options">
    <section className="bond-team">
     <h3><Users size={16}/>编队条件<span>当前 COST <b>{costSummary.complete?costSummary.knownTotal:'待确认'}</b> · 待补入 <b>{vacancy}</b> 名</span></h3>
     <div className="bond-option-grid">
      <label className="field"><span>队伍COST上限</span><input aria-label="队伍COST上限" type="number" min={1} max={300} value={costLimit} onChange={e=>setCostLimit(e.target.value)}/><small>执行时同步到当前编队</small></label>
      <label className="field"><span>关卡基础羁绊</span><input aria-label="关卡基础羁绊" type="number" min={1} max={1000000} value={bondBase} onChange={e=>setBondBase(e.target.value)}/><small>比较固定与百分比加成</small></label>
      <label className="field"><span>补齐从者优先星级</span><select aria-label="补齐从者优先星级" value={rarity} onChange={e=>setRarity(Number(e.target.value))}>{[5,4,3,2,1,0].map(n=><option value={n} key={n}>{n} 星</option>)}</select><small>无合适候选时从 5 星逐级回退</small></label>
      <label className="field"><span>助战槽位</span><select aria-label="助战槽位" value={effectiveReserved??''} disabled={support>=0} onChange={e=>setReserved(Number(e.target.value))}>{effectiveReserved===null&&<option value="">请先清出空位</option>}{roster.map((m,i)=>(!m?.svtId||i===support)&&<option value={i} key={i}>第 {i+1} 槽 · {support===i?'沿用当前助战':'预留助战'}</option>)}</select><small>{support>=0?'已有助战，不计入 COST':'此槽留空，稍后选择助战'}</small></label>
     </div>
     {grand&&<small>冠位从者和普通礼装按原 COST 计费，羁绊礼装与报酬提升礼装免费。</small>}
    </section>
    <BondSlotExclusions roster={roster} catalog={catalog} reserved={effectiveReserved} selected={excludeBondSlots} onChange={setExcludeBondSlots}/>
    <div className="bond-rules">
     <section>
      <h3><UserRound size={16}/>补入从者</h3>
      <label className="check-field"><input type="checkbox" checked={ownedServants} onChange={e=>remember({ownedServantsOnly:e.target.checked})}/>仅使用本地已持有从者</label>
      <label className="check-field"><input type="checkbox" checked={excludeMaxBondServants} aria-describedby="bond-exclude-max-help" onChange={e=>remember({excludeMaxBondServants:e.target.checked})}/>排除已达羁绊上限的从者</label>
      <p id="bond-exclude-max-help">仅过滤补位候选。按库存记录判断，羁绊未知的从者仍可补入。</p>
      <button type="button" className="bond-link" onClick={()=>setPanel('exclude')}><UserRoundMinus size={15}/>排除补入从者<span>已排除 {excluded.length} 名</span><ChevronRight size={15}/></button>
     </section>
     <section>
      <h3><Layers size={16}/>礼装搭配</h3>
      <label className="check-field"><input type="checkbox" checked={ownedEquips} onChange={e=>remember({ownedEquipsOnly:e.target.checked})}/>仅使用本地已持有礼装</label>
      <label className="check-field"><input type="checkbox" checked={preferFullEquips} aria-describedby="bond-full-equips-help" onChange={e=>remember({preferFullEquips:e.target.checked})}/>优先铺满礼装</label>
      <p id="bond-full-equips-help">总羁绊相同时，先多装备羁绊礼装，再考虑从者星级。</p>
      <label className="check-field"><input type="checkbox" checked={modifyEquips} onChange={e=>remember({modifyEquips:e.target.checked})}/>允许更换已有普通礼装</label>
      {modifyEquips&&<p>保留助战和冠位三礼装，执行后请核对战斗所需礼装。</p>}
      <label className="check-field"><input type="checkbox" checked={confirmedMlb} onChange={e=>remember({confirmedMlbOnly:e.target.checked})}/>需满破的礼装只选库存已确认满破者</label>
      <p>{confirmedMlb?'库存未记录满破的礼装无法满足满破要求。':'新增礼装按满破效果计算，请自行确认实际满破情况。'}</p>
     </section>
    </div>
    {(!ownedServants||!ownedEquips)&&<div className="bond-message"><AlertTriangle size={16}/><span>已取消部分持有限制，可能补入尚未持有的从者或礼装。请在执行后核对。</span></div>}
    <details className="bond-class-filter">
     <summary><Shield size={16}/>允许出战的职阶<span>{classSummary}</span><ChevronDown size={16}/></summary>
     <p id="bond-class-help">可多选。已有成员和助战也须符合所选职阶。</p>
     <ServantClassButtons catalog={catalog} selectedKeys={allowedClassKeys} label="允许出战的职阶" descriptionId="bond-class-help" allLabel="不限职阶"
      onToggle={key=>setAllowedClassKeys(keys=>keys.includes(key)?keys.filter(item=>item!==key):[...keys,key])} onClear={()=>setAllowedClassKeys([])}/>
    </details>
    <section className="bond-inventory">
     <div className="bond-inventory-heading">
      <h3><Database size={16}/>本地库存</h3>
      <input ref={inventoryFile} type="file" accept=".json,.txt,application/json,text/plain" aria-label="选择登录抓包 JSON 或 TXT 文件" hidden tabIndex={-1} onChange={e=>{const file=e.currentTarget.files?.[0];e.currentTarget.value='';void importInventory(file);}}/>
      <button type="button" className="button" aria-describedby="bond-inventory-import-help" disabled={!settings||busy} onClick={()=>inventoryFile.current?.click()}>
       {operation==='import'?<LoaderCircle size={15} className="bond-spinner" aria-hidden="true"/>:<FolderOpen size={15} aria-hidden="true"/>}
       {operation==='import'?'正在导入抓包…':'导入抓包文件'}
      </button>
     </div>
     <div className="bond-inventories">
      {(['servants','equips'] as const).map(kind=>{
       const status=inventory?.[kind],capture=status?.source==='capture';
       return <div key={kind}>
        <div>
         <strong>{kind==='servants'?'从者':'礼装'} {status?.available&&<b>{status.count}</b>}</strong>
         {status?.available&&!!status.bondKnown&&<span><Heart size={12}/>已记录 {status.bondKnown} 名从者的羁绊</span>}
        </div>
        <span>{!settings?'正在读取…':status?.available?`${capture?regionName(status.region)+'抓包导入':'扫描'} · ${inventoryTime(status.generatedAt)}`:'没有可用的完整本地库存'}</span>
        {status?.available&&status.capturedAt&&<small>抓包时间 {inventoryTime(status.capturedAt)}</small>}
       </div>;
      })}
     </div>
     {(['servants','equips'] as const).some(kind=>inventory?.[kind].catalogComplete===false)&&<p className="bond-partial"><AlertTriangle size={13}/>部分卡片未能识别，库存可能不完整。</p>}
     <p id="bond-inventory-import-help">支持国服或日服登录抓包（JSON、TXT），自动解压 Gzip。导入会替换本地从者库和礼装库，只计入背包中的卡。</p>
    </section>
    {operation==='import'&&<p className="bond-option-help" role="status">正在读取抓包并更新本地库存…</p>}
    {importError&&<div ref={importFeedbackRef} className="bond-message error" role="alert"><AlertTriangle size={16} aria-hidden="true"/><span>{importError}</span></div>}
    {importResult&&<div ref={importFeedbackRef} className="bond-message success" role="status">
     <CheckCircle2 size={17} aria-hidden="true"/>
     <div>已导入{regionName(importResult.region)}库存，包含 {importResult.servants} 种从者、{importResult.equips} 种礼装，已记录 {importResult.bondKnown} 名从者的羁绊等级与上限。
      {!!importResult.unmatchedCardCount&&<div>{importResult.unmatchedCardCount} 张卡片未归入库存，可能包括强化素材或图鉴尚未收录的卡片。</div>}
      {importResult.backupCreated&&<div>原有库存已备份。</div>}
     </div>
    </div>}
   </fieldset>
  </div>
  <fieldset className="bond-exclusions" hidden={panel!=='exclude'} disabled={busy}>
   <ServantBrowser mode="exclude" catalog={catalog} excluded={excluded} onChange={excludeServantIds=>remember({excludeServantIds})}/>
  </fieldset>
  {result&&panel==='result'&&<div className="bond-modal-body">
   <div className="bond-result">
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
    <p>仅统计自有从者的羁绊。助战礼装按各槽首选的已知效果估算，包含冠位助战的追加礼装。</p>
   </div>
  </div>}
  <div className="modal-bottom bond-modal-footer">
   <p id="bond-disabled-reason" className="bond-disabled-reason" role="status">{busy?(operation==='optimize'?'正在规划从者与礼装组合…':'正在更新本地库存…'):disabledReason||'不计羁绊的号位在关闭弹窗后重置。补位排除名单和搭配选项自动保存。'}</p>
   <div className="bond-footer-actions">
    <button className="button" disabled={busy} onClick={onClose}>{result||importResult?'完成':'取消'}</button>
    <button className="button primary" aria-describedby="bond-disabled-reason" disabled={!settings||busy||blocked||invalid} onClick={()=>void execute()}>{operation==='optimize'?<LoaderCircle className="bond-spinner" size={16}/>:<Play size={16}/>}执行羁绊最大化</button>
   </div>
  </div>
 </Modal>;
}
