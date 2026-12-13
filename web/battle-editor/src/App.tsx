import {ServantFormPicker} from './ServantFormPicker';
import {setServantForm} from './servantForms';
import type {ServantForm} from './servantForms';
import {useCallback,useEffect,useId,useLayoutEffect,useMemo,useRef,useState} from 'react';
import type {ReactNode} from 'react';
import {Swords,Users,Layers,CheckCheck,Save,Undo2,Redo2,Plus,Search,ChevronDown,ChevronUp,ArrowLeft,ArrowRight,ArrowUp,ArrowDown,Copy,Trash2,X,Upload,Download,FileJson,Sun,Moon,ExternalLink,FolderOpen,AlertTriangle,CheckCircle2,ArrowLeftRight,GripVertical,Link as LinkIcon,RefreshCw,Settings2,Shield,Shirt,Heart,Play,Power,Clipboard,Info,BookOpen,Image as ImageIcon,Sparkles} from 'lucide-react';
import {api,session,ApiError,apiSupportCE,apiPNG} from './api';
import {LatestRequest,completeCatalog} from './catalogRefresh';
import type {CatalogSnapshot,CatalogUpdate} from './catalogRefresh';
import {useEditorLibrary} from './useEditorLibrary';
import {SupportCEInstall} from './SupportCEInstall';
import {AiTeamPanel,BondOptimizer,CommonTeamsDialog,ImportDialog,LocalBattleImport,ShareImageExport,SupportCEInstallDialog,preloadEditorDialogs} from './editorDialogs';
import {clone,allPlanActions,newBattle,assertEditable,members,setMember,turnsOf,writeTurns,rosterAt,canChange,isSwap,titleOf,colorName,colorClass,colorOf,makeCard,move,actionTitle,remapSlots,skillAt,servantFor,replaceServant,swapMembers,filterCatalog,appendSkillAt,appendSkillEntry,appendNPEntry,newServantAdvancedFilters,matchServantAdvanced,npFilterSummary,isRetire,retirementInfoAt,actionMemberAt,bindEntryActor,bindCardActor} from './model';
import {editExtraTurn,editTurnList,extraTurnsOf,locateExtraTurn,projectExtraTurn} from './extraTurns';
import type {TurnEdit,TurnPosition} from './extraTurns';
import {TurnSidebar} from './TurnSidebar';
import type {Json,Catalog,Servant,Equip,Mystic,Entry,Turn} from './model';
import {actionRosterAt,actionSlotLayout,resolveActionActor,resolveAllyTarget} from './actionRoster';
import {PartyCard,SkillIcon} from './PartyCard';
import {Modal} from './EditorModal';
import {BattleStage} from './BattleStage';
import {EnemyTargetField} from './EnemyTargetField';
import {GlobalAdvancedStrategy as AdvancedStrategy} from './GlobalAdvancedStrategy';
import {patchAdvancedStrategy} from './advancedStrategy';
import {BattleSummary} from './BattleSummary';
import {ActionQueue} from './ActionQueue';
import {CardArtwork} from './NPCardPreview';
import {npAtAction,previewTurn} from './battlePreview';
import {cardPreviewRegion as resolveCardPreviewRegion,cardArtworkRequest} from './npCardRequest';
import type {CardPreviewConfig} from './npCardRequest';
import {swapAttackCardPositions,removeAttackCard,isAnyServantAttackCard,isAutoAttackCard,mergeAttackCard,setAttackCard} from './attackCards';
import {clearEquipRequirement,equipCandidatesForDisplay,setEquipCandidate,removeEquipCandidate,updateEquipCandidate} from './equipRequirements';
import {EquipCandidateEditor} from './EquipCandidateEditor';
import {setGrandBondEffect} from './grandBondEffect';
import type {StageCommit} from './manualReady';
import {restoreNamingSource,suggestBattleFileName,importedBattleFileName,availableBattleFileName,sameBattleFileName} from './battleFileName';
import type {NamingSource} from './battleFileName';
import {BattleSaveDialog} from './BattleSaveDialog';
import {battleSourceRecord,prepareBattleSave,preparedSaveMatches,battleSaveRequest} from './battleSave';
import type {BattleSource,PreparedBattleSave} from './battleSave';
import {AdvancedServantFilters} from './AdvancedServantFilters';
import {prepareImportedBattle} from './chaldeaImport';
import {initialEventRegion} from './commonTeamsModel';
import type {CommonTeamRegion} from './commonTeamsModel';
import {BattleLibrary} from './BattleLibrary';
import {planTarget,previewPlan} from './aiPlanModel';
import type {Plan,PlanOutcome} from './aiPlanModel';
import {substituteMember} from './aiTeamModel';
import type {Substitution} from './aiTeamModel';
import {ServantClassButtons} from './ServantClassButtons';
import {PartyCostDisplay,PartyCostSettings} from './PartyCostPanel';
import {partyCost,partyCostLimitWarning,loadPartyCostLimit,savePartyCostLimit} from './partyCost';
import {bondResultTeam} from './bondOptimizerModel';
import {usePartyPointerDrag} from './usePartyPointerDrag';
import {useEquipPointerDrag} from './useEquipPointerDrag';
import {SERVANT_SORT_OPTIONS,defaultServantSelectorPreferences,loadServantSelectorPreferences,saveServantSelectorPreferences,sortServants} from './servantSelectorPreferences';
import type {ServantSortKey,SortDirection} from './servantSelectorPreferences';
import {defaultEquipSelectorPreferences,loadEquipSelectorPreferences,saveEquipSelectorPreferences} from './equipSelectorPreferences';
import {swapEquipRequirements} from './equipDrag';
import type {EquipDragPosition} from './equipDrag';
import {newServantDefaults,fillMissingTaskSkillDefaults,newTeamSupportSlot,newTeamMemberDefaults,restoreNewTeamFirstSupport,hasServantIdentity,isUnspecifiedSupport,isSupportMember,memberLabel,clearSupportServantRequirement,setMemberEquipRequirement} from './model';
import {specialSkillChoiceFor,setEntrySpecialSkillChoice,specialSkillChoiceLabel,reconcileSpecialSkillChoices} from './specialSkillChoices';
import {SpecialSkillOptions} from './SpecialSkillOptions';
import {AdvancedEquipFilters} from './AdvancedEquipFilters';
import {EquipCatalogCard,EquipDetails} from './EquipCatalogDetails';
import {EQUIP_SORT_OPTIONS,equipAdvancedFilterCount,matchEquipAdvanced,normalizeEquipAdvancedFilters,newEquipAdvancedFilters,sortEquips} from './equipFilters';
import type {EquipSortKey} from './equipFilters';
import {selectableEquips,supportEquipRequirement} from './supportEquipSelection';
import type {SupportEquipRequirement} from './supportEquipSelection';
import {hasSupportStarMapRequirement,supportStarMapFields} from './supportStarMap';
import type {SupportStarMapField,SupportStarMapLevels} from './supportStarMap';
import {setMemberSupportType} from './model';

const emptyCatalog:Catalog={servants:[],equips:[],mysticCodes:[]};
const encode=(value:any)=>JSON.stringify(value);
const time=(date:any)=>date?new Date(typeof date==='number'&&date<1e12?date*1000:date).toLocaleString('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'}):'—';
const uid=()=>crypto.randomUUID?.()??`${Date.now()}-${Math.random().toString(16).slice(2)}`;

function AddExtraTurnButton({afterExtra,onAdd}:{afterExtra:boolean;onAdd:()=>void}) {
 const helpId=useId();
 const [open,setOpen]=useState(false);
 useEffect(()=>{
  if(!open)return;
  const dismiss=(event:KeyboardEvent)=>{if(event.key==='Escape')setOpen(false);};
  window.addEventListener('keydown',dismiss);
  return ()=>window.removeEventListener('keydown',dismiss);
 },[open]);
 return <span className="extra-turn-help" onPointerEnter={e=>{if(e.pointerType!=='touch')setOpen(true);}} onPointerLeave={()=>setOpen(false)}>
  <button type="button" className="button add-extra-turn" aria-describedby={helpId}
   onFocus={e=>{if(e.currentTarget.matches(':focus-visible'))setOpen(true);}} onBlur={()=>setOpen(false)}
   onClick={()=>{setOpen(false);onAdd();}}><Plus size={16}/>添加额外回合</button>
  <span className="extra-turn-tip" id={helpId} role="tooltip" hidden={!open}>
   <strong>本轮还有敌人时，用额外回合补刀</strong>
   额外回合按顺序执行，留空时只出普通卡。<br/>
   换轮后跳过剩余的额外回合，执行下一主回合。
   {afterExtra&&<small>点击可在当前额外回合后插入一个同级回合。</small>}
  </span>
 </span>;
}

function Avatar({item,size='normal'}:{item?:{image?:string|null;name?:string;id?:number};size?:string}){const [failed,setFailed]=useState(false);useEffect(()=>setFailed(false),[item?.image]);return <div className={`avatar ${size}`} aria-label={item?.name}>{item?.image&&!failed?<img src={item.image} alt={item.name??''} loading="lazy" onError={()=>setFailed(true)}/>:<span>{item?.name?.slice(0,1)||'◇'}</span>}</div>;}
function CatalogRarity({rarity}:{rarity?:number}) {
 const known=typeof rarity==='number'&&Number.isInteger(rarity)&&rarity>=0&&rarity<=5,label=known?`${rarity}星`:'星级未知';
 return <span className={`catalog-rarity ${known?'':'unknown'}`} role="img" aria-label={label} title={label}>{known?(rarity===0?'☆':'★'.repeat(rarity)):'—'}</span>;
}
function CatalogClassIcon({servant,catalog}:{servant:Servant;catalog:Catalog}) {
 const src=servant.classIcon||catalog.uiAssets?.classes?.[servant.classKey??''];
 const [failed,setFailed]=useState(false);useEffect(()=>setFailed(false),[src]);
 return <span className="catalog-class-icon" title={servant.className??'职阶'} aria-hidden="true">{src&&!failed?<img src={src} alt="" loading="lazy" draggable={false} onError={()=>setFailed(true)}/>:<Shield size={22}/>}</span>;
}
const EVENT_REGION_KEY='maafgo-editor-event-region-v1';
function readStoredEventRegion():string|null{try{return localStorage.getItem(EVENT_REGION_KEY);}catch{return null;}}
function Hint({children}:{children:ReactNode}){return <div className="hint"><Info size={15}/><span>{children}</span></div>;}
function NumberField({label,value,onChange,min=0,max=999,help,icon}:{label:string;value:any;onChange:(v:number|undefined)=>void;min?:number;max?:number;help?:string;icon?:ReactNode}){return <label className={`field ${icon?'skill-level-field':''}`}><span>{icon}{label}</span><input type="number" min={min} max={max} value={value??''} placeholder="未指定" onChange={e=>onChange(e.target.value===''?undefined:Number(e.target.value))}/>{help&&<small>{help}</small>}</label>;}
function SupportStarMapFields({values,onChange}:{values:Json;onChange:(key:SupportStarMapField,value:number|undefined)=>void}){
 const helpId=useId();
 return <>
  <div className="subsection-title">助战星图筛选 <small>达到填入值即可，留空不限</small></div>
  <div className="field-row">{supportStarMapFields.map(({key,label,help})=>{
   const value=values[key];
   return <label className="field" key={key}><span>{label}</span>
    <input type="text" inputMode="numeric" pattern="[0-9]{0,4}" placeholder="不限" aria-label={label} aria-describedby={helpId+key}
     value={typeof value==='number'||typeof value==='string'?value:''}
     onChange={e=>{
      const text=e.target.value;
      if(/^[0-9]{0,4}$/.test(text))onChange(key,text===''?undefined:Number(text));
     }}/>
    <small id={helpId+key}>{help}</small>
   </label>;
  })}</div>
 </>;
}
function NewStarMapSupport({onClose,onCreate}:{onClose:()=>void;onCreate:(levels:SupportStarMapLevels)=>void}){
 const [levels,setLevels]=useState<SupportStarMapLevels>({});
 return <Modal title="设置好友助战" onClose={onClose}>
  <form className="modal-content" onSubmit={e=>{e.preventDefault();if(hasSupportStarMapRequirement(levels))onCreate(levels);}}>
   <SupportStarMapFields values={levels} onChange={(key,value)=>setLevels(previous=>{
    const next={...previous};
    updateValue(next,key,value);
    return next;
   })}/>
   <div className="modal-bottom">
    <button type="button" className="button" onClick={onClose}>取消</button>
    <button type="submit" className="button primary" disabled={!hasSupportStarMapRequirement(levels)}>确定</button>
   </div>
  </form>
 </Modal>;
}
function Chip({children,className=''}:{children:ReactNode;className?:string}){return <span className={`chip ${className}`}>{children}</span>;}
function updateValue(object:Json,key:string,value:any){if(value===undefined)delete object[key];else object[key]=value;}
function DownloadButton({data,name,raw}:{data:Json;name:string;raw?:string}){return <button className="button" onClick={()=>{const url=URL.createObjectURL(new Blob([raw??JSON.stringify(data,null,2)],{type:'application/json;charset=utf-8'}));const a=document.createElement('a');a.href=url;a.download=name.endsWith('.json')?name:`${name}.json`;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);}}><Download size={16}/>{raw?'下载导入原文':'下载保真 JSON'}</button>;}

export default function App(){
 const [strategyFormError,setStrategyFormError]=useState('');
 const [data,setData]=useState<Json>(newBattle),[catalog,setCatalog]=useState<Catalog>(emptyCatalog),[cap,setCap]=useState<Json>({}),[status,setStatus]=useState<'loading'|'ready'|'offline'>('loading');
 const [history,setHistory]=useState<Json[]>([]),[future,setFuture]=useState<Json[]>([]),[tab,setTab]=useState<'team'|'turns'|'check'>('team'),[slot,setSlot]=useState(0),[turn,setTurn]=useState(0),[extra,setExtra]=useState<number|null>(null),[action,setAction]=useState<number|null>(null);
 const [theme,setTheme]=useState(()=>localStorage.getItem('maafgo-editor-theme-v2')||'light'),[source,setSource]=useState<{name:string;hash:string;path:string}|null>(null),[saved,setSaved]=useState(()=>encode(newBattle())),[draftStatus,setDraftStatus]=useState('草稿准备中'),[error,setError]=useState(''),[notice,setNotice]=useState(''),[busy,setBusy]=useState(false),[aiOpen,setAiOpen]=useState(false);
 const [namingSource,setNamingSource]=useState<NamingSource>('local');
 const [preferredFileName,setPreferredFileName]=useState<string|null>(null),[pendingSave,setPendingSave]=useState<PreparedBattleSave|null>(null);
 const saving=useRef(false);
 const [extensionInstalling,setExtensionInstalling]=useState(false),extensionPending=useRef(false);
 const catalogRequests=useRef(new LatestRequest<CatalogSnapshot>()),catalogRefreshId=useRef(0);
 const latestCatalog=useRef<CatalogSnapshot>({catalog:emptyCatalog,revision:null});
 const [partial,setPartial]=useState(false);
 const [catalogRefreshing,setCatalogRefreshing]=useState(false),[catalogRefreshError,setCatalogRefreshError]=useState('');
 const applyCatalog=useCallback((snapshot:CatalogSnapshot)=>{
  latestCatalog.current=snapshot;
  setCatalog(snapshot.catalog);
  setPartial(!!snapshot.partial);
 },[]);
 const fetchCatalog=useCallback(()=>catalogRequests.current.join(async signal=>{
  const base=latestCatalog.current;
  if(!base.revision)return {catalog:await api<Catalog>('/catalog','GET',undefined,signal),revision:null};
  const result=await api<CatalogUpdate>('/catalog/update?revision='+encodeURIComponent(base.revision),'GET',undefined,signal);
  return completeCatalog(base,result);
 },applyCatalog),[applyCatalog]);
 const refreshCatalog=useCallback(async()=>{
  if(extensionPending.current)return false;
  const request=++catalogRefreshId.current;
  setCatalogRefreshing(true);setCatalogRefreshError('');
  try{return await fetchCatalog();}
  catch(cause){
   if(request===catalogRefreshId.current){
    if(cause instanceof ApiError&&['invalid_token','service_stopping','project_mismatch','project_required'].includes(cause.code)){
     setStatus('offline');
     setCatalogRefreshError(cause.message);
    }else{
     const detail=cause instanceof ApiError?cause.message:'暂时无法从本地编辑服务读取最新礼装资料。';
     setCatalogRefreshError(latestCatalog.current.partial
      ?`礼装识别资料尚未加载，暂时无法筛选礼装。${detail} 请点击“刷新礼装列表”重试。`
      :`礼装列表刷新失败，当前仍显示上次的结果。${detail} 请点击“刷新礼装列表”重试。`);
    }
   }
   return false;
  }finally{if(request===catalogRefreshId.current)setCatalogRefreshing(false);}
 },[fetchCatalog]);
 const installSupportExtension=async(file:File)=>{
  if(extensionPending.current)throw new Error('已有礼装扩展正在安装，请等待安装完成。');
  if(status!=='ready')throw new Error('编队编辑器服务尚未连接，无法安装礼装扩展。请重新连接服务后重试。');
  extensionPending.current=true;setExtensionInstalling(true);
  catalogRequests.current.invalidate();catalogRefreshId.current++;
  setCatalogRefreshing(false);setCatalogRefreshError('');
  try{
   const result=await apiSupportCE(file);
   try{if(!await fetchCatalog())throw new Error('catalog request superseded');}catch{throw new Error(`已安装 ${result.installed} 种助战礼装，但列表尚未刷新。请返回礼装选择后点击“刷新礼装列表”，无需重复安装。`);}
   const message=`已安装 ${result.installed} 种助战礼装，列表已刷新。`;setNotice(message);return message;
  }catch(cause){
   if(cause instanceof ApiError&&['invalid_token','service_stopping','project_mismatch','project_required','support_ce_connection'].includes(cause.code)){
    setStatus('offline');setDraftStatus('服务断开 · 编辑内容仍保留在页面');
   }
   throw cause;
  }finally{extensionPending.current=false;setExtensionInstalling(false);}
 };
 const [newTeamFirstSupport,setNewTeamFirstSupport]=useState(true);
 const defaultSupportSlot=newTeamSupportSlot(data,newTeamFirstSupport);
 const [costLimit,setCostLimit]=useState(loadPartyCostLimit);
 const costSummary=useMemo(()=>partyCost(data,catalog),[data,catalog]);
 useEffect(()=>{savePartyCostLimit(costLimit);},[costLimit]);
 const [cardPreviewRegion,setCardPreviewRegion]=useState(()=>resolveCardPreviewRegion(localStorage.getItem('maafgo-editor-card-region-v1')));
 const [eventRegion,setEventRegion]=useState(()=>initialEventRegion(window.location.search,readStoredEventRegion()));
 const [modal,setModal]=useState<'library'|'import'|'local-import'|'save'|'json'|'swap'|'drafts'|'bond'|'cost'|'share-export'|'common-teams'|'star-map-support'|null>(null),[selector,setSelector]=useState<{type:'servant'|'equip'|'mystic';slot?:number;equip?:string;candidate?:number;createSupport?:boolean;formFor?:number;purpose?:'preferred-attacker'|'opening-hand'}|null>(null),[libraryQuery,setLibraryQuery]=useState(''),[fileName,setFileName]=useState(''),[validation,setValidation]=useState<Json|null>(null),[raw,setRaw]=useState(''),[rawOriginal,setRawOriginal]=useState<string|null>(null),[swapTarget,setSwapTarget]=useState(1);
 const costWarning=status==='loading'?null:partyCostLimitWarning(costSummary,costLimit);
 const reviewIssues:Json[]=[...(validation?.issues??[]),...(costWarning?[costWarning]:[])];
 const draft=useRef({id:uid(),revision:0});const draftTimer=useRef<ReturnType<typeof setTimeout>|undefined>(undefined),draftChain=useRef(Promise.resolve(true));const current=useRef(data);current.current=data;
 const fileInput=useRef<HTMLInputElement>(null);
 const exchangeSlots=(from:number,to:number)=>{if(from===to)return;apply(d=>swapMembers(d,from,to));setSlot(to);const hasActions=(current.current.actions??[]).length>0;setNotice(`已交换槽位 ${from+1} 与 ${to+1}，从者及礼装一同移动。${hasActions?'已有战斗动作仍指向原槽位，请在回合页检查；可按 Ctrl+Z 撤销。':'可按 Ctrl+Z 撤销。'}`);};
 const partyDrag=usePartyPointerDrag({onExchange:exchangeSlots,resetKey:data,enabled:tab==='team'&&!modal&&!selector});
 const exchangeEquips=(from:EquipDragPosition,to:EquipDragPosition)=>{let changed=false;apply(d=>{changed=swapEquipRequirements(d,from,to);});if(changed){setSlot(to.slot);setNotice(`已调整槽位 ${from.slot+1} 礼装 ${from.key.slice(-1)} 与槽位 ${to.slot+1} 礼装 ${to.key.slice(-1)}，可按 Ctrl+Z 撤销。`);}};
 const equipDrag=useEquipPointerDrag({data,onExchange:exchangeEquips,enabled:tab==='team'&&!modal&&!selector});
 const {draggedSlot,dropSlot}=partyDrag;

 const dirty=encode(data)!==saved;const turns=useMemo(()=>turnsOf(data,catalog),[data,catalog]),roster=members(data),selectedMember=roster[slot];const servantById=useMemo(()=>new Map(catalog.servants.flatMap(s=>[[s.id,s] as const,...(s.aliases??[]).map(alias=>[Number(alias),s] as const)])),[catalog]);
 const selectedHasIdentity=hasServantIdentity(selectedMember),selectedUnspecifiedSupport=isUnspecifiedSupport(selectedMember);
 const classFilter=selectedMember?.supportClassFilter??'def';
 const validClassFilter=classFilter==='def'||classFilter==='all';
 const selectedHasStarMap=hasSupportStarMapRequirement(selectedMember);
 const parentIndex=Math.min(turn,Math.max(0,turns.length-1));
 const extras=extraTurnsOf(turns[parentIndex]);
 const extraIndex=parentIndex===turn&&extra!==null&&extras[extra]?extra:null;
 const activeTurnIndex=parentIndex+(extraIndex===null?0:extraIndex+1);
 const activeData=useMemo(()=>extraIndex===null?data:projectExtraTurn(data,parentIndex,extraIndex,catalog),[data,parentIndex,extraIndex,catalog]);
 const activeTurns=useMemo(()=>activeData===data?turns:turnsOf(activeData,catalog),[activeData,data,turns,catalog]);
 const selectedTurn=activeTurns[activeTurnIndex],turnEntries=selectedTurn?.entries??[];
 const attackIndex=turnEntries.findIndex(entry=>entry.raw?.type==='attack');
 // Browsing an unconfigured turn keeps the attack out of the saved plan.
 const pendingAttack=attackIndex<0?emptyAttackEntry((turnEntries.at(-1)?.index??-1)+1):null;
 const editableEntries=pendingAttack?[...turnEntries,pendingAttack]:turnEntries;
 const activeActionIndex=action!=null&&editableEntries[action]?action:attackIndex<0?turnEntries.length:attackIndex;
 const selectedEntry=editableEntries[activeActionIndex];
 const selectedEmptyTurn=selectedTurn?.entries.length===1&&selectedTurn.entries[0].raw?.type==='attack'&&Array.isArray(selectedTurn.entries[0].raw.attacks)&&selectedTurn.entries[0].raw.attacks.length===0;
 const apply=useCallback((edit:((d:Json)=>void)|Json)=>{
  const prev=current.current,next=typeof edit==='function'?clone(prev):edit;
  let specialNotice='';
  try{
   if(typeof edit==='function')edit(next);
   specialNotice=reconcileSpecialSkillChoices(prev,next,catalog).find(item=>item.code==='special_defaults_materialized')?.message??'';
  }catch(e){setError((e as Error).message);return;}
  if(encode(next)===encode(prev))return;
  current.current=next;setHistory(h=>[...h.slice(-79),prev]);setFuture([]);setData(next);setValidation(null);
  if(specialNotice){setNotice(specialNotice);queueMicrotask(()=>setNotice(message=>message.includes(specialNotice)?message:`${message} ${specialNotice}`.trim()));}
 },[catalog]);
 const undo=useCallback(()=>{if(!history.length)return;const previous=current.current;setFuture(f=>[previous,...f]);const next=history[history.length-1];current.current=next;setData(next);setHistory(h=>h.slice(0,-1));setValidation(null);},[history]);
 const redo=useCallback(()=>{if(!future.length)return;const prev=current.current;setHistory(h=>[...h,prev]);current.current=future[0];setData(future[0]);setFuture(f=>f.slice(1));setValidation(null);},[future]);
 useEffect(()=>{document.documentElement.dataset.theme=theme;localStorage.setItem('maafgo-editor-theme-v2',theme);},[theme]);
 useEffect(()=>{localStorage.setItem('maafgo-editor-card-region-v1',cardPreviewRegion);},[cardPreviewRegion]);
 const changeEventRegion=(region:CommonTeamRegion)=>{setEventRegion(region);try{localStorage.setItem(EVENT_REGION_KEY,region);}catch{/* 浏览器禁止存储时只影响下次打开的默认区服。 */}};
 const {plans,draftList,favoriteBattle,publishBattles}=useEditorLibrary(status==='ready',modal);
 const battles=plans.listing?.battles??[],drafts=draftList.listing?.drafts??[];
 const connecting=useRef(false);
 const connect=useCallback(async()=>{
  if(connecting.current)return;
  connecting.current=true;
  catalogRequests.current.invalidate();catalogRefreshId.current++;
  setStatus('loading');setError('');setCatalogRefreshing(false);setCatalogRefreshError('');
  try{
   await session();
   const cp=await api('/capabilities');
   const snapshot=cp.stagedCatalog===true?await api<CatalogSnapshot>('/catalog/initial'):{catalog:await api<Catalog>('/catalog'),revision:null};
   if(!snapshot.catalog)throw new Error('本地编辑服务没有返回编队资料，暂时无法选择从者。请点击“重新连接”重试。');
   applyCatalog(snapshot);setCap(cp);setStatus('ready');
  }catch(e){setStatus('offline');setError((e as Error).message);}
  finally{connecting.current=false;}
 },[applyCatalog]);
 useEffect(()=>{void connect();},[connect]);
 useEffect(()=>{if(status==='ready')return preloadEditorDialogs();},[status]);
 // Prime only the active turn's front line, one card at a time. Navigation
 // cancels the remaining queue and the normal renderer uses the HTTP cache.
 useEffect(()=>{
  if(status!=='ready'||tab!=='team'||!cap.npCardPreview?.enabled||!members(activeData).some(hasServantIdentity))return;
  let cancelled=false;
  const warm=async()=>{
   const config=cap.npCardPreview,region=resolveCardPreviewRegion(cardPreviewRegion,config);
   const {front}=previewTurn(activeData,latestCatalog.current.catalog,activeTurnIndex);
   for(const {member,np} of front){
    if(cancelled||document.hidden)return;
    const {url}=cardArtworkRequest({kind:'np',member,np,config,region});
    if(url)await apiPNG(url,undefined,'low').catch(()=>undefined);
   }
  };
  const timer=setTimeout(()=>void warm().catch(()=>undefined),200);
  return ()=>{cancelled=true;clearTimeout(timer);};
 },[status,tab,activeData,activeTurnIndex,cap.npCardPreview,cardPreviewRegion]);
 // Reads for the first equip picker are shared with the background preload.
 // Subsequent opens check just the revision, keeping the current list visible.
 const needsDetails=aiOpen||selector?.type==='equip'||modal==='bond'||modal==='common-teams'||modal==='import'||modal==='share-export';
 useEffect(()=>{
  if(status!=='ready'||!partial)return;
  if(needsDetails){void refreshCatalog();return;}
  const timer=setTimeout(()=>void refreshCatalog(),100);
  return ()=>clearTimeout(timer);
 },[status,partial,needsDetails,refreshCatalog]);
 useEffect(()=>{
  if(status==='ready'&&selector?.type==='equip'&&!latestCatalog.current.partial)void refreshCatalog();
 },[selector,status,refreshCatalog]);
 useEffect(()=>{if(status!=='ready')return;const timer=setInterval(()=>{api('/heartbeat','POST',{}).catch(()=>{setStatus('offline');setDraftStatus('服务断开 · 编辑内容仍保留在页面');});},25000);return()=>clearInterval(timer);},[status]);
 const flushDraft=useCallback(()=>{if(status!=='ready')return Promise.resolve(false);const snapshot=clone(current.current);const editorState={tab,slot,turn,extra,action,namingSource,preferredFileName,newTeamFirstSupport};const record=draft.current;setDraftStatus('正在保存草稿…');draftChain.current=draftChain.current.then(async()=>{try{const r=await api(`/drafts/${record.id}`,'PUT',{data:snapshot,editorState,revision:record.revision,sourceName:source?.name??null,sourceHash:source?.hash??null});record.revision=r.revision;if(draft.current===record)setDraftStatus(`草稿已保存 ${time(r.savedAt||new Date().toISOString())}`);return true;}catch(e){if(draft.current===record)setDraftStatus('草稿保存失败');setError((e as Error).message);return false;}});return draftChain.current;},[status,tab,slot,turn,extra,action,source,namingSource,preferredFileName,newTeamFirstSupport]);
 useEffect(()=>{if(status!=='ready')return;setDraftStatus('草稿同步中…');clearTimeout(draftTimer.current);draftTimer.current=setTimeout(()=>void flushDraft(),1000);return()=>clearTimeout(draftTimer.current);},[data,status,flushDraft]);
 useEffect(()=>{const handler=(e:BeforeUnloadEvent)=>{if(dirty){e.preventDefault();e.returnValue='';}};window.addEventListener('beforeunload',handler);return()=>window.removeEventListener('beforeunload',handler);},[dirty]);
 const install=async(next:Json,origin?:BattleSource|null,original?:string,nextNamingSource:NamingSource='local',useNewTeamFirstSupport=false,inheritedName?:string|null)=>{if(saving.current){setError('正在保存方案，请等待保存完成后再切换。');return false;}assertEditable(next);clearTimeout(draftTimer.current);const switchingFrom=current.current;const synced=await flushDraft();if(saving.current){setError('正在保存方案，请等待保存完成后再切换。');return false;}if(current.current!==switchingFrom){setError("等待草稿期间内容再次发生更改，已保留当前方案；请重新选择要打开的方案。");return false;}if(!synced&&dirty){setError('当前修改尚未成功保存为草稿，已保留当前方案并取消切换。请恢复服务后重试，或先下载保真 JSON 备份。');return false;}draft.current={id:uid(),revision:0};current.current=next;setData(next);setHistory([]);setFuture([]);setSource(origin??null);
  // A restored draft with no preferred filename still follows edits to its title.
  setPreferredFileName(origin?.name??(inheritedName===null?null:importedBattleFileName(next,inheritedName)));
  setPendingSave(null);setNamingSource(nextNamingSource);setNewTeamFirstSupport(useNewTeamFirstSupport);setSaved(origin||encode(next)===encode(newBattle())?encode(next):'');setRawOriginal(original??null);setValidation(null);setTurn(0);setExtra(null);setAction(null);setSlot(0);setModal(null);return true;};
 const openAiTeam=async(teamId:number,substitution:Substitution|null)=>{try{const r=await api('/import','POST',{source:`https://link.chaldea.center/laplace/share?id=${teamId}`});if(r.teamId!==teamId)throw new Error('Chaldea 返回的队伍与所选队伍不一致，已保留当前方案。请重新查询后再打开。');if(!await installImported(r.data,null,undefined,'chaldea',false,undefined,r.validation))return false;if(substitution)apply(d=>{d.team=substituteMember(d,substitution,catalog).team;});setTab('team');setNotice(substitution?`Chaldea 队伍 #${teamId} 已导入草稿，第 ${substitution.slot+1} 位已换成 ${servantFor(catalog,substitution.svtId)?.name??`从者 #${substitution.svtId}`}。原剧本按原从者编写，请在“回合逻辑”复核涉及该位置的动作；按 Ctrl+Z 可只撤销这次换人。`:`Chaldea 队伍 #${teamId} 已导入草稿，请在“检查与保存”核对后保存方案。`);return true;}catch(e){setError((e as Error).message);return false;}};
 const installImported=async(next:Json,origin?:BattleSource|null,original?:string,nextNamingSource:NamingSource='local',useNewTeamFirstSupport=false,inheritedName?:string|null,checked?:Json|null)=>{
  const imported=prepareImportedBattle(next);
  const report=imported!==next||checked===undefined?await api('/validate','POST',{data:imported}):checked;
  if(!await install(imported,origin,original,nextNamingSource,useNewTeamFirstSupport,inheritedName))return false;
  if(origin&&imported!==next)setSaved(encode(next));
  setValidation(report??null);
  return true;
 };
 const openBattle=async(name:string)=>{setBusy(true);try{const r=await api(`/battles/${encodeURIComponent(name)}`);if(await install(r.data,battleSourceRecord(r)))setNotice(`已打开 ${r.name}`);}catch(e){setError((e as Error).message);}finally{setBusy(false);}};
 const validate=useCallback(async()=>{const snapshot=current.current;const r=await api('/validate','POST',{data:snapshot});if(current.current===snapshot)setValidation(r);return r;},[]);
 // A streamed reply can finish before React has rendered the new selection.
 const revealAiMember=useRef(false);
 useLayoutEffect(()=>{
  if(!revealAiMember.current)return;
  revealAiMember.current=false;
  document.querySelector('.fgo-member-card.selected')?.scrollIntoView({block:'nearest',inline:'nearest'});
 },[data]);
 // Only a completed reply or an explicit lineup confirmation can create an undo entry.
 const applyAiPlan=(plan:Plan,before:Json,confirmed:boolean):PlanOutcome=>{
  if(current.current!==before||saving.current)return 'stale';
  const result=previewPlan(before,plan,catalog);
  const target=planTarget(before,result.draft,catalog);
  if(target.confirm&&!confirmed)return 'confirm';
  if(!confirmed&&(result.failed.length||plan.unresolved.length||plan.workshop?.failed.length))return 'incomplete';
  if(!result.changed)return 'unchanged';
  apply(result.draft);
  if(current.current===before)return 'incomplete';
  const firstTurn=plan.turns.reduce((first,item)=>Math.min(first,item.turn),Infinity);
  if(firstTurn<=turnsOf(current.current,catalog).length){setTurn(firstTurn-1);setExtra(null);setAction(0);}
  if(confirmed)setAiOpen(false);
  if(confirmed||target.slot!==null||plan.mysticCodeId!==null){
   setTab('team');
   if(target.slot!==null)setSlot(target.slot);
   revealAiMember.current=true;
  }else setTab('turns');
  void validate().catch(cause=>setError((cause as Error).message));
  return confirmed?'applied':'updated';
 };
 const findSaveTarget=useCallback(async(name:string):Promise<BattleSource|null>=>{
  const listing=await api('/battles');const records=listing.battles??[];publishBattles(listing);
  const existing=records.find((item:Json)=>typeof item.name==='string'&&sameBattleFileName(item.name,name));
  try{
   const record=await api(`/battles/${encodeURIComponent(existing?.name??name)}`),target=battleSourceRecord(record);
   if(!target)throw new Error('无法确认同名文件的信息，请刷新方案库后重试。');
   return target;
  }catch(e){if(e instanceof ApiError&&e.status===404)return null;throw e;}
 },[publishBattles]);
 const requestSave=useCallback(async(forceAs=false)=>{
  if(saving.current)return;
  // Ctrl+S must commit a valid focused field just like clicking Save does.
  if(document.activeElement instanceof HTMLElement)document.activeElement.blur();
  if(strategyFormError){setError(`全局高级策略尚有未提交的无效输入：${strategyFormError}`);setTab('turns');document.getElementById('global-advanced-strategy')?.setAttribute('open','');return;}
  if(status!=='ready'){setError('服务尚未连接，请点击重新连接。当前内容可以下载为 JSON。');return;}
  saving.current=true;setBusy(true);setError('');const snapshot=current.current;
  try{
   const report=await validate();
   if(current.current!==snapshot)throw new Error('检查期间方案已更改，请重新点击保存。');
   if(!report.valid){setTab('check');setNotice('请先处理阻断问题；草稿和保真下载仍然可用。');return;}
   let suggested=source?.name??preferredFileName;
   let prepared:PreparedBattleSave|null=null;
   if(!forceAs&&suggested){
    prepared=await prepareBattleSave(suggested,snapshot,source,findSaveTarget);
    suggested=prepared.name;
   }else{
    const listing=await api('/battles'),records=listing.battles??[];publishBattles(listing);
    const names=records.map((item:Json)=>item.name).filter((name:unknown):name is string=>typeof name==='string');
    suggested=suggested?availableBattleFileName(suggested,names,()=>uid().slice(0,6)):suggestBattleFileName(snapshot,catalog,namingSource,names,()=>uid().slice(0,6));
   }
   if(current.current!==snapshot)throw new Error('检查期间方案已更改，请重新点击保存。');
   setFileName(suggested!);setPendingSave(prepared?.target?prepared:null);setModal('save');
  }catch(e){setError((e as Error).message);}finally{saving.current=false;setBusy(false);}
 },[source,preferredFileName,status,validate,catalog,namingSource,strategyFormError,findSaveTarget,publishBattles]);
 const commitSave=async(prepared:PreparedBattleSave)=>{
  if(!preparedSaveMatches(prepared,current.current)){setPendingSave(null);throw new Error('确认期间方案已更改，请重新点击保存，检查当前内容后再确认。');}
  const request=battleSaveRequest(prepared),r=await api(request.path,request.method,request.body);
  setSource({name:r.name,hash:r.hash,path:r.path});setPreferredFileName(r.name);setNewTeamFirstSupport(false);setSaved(encode(prepared.data));setValidation(r.validation??validation);setPendingSave(null);setModal(null);setNotice(`正式文件已保存：${r.path}`);void plans.refreshAfterSave();
 };
 const save=async(confirmReplacement=false)=>{
  if(saving.current)return;
  saving.current=true;setBusy(true);setError('');const snapshot=current.current;
  try{
   if(confirmReplacement){
    if(!pendingSave?.target)throw new Error('替换确认已失效，请重新点击保存。');
    await commitSave(pendingSave);
   }else{
    const prepared=await prepareBattleSave(fileName,snapshot,source,findSaveTarget);
    if(current.current!==snapshot)throw new Error('检查期间方案已更改，请重新点击保存。');
    setFileName(prepared.name);
    if(prepared.target)setPendingSave(prepared);else await commitSave(prepared);
   }
  }catch(e){if(e instanceof ApiError&&e.status===409)setError(`文件已被其他窗口修改，或同名文件已存在。当前编辑内容已保留。请取消后重新打开文件，或更换文件名另存。${e.message}`);else setError((e as Error).message);}finally{saving.current=false;setBusy(false);}
 };
 useEffect(()=>{const key=(e:KeyboardEvent)=>{if(!(e.ctrlKey||e.metaKey))return;if(e.key.toLowerCase()==='s'){e.preventDefault();if(!modal&&!selector)void requestSave(e.shiftKey);}if(!modal&&!selector&&e.key.toLowerCase()==='z'&&!['INPUT','TEXTAREA','SELECT'].includes((e.target as HTMLElement)?.tagName)){e.preventDefault();if(e.shiftKey)redo();else undo();}if(!modal&&!selector&&e.key.toLowerCase()==='y'&&!['INPUT','TEXTAREA','SELECT'].includes((e.target as HTMLElement)?.tagName)){e.preventDefault();redo();}};window.addEventListener('keydown',key);return()=>window.removeEventListener('keydown',key);},[requestSave,undo,redo,modal,selector]);
 useEffect(()=>{if(!notice)return;const timer=setTimeout(()=>setNotice(''),7000);return()=>clearTimeout(timer);},[notice]);
 const editMember=(mutator:(m:Json)=>void)=>apply(d=>{const m=members(d)[slot];if(m){mutator(m);setMember(d,slot,m);}});
 const clearMemberEquip=(index:number,key:string)=>{partyDrag.cancel();apply(d=>{const member=members(d)[index];if(member){clearEquipRequirement(member,key);setMember(d,index,member);}});};
 const clearMemberRequirement=(index:number)=>{if(!members(current.current)[index])return;partyDrag.cancel();equipDrag.cancel();apply(d=>setMember(d,index,null));setNotice(`已清空槽位 ${index+1}。${(current.current.actions??[]).length?'请在回合页核对已有战斗动作。':'可按 Ctrl+Z 撤销。'}`);};
 const selectTurn=({parent,extra}:TurnPosition)=>{setTurn(parent);setExtra(extra);setAction(null);};
 const editList=(operation:TurnEdit)=>{
  const previous=current.current;
  let target:TurnPosition|null=null;
  apply(d=>{
   const list=clone(turnsOf(d,catalog));
   target=editTurnList(list,operation);
   if(target)writeTurns(d,list,catalog);
  });
  if(target&&current.current!==previous)selectTurn(target);
 };
 const applyToTurn=(mutate:(d:Json)=>void)=>apply(d=>{
  if(extraIndex===null)mutate(d);
  else editExtraTurn(d,parentIndex,extraIndex,catalog,mutate);
 });
 const changeTurns=(fn:(t:Turn[],d:Json)=>void)=>applyToTurn(d=>{const t=clone(turnsOf(d,catalog));fn(t,d);writeTurns(d,t,catalog);});
 const editQueuedCards=(index:number,editCards:(attack:Json)=>void)=>{
  changeTurns(t=>{
   const attack=t[activeTurnIndex]?.entries[index]?.raw;
   if(attack?.type!=='attack')throw new Error('这个出卡组已更改，请重新选择。');
   editCards(attack);
  });
  setAction(null);
 };
 const editEntry=(fn:(entry:Entry,d:Json)=>void)=>applyToTurn(d=>{
  const t=clone(turnsOf(d,catalog)),active=t[activeTurnIndex],stored=active?.entries[activeActionIndex];
  const entry=stored??clone(selectedEntry),wasSwap=isSwap(d,entry.raw);
  fn(entry,d);
  if(!wasSwap&&isSwap(d,entry.raw)){entry.replacement=[0,0];entry.paired=true;}
  else if(wasSwap&&!isSwap(d,entry.raw)){delete entry.replacement;delete entry.paired;}
  if(!stored){
   if(encode(entry.raw)===encode(selectedEntry.raw))return;
   if(active)active.entries.push(entry);
   else t.push({entries:[entry]});
  }
  writeTurns(d,t,catalog);
 });
 const appendStageEntry=(entry:Entry):StageCommit|null=>{const previous=current.current;try{let at=0;applyToTurn(d=>{at=appendSkillEntry(d,activeTurnIndex,entry,catalog);});setAction(at);return previous===current.current?null:{previous,next:current.current,turnIndex:activeTurnIndex};}catch(e){setError((e as Error).message);return null;}};
 const appendStageNP=(svt:number):StageCommit|null=>{const previous=current.current;try{applyToTurn(d=>appendNPEntry(d,activeTurnIndex,svt,catalog));setAction(null);return previous===current.current?null:{previous,next:current.current,turnIndex:activeTurnIndex};}catch(e){setError((e as Error).message);return null;}};
 const inspectAction=(index:number)=>{setAction(editableEntries[index]?.raw?.type==='attack'?null:index);requestAnimationFrame(()=>{const el=document.getElementById('battle-action-inspector') as HTMLDetailsElement|null;if(el){el.open=true;el.scrollIntoView({behavior:'smooth',block:'start'});}});};
 const selectCatalogItem=(item:Servant|Equip|Mystic,form?:ServantForm)=>{if(!selector)return;const s=selector;try{apply(d=>{if(s.type==='servant'&&s.purpose==='preferred-attacker'){patchAdvancedStrategy(d,{preferredAttacker:String(item.id)});}else if(s.type==='servant'&&s.purpose==='opening-hand'){patchAdvancedStrategy(d,{openingHand:{servantId:String(item.id)}});}else if(s.type==='servant'){const old=members(d)[s.slot??0];const next=replaceServant(old,item.id,catalog,newTeamMemberDefaults(d,s.slot??0,newTeamFirstSupport,cap.defaults?.servant??newServantDefaults()));if(form){setServantForm(next,item as Servant,form.key);if(old&&(d.actions??[]).length)setNotice(`已切换为${form.label}。请在“回合逻辑”中核对已有技能目标与宝具安排。`);}setMember(d,s.slot??0,next);if(old&&(servantFor(catalog,old.svtId)?.id??old.svtId)!==item.id)setNotice('已更换从者：等级与礼装保留，原从者的灵基、技能及宝具变体已重置。');}else if(s.type==='equip'){if((s.candidate??0)===0)setMemberEquipRequirement(d,s.slot??0,s.equip??'equip1',item.id,newTeamFirstSupport,s.createSupport);else{const member=members(d)[s.slot??0];if(!member)throw new Error('请先选择从者或助战。');setEquipCandidate(member,s.equip??'equip1',s.candidate!,item.id);}}else{d.team??={};d.team.mysticCode={...d.team.mysticCode,mysticCodeId:item.id};if(allPlanActions(d).some((a:any)=>a?.type==='skill'&&a.svt==null))setNotice('御主服已更换。已有御主技能与换人索引完整保留，请逐项检查技能含义及换人步骤。');}});setSelector(null);}catch(error){setError((error as Error).message);}};
 const importFile=async(file:File)=>{try{const text=await file.text();const parsed=JSON.parse(text);if(!parsed||typeof parsed!=='object'||Array.isArray(parsed))throw new Error('文件顶层需要是 Chaldea 分享对象。');if(!await installImported(parsed,null,text,'local',false,file.name))return;setNotice('JSON 已导入草稿；原文件尚未覆盖。');}catch(e){setError(`导入失败：${(e as Error).message}`);} };
 const copyText=async(text:string)=>{try{await navigator.clipboard.writeText(text);setNotice('已复制到剪贴板');}catch{setError('浏览器未允许复制。请选中文本后按 Ctrl+C。');}};
 const locate=(issue:Json)=>{if(issue.code==='party_cost_over_limit'){setModal('cost');return;}setModal(null);if(String(issue.path).startsWith('maaAdvancedStrategy')){setTab('turns');requestAnimationFrame(()=>{const panel=document.getElementById('global-advanced-strategy');panel?.setAttribute('open','');panel?.scrollIntoView({block:'center',behavior:'smooth'});});return;}const child=locateExtraTurn(turns,String(issue.path));if(child){selectTurn(child);setAction(child.action);setTab('turns');return;}if(issue.slot!=null){setSlot(Number(issue.slot));setTab('team');return;}if(issue.actionIndex!=null){let offset=0;for(let i=0;i<turns.length;i++){if(issue.actionIndex<offset+turns[i].entries.length){selectTurn({parent:i,extra:null});setAction(issue.actionIndex-offset);setTab('turns');return;}offset+=turns[i].entries.length;}}const m=String(issue.path).match(/(?:onFieldSvts|backupSvts)\[?(\d)/);if(m){setSlot(Number(m[1])+(String(issue.path).includes('backup')?3:0));setTab('team');}else if(issue.path==='team'||String(issue.path).startsWith('team.'))setTab('team');else{setRaw(JSON.stringify(data,null,2));setModal('json');}};
 const planActions=allPlanActions(data);
 const safeRemap=planActions.every((a:any)=>['skill','attack'].includes(a?.type)&&!isSwap(data,a))&&slot<3&&swapTarget<3;
 const actionSlot=actionSlotLayout(data).partySlots.indexOf(slot);
 const usedActions=actionSlot<0?[]:planActions.filter((a:any)=>a?.svt===actionSlot||(Array.isArray(a?.attacks)&&a.attacks.some((c:any)=>c?.svt===actionSlot)));

 const waitingForDetails=partial&&(selector?.type==='equip'||modal==='share-export');
 const detailNotice=partial&&<div className="modal-content">
  {catalogRefreshError?<div role="alert">{catalogRefreshError} {status==='ready'&&<button className="button" onClick={()=>void refreshCatalog()}>刷新礼装列表</button>}</div>
    :<p role="status">正在读取礼装效果和助战识别资料…</p>}
 </div>;
 return <div className="app-shell">
  <header className="topbar"><button className="brand" onClick={()=>setModal('library')} aria-label="打开方案库"><span className="brand-mark"><Swords size={24}/></span><span>MaaFGO <strong>战斗工坊</strong><small>PARTY & BATTLE EDITOR</small></span></button><div className="document-heading"><div className="document-title"><span className="purple-dot"/><input aria-label="方案名称" value={data.team?.name??''} placeholder="未命名方案" onChange={e=>apply(d=>{d.team??={};d.team.name=e.target.value;})}/>{dirty&&<Chip className="amber">未保存</Chip>}</div><span className="document-subtitle">{source?.name??preferredFileName??'新建方案 · 尚未保存到 Battle'}<i>·</i>{draftStatus}</span></div><div className="top-actions"><button className="icon" onClick={undo} disabled={!history.length} title="撤销 Ctrl+Z" aria-label="撤销"><Undo2 size={18}/></button><button className="icon" onClick={redo} disabled={!future.length} title="重做 Ctrl+Shift+Z" aria-label="重做"><Redo2 size={18}/></button><span className="divider"/><button className="icon" onClick={()=>setTheme(theme==='dark'?'light':'dark')} title="切换浅色 / 深色" aria-label="切换主题">{theme==='dark'?<Sun size={18}/>:<Moon size={18}/>}</button><button className="button subtle" aria-label="导入" onClick={()=>setModal('import')}><Upload size={16}/><span>导入</span></button><button className="button primary" disabled={busy||status!=='ready'} onClick={()=>void requestSave()}><Save size={16}/>保存方案</button></div></header>
  <nav className="main-nav" aria-label="编辑页面"><div className="nav-tabs"><button className={tab==='team'?'active':''} onClick={()=>setTab('team')}><Users size={18}/>编队配置<span>01</span></button><button className={tab==='turns'?'active':''} onClick={()=>setTab('turns')}><Layers size={18}/>回合逻辑<span>02</span></button><button className={tab==='check'?'active':''} onClick={()=>{setTab('check');void validate().catch(e=>setError(e.message));}}><CheckCheck size={18}/>检查与保存<span>03</span></button></div><div className="common-teams-nav">{cap.features?.aiTeam===true&&<button className="text-button" aria-pressed={aiOpen} onClick={()=>setAiOpen(value=>!value)}><Sparkles size={16}/>AI 组队</button>}<button className="text-button" disabled={status!=='ready'||busy} onClick={()=>setModal('common-teams')}><Users size={16}/>常用队伍</button><button className="text-button" onClick={()=>setModal('library')}><FolderOpen size={16}/>方案库 <span className="count">{plans.listing?battles.length:cap.libraryCounts?.battles??'…'}</span></button></div></nav>
  {status!=='ready'&&<div className="connection-banner" role="status"><AlertTriangle size={17}/>{status==='loading'?'正在连接本地编辑服务…':'本地服务连接中断。当前页面内容保留，可在服务恢复后重试。'}<button disabled={status==='loading'} onClick={()=>void connect()}>重新连接</button></div>}
  {error&&<div className={modal||selector?"error-banner floating-error":"error-banner"} role="alert"><AlertTriangle size={18}/><span>{error}</span><button className="icon" aria-label="关闭错误提示" onClick={()=>setError('')}><X size={16}/></button></div>}
  <main>
   {tab==='team'&&<div className="team-layout"><section className="team-main"><div className="section-heading"><div><span className="eyebrow">PARTY COMPOSITION</span><h1>编队配置 <span>让每个位置，各司其职</span></h1></div><button className="button" onClick={()=>{setSwapTarget((slot+1)%6);setModal('swap');}}><ArrowLeftRight size={16}/>交换 / 移动槽位</button></div>
    <div className="fgo-party-scroller"><div className="fgo-party-board"><div className="fgo-party-groups"><div><strong>前排成员</strong><span>STARTING MEMBERS</span></div><div><strong>候补成员</strong><span>SUB MEMBERS</span></div></div><div className="fgo-party-grid">{roster.map((m,index)=><PartyCard key={index} member={m} servant={servantFor(catalog,m?.svtId,m)} catalog={catalog} index={index} defaultSupport={index===defaultSupportSlot} selected={slot===index} dragging={draggedSlot===index} dropTarget={dropSlot===index&&draggedSlot!==index} equipDrag={equipDrag} onSelect={()=>{setSlot(index);requestAnimationFrame(()=>document.getElementById('member-details')?.scrollIntoView({behavior:'smooth',block:'start'}));}} onChoose={()=>{setSlot(index);setSelector({type:'servant',slot:index});}} onEquip={key=>{setSlot(index);setSelector({type:'equip',slot:index,equip:key});}} onClearEquip={key=>clearMemberEquip(index,key)} onClearMember={()=>clearMemberRequirement(index)} onBondEffectChange={value=>apply(d=>{const member=members(d)[index];if(member)setGrandBondEffect(member,value);})} {...partyDrag.bindCard(index)}/>)}</div></div></div>
    <div className="party-interaction-hint"><GripVertical size={15}/><span>拖动从者交换整位成员与礼装 · 拖动礼装仅调整该礼装 · 点击头像更换从者 · 点击礼装选择</span></div>
    <div className="party-footer-tools"><div className="mystic-panel"><div className="mystic-heading"><Shirt size={20}/><div><strong>御主礼装</strong><span>MASTER EQUIPMENT</span></div></div><Avatar item={catalog.mysticCodes.find(m=>m.id===data.team?.mysticCode?.mysticCodeId)}/><div className="mystic-name"><b>{catalog.mysticCodes.find(m=>m.id===data.team?.mysticCode?.mysticCodeId)?.name??(data.team?.mysticCode?.mysticCodeId?`御主礼装 #${data.team.mysticCode.mysticCodeId}`:'尚未选择御主礼装')}</b><small>{canChange(data)?'支持换人 · 可配置前排与候补交换':'请确保游戏内实际穿戴相同礼装'}</small></div><NumberField label="礼装等级" value={data.team?.mysticCode?.level} min={1} max={10} onChange={v=>apply(d=>{d.team??={};d.team.mysticCode??={};updateValue(d.team.mysticCode,'level',v);})}/><button className="button mystic-change" aria-label="更换御主礼装" onClick={()=>setSelector({type:'mystic'})}><Settings2 size={15}/>更换</button></div><div className="party-footer-actions"><button className="button bond-open-button" disabled={status!=='ready'||busy} onClick={()=>{partyDrag.cancel();setModal('bond');}}><Heart size={19}/>自动羁绊最大化</button><PartyCostDisplay summary={costSummary} limit={costLimit} loading={status==='loading'} onClick={()=>{partyDrag.cancel();equipDrag.cancel();setModal('cost');}}/></div></div><Hint>编队属性是配置记录与筛选条件。等级、技能和宝具不会因此在游戏内自动提升；助战未填写的属性保持“不限制”。</Hint>
   </section><aside className="detail-panel member-detail-panel" id="member-details"><div className="panel-heading"><div><span className="eyebrow">MEMBER DETAILS</span><h2>槽位 {String(slot+1).padStart(2,'0')} <span>{slot<3?'前排':'候补'}</span></h2></div>{selectedMember&&<button className="icon danger" aria-label="清空当前槽位" onClick={()=>clearMemberRequirement(slot)}><Trash2 size={17}/></button>}</div>{selectedMember?<><div className="selected-servant"><Avatar item={servantFor(catalog,selectedMember.svtId,selectedMember)}/><div><h3>{memberLabel(selectedMember,catalog)}</h3><span>{selectedHasIdentity?`${servantFor(catalog,selectedMember.svtId,selectedMember)?.className??'从者'} · ID ${selectedMember.svtId}`:selectedHasStarMap?'不要求从者身份':'不要求从者身份，按礼装筛选'}</span></div><button className="text-button" onClick={()=>setSelector({type:'servant',slot})}>{selectedHasIdentity?'更换':'选择从者'}</button></div><div className="detail-scroll">
     {selectedHasIdentity&&isSupportMember(selectedMember)&&<div className="field-row">
      {selectedMember.supportType==='friend'&&<button className="button" onClick={()=>{editMember(clearSupportServantRequirement);setNotice('已清除助战从者要求。已有战斗动作请在检查页核对。');}}>清除从者要求</button>}
      <label className="field"><span>职介筛选</span>
       <select aria-label="职介筛选" value={validClassFilter?classFilter:''} onChange={e=>editMember(m=>updateValue(m,'supportClassFilter',e.target.value==='all'?'all':undefined))}>
        {!validClassFilter&&<option disabled value="">请重新选择</option>}
        <option value="def">默认</option><option value="all">ALL</option>
       </select>
       {validClassFilter&&<small>{classFilter==='all'?'只在 ALL 栏查找':'按从者所属职介查找'}</small>}
      </label>
     </div>}
     {selectedUnspecifiedSupport&&<Hint>补选从者后可编排该位置的技能、宝具与指定面卡。</Hint>}<div className="field-row">{selectedHasIdentity&&servantFor(catalog,selectedMember.svtId)?.forms?.length&&<div className="member-form-control"><span>{servantFor(catalog,selectedMember.svtId,selectedMember)?.formLabel??'形态待确认'}</span><button className="button" onClick={()=>setSelector({type:'servant',slot,formFor:selectedMember.svtId})}>{selectedMember.svtId===800100?'切换马修形态':'切换形态'}</button></div>}
     <label className="field"><span>成员类型</span><select value={selectedMember.supportType??''} onChange={e=>editMember(m=>setMemberSupportType(m,e.target.value))}><option value="" disabled={!selectedHasIdentity}>未指定</option><option value="none" disabled={!selectedHasIdentity}>自有从者</option><option value="friend">好友助战</option><option value="npc" disabled={!selectedHasIdentity}>NPC 助战</option>{selectedMember.supportType==='fixed'&&<option value="fixed">旧格式 fixed（保留）</option>}</select></label>{selectedHasIdentity&&<NumberField label={selectedMember.supportType==='friend'?'要求等级':'等级'} value={selectedMember.lv} min={1} max={120} onChange={v=>editMember(m=>updateValue(m,'lv',v))}/>}</div>
     {selectedMember.supportType==='friend'&&<SupportStarMapFields values={selectedMember} onChange={(key,value)=>editMember(m=>updateValue(m,key,value))}/>}
     {selectedMember.supportType==='fixed'&&<Hint>fixed 为历史表示，当前原样保留；新建建议使用 none / friend / npc。</Hint>}{selectedHasIdentity&&<><div className="field-row"><NumberField label="宝具等级" value={selectedMember.tdLv} min={1} max={5} onChange={v=>editMember(m=>updateValue(m,'tdLv',v))}/>{!servantFor(catalog,selectedMember.svtId)?.forms?.length&&<NumberField label="灵基阶段" value={selectedMember.limitCount} max={4} onChange={v=>editMember(m=>updateValue(m,'limitCount',v))}/>}</div><div className="subsection-title">主动技能等级 <small>新选默认 10；未填或 0 不限制</small><button className="text-button" title="主动默认 10/10/10，追加默认 0/0/0/0/0；仅补空项，保留已有等级" onClick={()=>editMember(fillMissingTaskSkillDefaults)}>补齐技能默认值</button></div><div className="triple-fields">{[0,1,2].map(i=><NumberField key={i} label={`技能 ${i+1}`} icon={<SkillIcon skill={skillAt(selectedMember,servantFor(catalog,selectedMember.svtId,selectedMember),i)} index={i}/>} value={selectedMember.skillLvs?.[i]} max={10} onChange={v=>editMember(m=>{m.skillLvs??=[];if(v===undefined){if(i===m.skillLvs.length-1)m.skillLvs.pop();else m.skillLvs[i]=0;}else {while(m.skillLvs.length<=i)m.skillLvs.push(0);m.skillLvs[i]=v;}})}/>)}</div><div className="subsection-title">追加技能 <small>新选五项 0；导入长度保留，0 不限制</small><button className="text-button" onClick={()=>editMember(m=>{m.appendLvs??=[];if(m.appendLvs.length<5)m.appendLvs.push(0);})} disabled={(selectedMember.appendLvs?.length??0)>=5}>添加一项</button></div><div className="append-fields">{Array.from({length:Math.max(3,selectedMember.appendLvs?.length??0)},(_,i)=><NumberField key={i} label={`追加 ${i+1}`} icon={<SkillIcon skill={appendSkillAt(servantFor(catalog,selectedMember.svtId,selectedMember),i)} index={i} append/>} value={selectedMember.appendLvs?.[i]} max={10} onChange={v=>editMember(m=>{m.appendLvs??=[];if(v===undefined){if(i===m.appendLvs.length-1)m.appendLvs.pop();else m.appendLvs[i]=0;}else {while(m.appendLvs.length<=i)m.appendLvs.push(0);m.appendLvs[i]=v;}})}/>)}</div></>}<label className="check-field"><input type="checkbox" checked={!!selectedMember.grandSvt} onChange={e=>editMember(m=>m.grandSvt=e.target.checked)}/><span>冠位从者</span><Chip>GRAND</Chip></label>
     <EquipCandidateEditor member={selectedMember} catalog={catalog} onChoose={(key,candidate)=>setSelector({type:'equip',slot,equip:key,candidate})} onClear={key=>clearMemberEquip(slot,key)} onRemove={(key,index)=>{partyDrag.cancel();equipDrag.cancel();editMember(m=>removeEquipCandidate(m,key,index));}} onUpdate={(key,index,changes)=>editMember(m=>updateEquipCandidate(m,key,index,changes))} onBondEffectChange={value=>editMember(m=>setGrandBondEffect(m,value))} onError={setError}/>
     {selectedMember.grandSvt&&<Hint>冠位羁绊礼装只需设置效果；助战按效果筛选。当前自动编队仍跳过冠位从者的礼装修改。</Hint>}
     {selectedHasIdentity&&<details className="advanced"><summary>变体与原始属性</summary><div className="field-row"><NumberField label="宝具 ID" value={selectedMember.tdId} onChange={v=>editMember(m=>updateValue(m,'tdId',v))}/><NumberField label="变身参数" value={selectedMember.transformVal} onChange={v=>editMember(m=>updateValue(m,'transformVal',v))}/></div><label className="field"><span>技能 ID（JSON 数组）</span><input key={`${slot}-${selectedMember.svtId}-${encode(selectedMember.skillIds)}-skillIds`} defaultValue={selectedMember.skillIds?JSON.stringify(selectedMember.skillIds):''} placeholder="未指定" onBlur={e=>{if(!e.target.value){if(selectedMember.skillIds!==undefined)editMember(m=>delete m.skillIds);return;}try{const value=JSON.parse(e.target.value);if(!Array.isArray(value))throw new Error('需要数组');if(encode(value)!==encode(selectedMember.skillIds))editMember(m=>m.skillIds=value);}catch{setError('技能 ID 必须是 JSON 数组。');}}}/></label><small>其余未识别属性保持原样，可在原始 JSON 中查看或编辑。</small></details>}
    </div></>:<div className="detail-empty"><Users size={36}/><h3>为这个位置选择从者</h3><p>可选择指定从者，也可按礼装或星图等级筛选好友助战。</p><button className="button" disabled={roster.some(isSupportMember)} onClick={()=>setSelector({type:'equip',slot,equip:'equip1',createSupport:true})}>设为助战（仅要求礼装）</button><button className="button" disabled={roster.some(isSupportMember)} onClick={()=>setModal('star-map-support')}>设为助战（按星图筛选）</button><button className="button primary" onClick={()=>setSelector({type:'servant',slot})}><Plus size={16}/>选择从者</button></div>}</aside></div>}

   {tab==='turns'&&<div className="battle-layout"><TurnSidebar turns={turns} active={{parent:parentIndex,extra:extraIndex}} onSelect={selectTurn} onEdit={editList}/>
    <section className="timeline-main fgo-battle-main">
     <div className="section-heading turn-heading"><div>
      <span className="eyebrow">BATTLE COMMAND</span>
      <div className="turn-heading-row">
       <h1>第 {parentIndex+1} 回合{extraIndex===null?<span>从技能到出卡，按序安排</span>:` · 额外回合 ${extraIndex+1}`}</h1>
       {selectedTurn?<AddExtraTurnButton afterExtra={extraIndex!==null} onAdd={()=>editList({kind:'addExtra',at:{parent:parentIndex,extra:extraIndex}})}/>
        :<button className="button" onClick={()=>editList({kind:'add'})}><Plus size={16}/>创建回合</button>}
      </div>
     </div></div>
     <Hint>{!selectedTurn?'可直接安排普通卡、宝具或技能。未配置回合时使用通用自动战斗。':selectedEmptyTurn?'本回合只出普通指令卡，不释放技能或宝具。':'本回合仅执行已安排的技能与宝具，其余位置用普通卡补齐。'}
      {extras.length>0?'未换轮时依次执行额外回合，用完后只出普通卡。换轮后跳过剩余额外回合。':'已配置的回合执行完毕后恢复通用自动战斗。'}</Hint>
     <BattleStage data={activeData} snapshot={data} phaseLabel={extraIndex===null?undefined:`TURN ${parentIndex+1}.${extraIndex+1}`} catalog={catalog} turnIndex={activeTurnIndex} npCardPreview={cap.npCardPreview} cardPreviewRegion={cardPreviewRegion} onCardPreviewRegion={setCardPreviewRegion} onAppend={appendStageEntry} onNP={appendStageNP} onMystic={()=>setSelector({type:'mystic'})} onLevel={level=>apply(d=>{d.team??={};d.team.mysticCode??={};updateValue(d.team.mysticCode,'level',level);})} onError={setError}/>
     <ActionQueue data={activeData} catalog={catalog} npCardPreview={cap.npCardPreview} cardPreviewRegion={cardPreviewRegion}
      entries={editableEntries} selected={activeActionIndex} onSelect={inspectAction}
      onRemoveCard={(entryIndex,cardIndex)=>editQueuedCards(entryIndex,attack=>removeAttackCard(attack,cardIndex))}
      onSwapCards={(entryIndex,from,to)=>editQueuedCards(entryIndex,attack=>swapAttackCardPositions(attack,from,to))}
      onMove={(from,to)=>{changeTurns(ts=>ts[activeTurnIndex].entries=move(ts[activeTurnIndex].entries,from,to));setAction(to);}}
      onDelete={index=>{changeTurns(ts=>ts[activeTurnIndex].entries.splice(index,1));setAction(index>0?index-1:null);}}
      onCopy={index=>{changeTurns(ts=>ts[activeTurnIndex].entries.splice(index+1,0,clone(ts[activeTurnIndex].entries[index])));setAction(index+1);}}/>
     {selectedTurn&&pendingAttack&&<button className="button full" onClick={()=>changeTurns(ts=>ts[activeTurnIndex].entries.push(pendingAttack))}><Swords size={16}/>添加攻击组 / 结束回合</button>}
    </section><aside className="detail-panel action-detail battle-advanced-panel">
     <details open key={`action-${draft.current.id}`} className="battle-action-inspector" id="battle-action-inspector">
      <summary><Settings2 size={18}/><span>动作属性与高级出卡</span><small>{actionTitle(selectedEntry,activeData,catalog)}</small></summary>
      <ActionEditor scope={`${parentIndex}:${extraIndex}`} entry={selectedEntry} turnIndex={activeTurnIndex} data={activeData} catalog={catalog} npCardPreview={cap.npCardPreview} cardPreviewRegion={cardPreviewRegion} edit={editEntry} error={setError}/>
     </details>
     <AdvancedStrategy key={draft.current.id} data={data} catalog={catalog} onChooseServant={()=>setSelector({type:'servant',purpose:'preferred-attacker'})} onChooseOpeningServant={()=>setSelector({type:'servant',purpose:'opening-hand'})} onChange={patch=>apply(d=>patchAdvancedStrategy(d,patch))} onError={setError} onValidityChange={setStrategyFormError}/>
    </aside></div>}


   {tab==='check'&&<div className="check-layout"><section><div className="section-heading"><div><span className="eyebrow">REVIEW & SAVE</span><h1>检查与保存<span>将想法变成可调用的方案</span></h1></div><button className="button" onClick={()=>void validate().catch(e=>setError(e.message))}><RefreshCw size={16}/>重新检查</button></div><div className={`validation-hero ${validation?.valid?'success':''}`}><div className="validation-icon">{validation?.valid?<CheckCircle2 size={29}/>:<AlertTriangle size={29}/>}</div><div><h2>{!validation?'等待检查':validation.valid?'方案通过当前执行能力检查':'方案仍有需要处理的问题'}</h2><p>{validation?.valid?'结构与支持范围检查通过；实战技能、NP 与识别状态仍以游戏为准。':'请处理下方阻断问题。当前内容可继续保存草稿或下载保真副本。'}</p></div><span>{validation?.issues?.filter((i:any)=>i.severity==='error').length??0}<small>阻断问题</small></span></div><div className="issues-panel"><div className="subsection-title">问题与能力提示 <Chip>{reviewIssues.length}</Chip></div>{reviewIssues.length?reviewIssues.map((issue:Json,i:number)=><button className={`issue-row ${issue.severity}`} data-issue-code={issue.code} key={i} onClick={()=>locate(issue)}><AlertTriangle size={17}/><div><strong>{issue.message}</strong><code>{issue.path||issue.code}</code></div><span>定位 →</span></button>):<div className="empty-issues"><CheckCheck size={21}/>{validation?'没有发现结构与支持范围问题。':'点击重新检查获取能力报告。'}</div>}</div><BattleSummary data={data} catalog={catalog} cardPreviewRegion={cardPreviewRegion} npCardPreview={cap.npCardPreview}/></section><aside className="save-panel"><span className="eyebrow">BATTLE FILE</span><h2>保存到本地</h2><p>保存后，在 MXU 的“Chaldea 队伍导入”中填写文件名。</p><label className="field"><span>当前文件</span><div className="file-display">{source?.name??'尚未正式保存'}</div></label><label className="field"><span>实际保存目录</span><div className="path-display">{cap.battleDirectory??'等待服务连接'}</div></label><div className="save-status"><span className={`status-dot ${dirty?'amber':''}`}/>{!source?'尚未创建正式文件':dirty?'正式文件尚未保存当前修改':'正式文件已保存'}</div><button className="button primary full" disabled={busy||status!=='ready'} onClick={()=>void requestSave()}><Save size={17}/>保存方案</button><button className="button full" onClick={()=>void requestSave(true)} disabled={busy||status!=='ready'}><Copy size={16}/>另存为新文件</button><button className="button full" disabled={!source} onClick={()=>void copyText(source?.name??'')}><Clipboard size={16}/>复制文件名</button><div className="panel-divider"/><button className="button full" disabled={busy||status!=='ready'} onClick={()=>setModal('share-export')}><ImageIcon size={16}/>导出一图流</button><small className="muted">编队与逐回合行动，可用图片重新导入。</small><DownloadButton data={data} name={source?.name??titleOf(data)}/><button className="button full" onClick={()=>{setRaw(JSON.stringify(data,null,2));setModal('json');}}><FileJson size={16}/>查看 / 编辑原始 JSON</button>{rawOriginal&&<DownloadButton data={data} name={`原文_${titleOf(data)}`} raw={rawOriginal}/>}<Hint>下载保真副本允许保留未支持字段与动作；保存到 Battle 目录需通过当前能力检查。</Hint><button className="text-button" onClick={()=>setModal('drafts')}><BookOpen size={15}/>恢复历史编辑草稿</button></aside></div>}
  </main>
  {cap.features?.aiTeam===true&&<AiTeamPanel open={aiOpen} onClose={()=>setAiOpen(false)} catalog={catalog} data={data} costLimit={costLimit} disabled={status!=='ready'||busy} onOpen={openAiTeam} onApplyPlan={applyAiPlan}/>}
  <footer className="app-footer"><span><span className={`status-dot ${status!=='ready'?'amber':''}`}/>{status==='ready'?'本地服务已连接':'服务未就绪'}<i>·</i>{cap.mode==='mxu'?'MXU 托管模式':cap.mode==='standalone'?'独立运行模式':cap.mode??'本地编辑'}</span><span className="footer-path" title={cap.projectRoot}>{cap.projectRoot??'所有编辑数据保存在当前 MaaFGO 实例'}</span><button className="text-button" onClick={async()=>{if(!window.confirm('停止本地编辑服务？当前已接收的草稿会先保存。重新打开请运行 CMD 或 Maa 启动任务。'))return;const synced=await flushDraft();if(!synced&&dirty){setError('草稿未保存成功，服务保持运行。请先重试或下载保真 JSON。');return;}try{await api('/shutdown','POST',{});setStatus('offline');setNotice('本地服务已停止。');}catch(e){setError((e as Error).message);}}}><Power size={13}/>停止服务</button></footer>
  {notice&&<div className="toast" role="status"><CheckCircle2 size={18}/>{notice}<button className="icon" aria-label="关闭通知" onClick={()=>setNotice('')}><X size={14}/></button></div>}

  {waitingForDetails&&<Modal title={selector?'选择概念礼装':'导出编队与战斗一图流'} onClose={()=>{setSelector(null);setModal(null);}}>{detailNotice}</Modal>}
  {selector&&!waitingForDetails&&status==='loading'&&<Modal title="准备编队资料" onClose={()=>setSelector(null)}><p className="modal-content" role="status">正在读取从者和礼装资料…</p></Modal>}
  {selector&&!waitingForDetails&&status!=='loading'&&<Selector type={selector.type} catalog={catalog} identityOnly={!!selector.purpose} servantTitle={selector.purpose==='preferred-attacker'?'选择主输出从者':selector.purpose==='opening-hand'?'选择开局等牌目标从者':undefined} initialFormServant={selector.formFor?servantFor(catalog,selector.formFor):undefined} currentMember={selector.purpose?undefined:members(data)[selector.slot??0]} supportRequirement={selector.type==='equip'?supportEquipRequirement(members(data)[selector.slot??0],selector.equip??'equip1',selector.candidate??0,!!selector.createSupport||defaultSupportSlot===(selector.slot??0)):null} excludedIds={selector.type==='equip'?equipCandidatesForDisplay(members(data)[selector.slot??0],selector.equip??'equip1').filter((_,index)=>index!==(selector.candidate??0)).map(ce=>ce.id):[]} onInstallSupportCE={installSupportExtension} extensionInstalling={extensionInstalling} extensionInstallDisabled={status!=='ready'} onRefreshCatalog={refreshCatalog} catalogRefreshing={catalogRefreshing} catalogRefreshError={catalogRefreshError} onSelect={selectCatalogItem} onClose={()=>setSelector(null)}/>}
  {modal==='common-teams'&&<CommonTeamsDialog catalog={catalog} region={eventRegion} onRegionChange={changeEventRegion} onClose={()=>setModal(null)} onImport={async teamId=>{const r=await api('/import','POST',{source:`https://link.chaldea.center/laplace/share?id=${teamId}`});if(r.teamId!==teamId)throw new Error('Chaldea 返回的队伍与所选队伍不一致，已保留当前方案。请刷新队伍列表后重新导入。');if(!await installImported(r.data,null,undefined,'chaldea',false,undefined,r.validation))return false;setTab('team');setNotice(`Chaldea 队伍 #${teamId} 已导入草稿，请在“检查与保存”核对后保存方案。`);return true;}}/>}
  {modal==='cost'&&<PartyCostSettings summary={costSummary} limit={costLimit} onClose={()=>setModal(null)} onSave={limit=>{setCostLimit(limit);setModal(null);}}/>}
  {modal==='bond'&&<BondOptimizer data={data} catalog={catalog} preferredSupportSlot={defaultSupportSlot} initialCostLimit={costLimit} onCostLimitChange={setCostLimit} onClose={()=>setModal(null)} onInventoryImported={()=>{catalogRequests.current.invalidate();void refreshCatalog();}} onApply={(response,snapshot)=>{const nextTeam=bondResultTeam(current.current,snapshot,response);apply(d=>{d.team=nextTeam;});setNotice('羁绊规划已应用到草稿，可用Ctrl+Z撤销。');}}/>}
  {modal==='library'&&<BattleLibrary catalog={catalog} battles={battles} loading={!plans.listing&&!plans.error} listError={plans.error} draftCount={draftList.listing?drafts.length:cap.libraryCounts?.drafts??0} battleDirectory={cap.battleDirectory} busy={busy} warning={plans.listing?.libraryWarning} query={libraryQuery} onQuery={setLibraryQuery} onClose={()=>setModal(null)} onOpen={openBattle} onCopy={async name=>{const r=await api(`/battles/${encodeURIComponent(name)}`);if(!await install(r.data,null,undefined,'local',false,availableBattleFileName(r.name,battles.map(b=>b.name),()=>uid().slice(0,6))))return;setNotice('已创建方案副本草稿，保存时默认使用新的文件名。');}} onNew={()=>install(newBattle(),null,undefined,'local',true)} onImport={()=>setModal('import')} onDrafts={()=>setModal('drafts')} onRefresh={plans.refresh} onFavorite={favoriteBattle}/>}
  {modal==='local-import'&&<LocalBattleImport items={battles} loading={!plans.listing&&!plans.error} listError={plans.error} onRefresh={plans.refresh} battleDirectory={cap.battleDirectory} busy={busy} onBack={()=>setModal('import')} onClose={()=>setModal(null)} onImport={async record=>{setBusy(true);try{if(!await installImported(record.data,battleSourceRecord(record)))return false;setNotice(`已从 config/Battle 导入 ${record.name} 到独立草稿，保存沿用原名，替换前会再次确认。`);return true;}catch(e){setError((e as Error).message);throw e;}finally{setBusy(false);}}}/>}
  {modal==='import'&&<ImportDialog catalog={catalog} detailNotice={detailNotice} battleDirectory={cap.battleDirectory} onClose={()=>setModal(null)} onDirectory={()=>setModal('local-import')} onJSON={()=>fileInput.current?.click()} onShare={async source=>{const r=await api('/import','POST',{source});if(!await installImported(r.data,battleSourceRecord(r),undefined,battleSourceRecord(r)?'local':'chaldea',false,undefined,r.validation))return false;setNotice('分享方案已导入草稿。');return true;}} onImage={async next=>{if(!await install(next,null))return false;setTab('team');setNotice('截图编队已导入独立草稿，请核对从者、概念礼装、助战和御主礼装，并补充等级等养成设置。');return true;}} onShareImage={async(next,checked,imageKind)=>{if(!await installImported(next,null,undefined,imageKind==='chaldea'?'chaldea':'local',false,undefined,checked))return false;setTab('team');setNotice(imageKind==='chaldea'?'Chaldea 图片对应的完整方案已导入独立草稿，请核对编队与战斗行动后保存。':'一图流已还原为独立草稿，编队与战斗行动均已保留，请检查后保存。');return true;}} onBBC={async(next,checked)=>{if(!await installImported(next,null,undefined,'bbc',false,undefined,checked))return false;setTab('team');setNotice('BBC 配置已转换为独立草稿，请核对编队、转换提示和回合后保存。');return true;}}/>}
  {modal==='save'&&<BattleSaveDialog name={fileName} source={source} pending={pendingSave} directory={cap.battleDirectory} busy={busy} onName={setFileName} onClose={()=>{setPendingSave(null);setModal(null);}} onSave={()=>void save()} onConfirm={()=>void save(true)} onRename={()=>setPendingSave(null)}/>}
  {modal==='star-map-support'&&<NewStarMapSupport onClose={()=>setModal(null)} onCreate={levels=>{
   const currentRoster=members(current.current);
   if(currentRoster[slot]||currentRoster.some(isSupportMember)){
    setError('无法在此槽位新增助战。请确认槽位为空，且编队中没有其他助战，再重新设置。');
    setModal(null);
    return;
   }
   apply(d=>setMember(d,slot,{supportType:'friend',...levels}));
   setModal(null);
  }}/>}
  {modal==='share-export'&&!waitingForDetails&&<ShareImageExport data={data} catalog={catalog} region={cardPreviewRegion} npCardPreview={cap.npCardPreview} costLimit={costLimit} onClose={()=>setModal(null)}/>}
  {modal==='json'&&<Modal title="原始 JSON · 保真编辑" wide onClose={()=>setModal(null)}><div className="modal-content"><Hint>直接修改完整 Chaldea 对象。未知字段、缺省与 null 不会自动转换；应用后可撤销，正式保存仍需能力检查。</Hint><textarea className="json-editor" spellCheck={false} value={raw} onChange={e=>setRaw(e.target.value)} aria-label="原始 Chaldea JSON"/><div className="modal-bottom"><DownloadButton data={data} name={source?.name??titleOf(data)}/><button className="button primary" onClick={()=>{try{const value=JSON.parse(raw);assertEditable(value);if(!value||typeof value!=='object'||Array.isArray(value))throw new Error('顶层必须是 JSON 对象');apply(d=>{for(const key of Object.keys(d))delete d[key];Object.assign(d,value);});setNewTeamFirstSupport(false);setModal(null);setNotice('原始 JSON 更改已应用，可撤销。');}catch(e){setError(`JSON 无法应用：${(e as Error).message}`);}}}><CheckCheck size={17}/>应用 JSON 更改</button></div></div></Modal>}
  {modal==='swap'&&<Modal title="交换 / 移动编队槽位" onClose={()=>setModal(null)}><div className="modal-content"><p>将槽位 <b>{slot+1}</b> 与下方槽位交换。选择空槽即可移动。</p><label className="field"><span>目标槽位</span><select value={swapTarget} onChange={e=>setSwapTarget(Number(e.target.value))}>{roster.map((m,i)=><option value={i} disabled={i===slot} key={i}>{i+1} · {servantById.get(m?.svtId)?.name??(m?`#${m.svtId}`:'空槽')}</option>)}</select></label><Hint>已有 {usedActions.length} 个动作直接引用当前槽位。默认保留脚本的槽位指向，交换后执行者会随阵容改变，请在回合页逐项检查。</Hint><div className="impact-list">{usedActions.slice(0,5).map((a:any,i:number)=><code key={i}>{a.type==='attack'?'攻击出卡引用':`技能 ${Number(a.skill)+1}`} → 槽位 {slot+1}</code>)}</div><div className="modal-bottom"><button className="button" disabled={!safeRemap} title={!safeRemap?'有未知动作、换人或前后排交换时无法可靠重映射':undefined} onClick={()=>{try{apply(d=>remapSlots(d,slot,swapTarget));setModal(null);setSlot(swapTarget);}catch(e){setError((e as Error).message);}}}>按角色重映射</button><button className="button primary" onClick={()=>{exchangeSlots(slot,swapTarget);setModal(null);}}>交换并保留槽位指向</button></div>{!safeRemap&&<small className="muted">存在换人、未知动作或前后排交叉时，角色重映射不可用。</small>}</div></Modal>}
  {modal==='drafts'&&<Modal title="恢复编辑草稿" wide onClose={()=>setModal(null)}><div className="modal-content"><Hint>每个编辑窗口使用独立草稿，恢复会创建新的编辑会话。草稿尚未进入正式 Battle 目录。</Hint><div className="draft-list">{drafts.map(d=><div className="library-item" key={d.id}><div className="library-info"><h3>{d.title||d.data?.team?.name||d.sourceName||'未命名草稿'}</h3><span>{time(d.savedAt)} · 来源 {d.sourceName||'新建'} · 版本 {d.revision}</span></div><button className="button" onClick={async()=>{try{const r=await api(`/drafts/${encodeURIComponent(d.id)}`);if(!await install(r.data,null,undefined,restoreNamingSource(r.editorState?.namingSource),restoreNewTeamFirstSupport(r.editorState?.newTeamFirstSupport,r.sourceName),r.editorState?.preferredFileName))return;setTab(r.editorState?.tab==='turns'?'turns':r.editorState?.tab==='check'?'check':'team');setSlot(Math.max(0,Math.min(5,Number(r.editorState?.slot)||0)));setTurn(Math.max(0,Math.trunc(Number(r.editorState?.turn)||0)));setExtra(Number.isInteger(r.editorState?.extra)&&r.editorState.extra>=0?r.editorState.extra:null);setAction(Number.isInteger(r.editorState?.action)&&r.editorState.action>=0?r.editorState.action:null);setSource(battleSourceRecord({name:r.sourceName,hash:r.sourceHash,path:`${cap.battleDirectory}/${r.sourceName}`}));setNotice('草稿已恢复。请检查后保存为正式方案。');}catch(e){setError((e as Error).message);}}}>恢复草稿</button></div>)}{draftList.error?<div role="alert">{draftList.error} <button className="button" onClick={()=>void draftList.refresh()}>刷新</button></div>:!draftList.listing?<p role="status">正在读取历史草稿…</p>:!drafts.length&&<div className="large-empty"><BookOpen size={32}/><h3>暂无可恢复草稿</h3></div>}</div></div></Modal>}
  <input type="file" accept=".json,application/json" ref={fileInput} className="visually-hidden" onChange={e=>{const file=e.target.files?.[0];if(file)void importFile(file);e.target.value='';}}/>
 </div>;
}

function Selector({type,catalog,identityOnly=false,servantTitle,supportRequirement=null,excludedIds=[],initialFormServant,currentMember,onInstallSupportCE,extensionInstalling,extensionInstallDisabled,onRefreshCatalog,catalogRefreshing,catalogRefreshError,onSelect,onClose}:{type:'servant'|'equip'|'mystic';catalog:Catalog;identityOnly?:boolean;servantTitle?:string;supportRequirement?:SupportEquipRequirement|null;excludedIds?:number[];initialFormServant?:Servant;currentMember?:Json|null;onInstallSupportCE:(file:File)=>Promise<string>;extensionInstalling:boolean;extensionInstallDisabled:boolean;onRefreshCatalog:()=>Promise<boolean>;catalogRefreshing:boolean;catalogRefreshError:string;onSelect:(item:Servant|Equip|Mystic,form?:ServantForm)=>void;onClose:()=>void}){
 const [formServant,setFormServant]=useState<Servant|null>(()=>initialFormServant??null);
 const [remembered]=useState(()=>type==='servant'?loadServantSelectorPreferences(catalog.servants.length?catalog.servants.flatMap(s=>s.classKey?[s.classKey]:[]):undefined):defaultServantSelectorPreferences());
 const [equipRemembered]=useState(()=>type==='equip'?loadEquipSelectorPreferences(undefined,catalog):defaultEquipSelectorPreferences());
 const [query,setQuery]=useState(''),[classKey,setClassKey]=useState(remembered.classKey),[rarity,setRarity]=useState(type==='equip'?equipRemembered.rarity:remembered.rarity),[owned,setOwned]=useState(type==='equip'?equipRemembered.owned:false),[common,setCommon]=useState(type==='equip'?equipRemembered.common:false),[page,setPage]=useState(0);
 const [sortKey,setSortKey]=useState<ServantSortKey>(remembered.sortKey),[direction,setDirection]=useState<SortDirection>(type==='equip'?equipRemembered.direction:remembered.direction);
 const [equipKind,setEquipKind]=useState(equipRemembered.kind),[equipSource,setEquipSource]=useState(equipRemembered.source),[equipAdvanced,setEquipAdvanced]=useState(()=>normalizeEquipAdvancedFilters(equipRemembered.advanced,catalog)),[equipSortKey,setEquipSortKey]=useState<EquipSortKey>(equipRemembered.sortKey),[equipDetail,setEquipDetail]=useState<Equip|null>(null);
 const [advanced,setAdvanced]=useState(newServantAdvancedFilters);
 const [supportOnly,setSupportOnly]=useState(true);
 const [extensionDialogOpen,setExtensionDialogOpen]=useState(false);
 const supportSelection=type==='equip'&&supportRequirement!==null;
 const ownIds=type==='equip'?catalog.inventory?.equips:catalog.inventory?.servants;
 const inventoryStatus=type==='equip'?catalog.inventory?.equipsStatus:catalog.inventory?.servantsStatus;
 const hasInventory=Array.isArray(ownIds)&&(ownIds.length>0||(inventoryStatus?.available===true&&inventoryStatus?.scanComplete===true));
 const ownedActive=owned&&hasInventory;
 const inventorySummary=[inventoryStatus?.available!==true?'库存未扫描':inventoryStatus.scanComplete!==true?'库存部分扫描':'库存完整扫描',inventoryStatus?.generatedAt?`扫描时间 ${time(inventoryStatus.generatedAt)}`:null,inventoryStatus?.scanComplete!==true?'仅显示已记录项目，未出现不代表未持有':null,type==='equip'?'礼装满破状态未知':null].filter(Boolean).join(' · ');
 const searchFilters={query,classKey,rarity,owned:ownedActive,common,advanced,equipKind,equipSource,equipAdvanced:type==='equip'?equipAdvanced:undefined};
 const matches=type==='equip'?selectableEquips(catalog,searchFilters,supportRequirement,supportOnly,excludedIds):filterCatalog(type,catalog,searchFilters);
 const filtered=type==='servant'?sortServants(matches as Servant[],sortKey,direction):type==='equip'?sortEquips(matches as Equip[],equipSortKey,direction):matches;
 const withoutCommon=type==='equip'&&common?selectableEquips(catalog,{...searchFilters,common:false},supportRequirement,supportOnly,excludedIds).length:0;
 useEffect(()=>setPage(0),[query,classKey,rarity,owned,ownedActive,common,advanced,sortKey,direction,equipKind,equipSource,equipAdvanced,equipSortKey,supportOnly,supportRequirement]);
 useEffect(()=>{if(type==='servant')saveServantSelectorPreferences({version:1,classKey,rarity,sortKey,direction});},[type,classKey,rarity,sortKey,direction]);
 useEffect(()=>{if(type==='equip')saveEquipSelectorPreferences({version:equipRemembered.version,rarity,common,owned,kind:equipKind,source:equipSource,advanced:equipAdvanced,sortKey:equipSortKey,direction});},[type,equipRemembered.version,rarity,common,owned,equipKind,equipSource,equipAdvanced,equipSortKey,direction]);
 useEffect(()=>{if(type!=='equip'||!catalog.equipFilters)return;if(equipKind&&!catalog.equipFilters.kinds.some(option=>option.id===equipKind))setEquipKind('');if(equipSource&&!catalog.equipFilters.sources.some(option=>option.id===equipSource))setEquipSource('');const normalized=normalizeEquipAdvancedFilters(equipAdvanced,catalog);if(JSON.stringify(normalized)!==JSON.stringify(equipAdvanced))setEquipAdvanced(normalized);},[type,catalog.equipFilters]);
 useEffect(()=>{if(type==='servant'&&catalog.servants.length&&classKey&&!catalog.servants.some(s=>s.classKey===classKey))setClassKey('');},[type,catalog.servants,classKey]);
 const pageSize=60,shown=filtered.slice(page*pageSize,(page+1)*pageSize);
 const clearFilters=()=>{setQuery('');setClassKey('');setRarity('');setOwned(false);setAdvanced(newServantAdvancedFilters());if(type==='equip'){setCommon(false);setEquipKind('');setEquipSource('');setEquipAdvanced(newEquipAdvancedFilters());}};
 if(type==='servant'&&!identityOnly&&formServant)return <ServantFormPicker servant={formServant} member={currentMember?.svtId===formServant.id?currentMember:null} onSelect={form=>onSelect(formServant,form)} onBack={()=>setFormServant(null)} onClose={onClose}/>;
 if(type==='equip'&&equipDetail)return <EquipDetails equip={equipDetail} catalog={catalog} basis={equipAdvanced.basis} onClose={()=>setEquipDetail(null)} onSelect={()=>onSelect(equipDetail)}/>;
 if(type==='equip'&&extensionDialogOpen)return <SupportCEInstallDialog busy={extensionInstalling} disabled={extensionInstallDisabled} common={common} onInstall={onInstallSupportCE} onClose={()=>setExtensionDialogOpen(false)}/>;
 return <Modal wide title={type==='servant'?(servantTitle??'选择从者'):type==='equip'?'选择概念礼装':'选择御主礼装'} onClose={onClose}><div className="selector-body">
  <div className="selector-filters"><label className="search-field"><Search size={18}/><input autoFocus value={query} onChange={e=>setQuery(e.target.value)} placeholder={type==='equip'?'礼装名 / 羁绊从者 / ID / 图鉴编号':'中文 / 日文 / 别名 / ID / 图鉴编号'} aria-label="搜索图鉴"/></label>
   {type==='equip'&&<label className="check-field common-filter"><input type="checkbox" checked={common} onChange={e=>setCommon(e.target.checked)}/>常用礼装</label>}
   {supportSelection&&<label className="check-field" title="按当前候选的满破要求检查本地助战模板；关闭后仍受其他筛选条件限制。"><input type="checkbox" checked={supportOnly} onChange={e=>setSupportOnly(e.target.checked)}/>仅显示助战可识别礼装</label>}
   {type!=='mystic'&&<label className="check-field" title={!hasInventory?'未扫描或没有可靠库存数据':undefined}><input type="checkbox" checked={ownedActive} disabled={!hasInventory} onChange={e=>setOwned(e.target.checked)}/>仅持有</label>}
  </div>
  {supportSelection&&!supportOnly&&<Hint>已关闭助战识别限制；缺少对应模板的礼装可能导致助战查找失败。此开关不修改已有方案，列表仍受“常用礼装”等其他条件限制。</Hint>}
  {supportSelection&&supportOnly&&catalog.equips.every(e=>e.supportRecognition===undefined)&&<Hint>当前本地服务尚未提供助战模板状态。请重新启动编辑器服务，或临时关闭“仅显示助战可识别礼装”查看完整列表。</Hint>}
  {type==='servant'&&<div className="catalog-direct-filters">
   <ServantClassButtons catalog={catalog} selectedKeys={classKey?[classKey]:[]} onToggle={key=>setClassKey(classKey===key?'':key)} onClear={()=>setClassKey('')}/>
   <div className={type==='servant'?'servant-filter-row':undefined}>
    <div className="rarity-filters" role="group" aria-label="星级筛选"><span>星级</span><button className={!rarity?'selected':''} aria-pressed={!rarity} onClick={()=>setRarity('')}>全部</button>{[0,1,2,3,4,5].map(n=><button key={n} className={rarity===String(n)?'selected':''} aria-pressed={rarity===String(n)} onClick={()=>setRarity(rarity===String(n)?'':String(n))}>★{n}</button>)}</div>
    {type==='servant'&&<div className="servant-sort-controls" role="group" aria-label="从者排序">
     <label className="servant-sort-key" title={sortKey==='id'?'按内部从者 ID 排序（例如 100100）':sortKey==='collectionNo'?'按图鉴编号（No.）排序':'按从者星级排序'}><Settings2 size={14} aria-hidden="true"/><select aria-label="从者排序依据" value={sortKey} onChange={e=>setSortKey(e.target.value as ServantSortKey)}>{SERVANT_SORT_OPTIONS.map(option=><option key={option.key} value={option.key}>{option.label}顺</option>)}</select><ChevronDown size={13} aria-hidden="true"/></label>
     <button type="button" className="servant-sort-direction" aria-label={`排序方向：${direction==='asc'?'升序，切换为降序':'降序，切换为升序'}`} title={`切换为${direction==='asc'?'降序':'升序'}`} onClick={()=>setDirection(value=>value==='asc'?'desc':'asc')}>{direction==='asc'?<ArrowUp size={15}/>:<ArrowDown size={15}/>}<span>{direction==='asc'?'升序':'降序'}</span></button>
    </div>}
   </div>
  </div>}
  {type==='servant'&&<AdvancedServantFilters value={advanced} onChange={setAdvanced}/>}
  {type==='equip'&&<>
   <section className="equip-quick-filters" aria-label="礼装星级与来源快捷筛选">
    <div className="equip-facet-row" role="group" aria-label="礼装星级筛选"><span>星级</span><div><button type="button" className={!rarity?'selected':''} aria-pressed={!rarity} onClick={()=>setRarity('')}>全部</button>{[0,1,2,3,4,5].map(star=><button type="button" key={star} className={rarity===String(star)?'selected':''} aria-pressed={rarity===String(star)} onClick={()=>setRarity(rarity===String(star)?'':String(star))}>★{star}</button>)}</div></div>
    <div className="equip-facet-row" role="group" aria-label="礼装来源筛选"><span>来源</span><div><button type="button" className={!equipSource?'selected':''} aria-pressed={!equipSource} onClick={()=>setEquipSource('')}>全部</button>{(catalog.equipFilters?.sources??[]).map(option=><button type="button" key={option.id} className={equipSource===option.id?'selected':''} aria-pressed={equipSource===option.id} onClick={()=>setEquipSource(equipSource===option.id?'':option.id)}>{option.label}</button>)}</div></div>
   </section>
   <AdvancedEquipFilters catalog={catalog} value={equipAdvanced} onChange={setEquipAdvanced} kind={equipKind} onKindChange={setEquipKind}/>
   <div className="equip-selector-toolbar"><div className="equip-list-controls"><div className="servant-sort-controls" role="group" aria-label="礼装排序"><label className="servant-sort-key"><Settings2 size={14}/><select aria-label="礼装排序依据" value={equipSortKey} onChange={event=>setEquipSortKey(event.target.value as EquipSortKey)}>{EQUIP_SORT_OPTIONS.map(option=><option key={option.key} value={option.key}>{option.label}顺</option>)}</select><ChevronDown size={13}/></label><button type="button" className="servant-sort-direction" aria-label={`礼装排序方向：${direction==='asc'?'升序，切换为降序':'降序，切换为升序'}`} onClick={()=>setDirection(value=>value==='asc'?'desc':'asc')}>{direction==='asc'?<ArrowUp size={15}/>:<ArrowDown size={15}/>}<span>{direction==='asc'?'升序':'降序'}</span></button></div></div>
   {(common||ownedActive||rarity||equipKind||equipAdvancedFilterCount(equipAdvanced)>0)&&<div className="equip-active-filters" aria-label="当前礼装筛选限制"><span>当前限制</span>{common&&<button type="button" aria-label="取消常用礼装筛选" onClick={()=>setCommon(false)}>常用礼装<X size={12}/></button>}{ownedActive&&<button type="button" aria-label="取消仅持有筛选" onClick={()=>setOwned(false)}>仅持有<X size={12}/></button>}{rarity&&<button type="button" aria-label="取消礼装星级筛选" onClick={()=>setRarity('')}>★{rarity}<X size={12}/></button>}{equipKind&&<button type="button" aria-label="取消礼装类型筛选" onClick={()=>setEquipKind('')}>{catalog.equipFilters?.kinds.find(option=>option.id===equipKind)?.label??'礼装类型'}<X size={12}/></button>}{equipAdvancedFilterCount(equipAdvanced)>0&&<button type="button" aria-label="清除礼装效果与属性筛选" onClick={()=>setEquipAdvanced({...newEquipAdvancedFilters(),basis:equipAdvanced.basis})}>效果与属性 {equipAdvancedFilterCount(equipAdvanced)} 项<X size={12}/></button>}</div>}</div>
  </>}
  <div className="selector-description"><span>共 {filtered.length} 项 · {type==='equip'&&common?'常用礼装 · ':''}{type==='equip'?(supportSelection&&supportOnly?'助战可识别礼装':'编队可识别礼装'):'离线图鉴'}{type==='equip'&&<span className="selector-description-actions">
   {common&&<small>已标记的重要礼装</small>}
   <SupportCEInstall busy={extensionInstalling} onOpen={()=>setExtensionDialogOpen(true)}/>
   <button type="button" className="text-button support-ce-catalog-refresh" disabled={catalogRefreshing||extensionInstalling||extensionInstallDisabled} onClick={()=>void onRefreshCatalog()}><RefreshCw size={14} className={catalogRefreshing?'support-ce-install-spinner':undefined} aria-hidden="true"/>{catalogRefreshing?'正在刷新礼装…':'刷新礼装列表'}</button>
   {catalogRefreshError&&<span className="support-ce-catalog-error" role="alert">{catalogRefreshError}</span>}
  </span>}</span>{type!=="mystic"&&<span>{inventorySummary}</span>}</div>
  <div className={`catalog-grid ${type==='servant'?'servant-catalog':''} ${type==='mystic'?'mystic-grid':''} ${type==='equip'?'equip-catalog':''}`}>{shown.map(item=>{if(type==='equip'){const equip=item as Equip;return <EquipCatalogCard key={equip.id} equip={equip} catalog={catalog} basis={equipAdvanced.basis} conditionalOnly={matchEquipAdvanced(equip,equipAdvanced).conditionalOnly} onSelect={()=>onSelect(equip)} onDetails={()=>setEquipDetail(equip)}/>;}const advancedMatch=type==='servant'?matchServantAdvanced(item as Servant,advanced):null;const npSummary=type==='servant'?npFilterSummary(item as Servant):'';return <button className="catalog-card" key={item.id} onClick={()=>type==='servant'&&!identityOnly&&(item as Servant).forms?.length?setFormServant(item as Servant):onSelect(item)}>
   {type==='mystic'?<Avatar item={item} size="catalog"/>:<div className="catalog-visual">
    <Avatar item={item} size="catalog"/>
    {type==='servant'&&(item as Servant).id===800100&&(item as Servant).forms?.length?<span className="catalog-form-rarity" role="img" aria-label="多形态：3至5星">★3–5</span>:<CatalogRarity rarity={(item as Servant|Equip).rarity}/>}
   </div>}
   <div><strong title={item.name}>{item.name}</strong>
    <small className={type==='servant'?'catalog-servant-class':undefined}>{type==='servant'&&<CatalogClassIcon servant={item as Servant} catalog={catalog}/>}<span>{(item as Servant).className??'御主礼装'}</span></small>
    {npSummary&&<small className="np-filter-summary" title={npSummary}>{npSummary}</small>}{advancedMatch?.conditionalOnly&&<em className="conditional-form-match" title={advancedMatch.matchedForms.join(' · ')}>部分灵基 / 灵衣</em>}<code>{(item as Servant).collectionNo?`No.${(item as Servant).collectionNo} · `:''}{item.id}</code>
   </div>{type==='mystic'&&(item as Mystic).orderChange&&<Chip>换人</Chip>}
  </button>;})}</div>
  {!shown.length&&<div className="large-empty"><Search size={32}/><h3>没有找到匹配项目</h3><p>{supportSelection&&supportOnly?'仅显示满足当前满破要求的助战模板礼装；缺模板的项目已隐藏。可缩短关键词，或关闭“仅显示助战可识别礼装”并取消其他限制查看完整列表。':type==='equip'&&common?'取消“常用礼装”可浏览工程保留的可识别礼装，或清除其他筛选条件。':'尝试缩短关键词或清除筛选条件。'}</p>{type==='equip'&&common&&withoutCommon>0&&<button type="button" className="button primary equip-source-empty-action" onClick={()=>setCommon(false)}>取消常用限制，显示 {withoutCommon} 件礼装</button>}<button className="button" onClick={clearFilters}>清除筛选</button></div>}
  </div>
  <div className="modal-bottom"><button className="button" disabled={page===0} onClick={()=>setPage(p=>p-1)}>上一页</button><span className="muted">第 {page+1} / {Math.max(1,Math.ceil(filtered.length/pageSize))} 页</span><button className="button" disabled={(page+1)*pageSize>=filtered.length} onClick={()=>setPage(p=>p+1)}>下一页</button></div>
 </Modal>;
}

function RetirementDetails({data,entry,catalog}:{data:Json;entry:Entry;catalog:Catalog}){
 const retirement=retirementInfoAt(data,entry.index,catalog);
 return <div className="retirement-detail"><div className="retirement-detail-person"><Avatar item={servantFor(catalog,retirement.member?.svtId)}/><div><small>退场 · 移至队伍末尾</small><strong>{memberLabel(retirement.member,catalog)}</strong></div></div><ArrowDown size={20}/><div className="retirement-detail-person"><Avatar item={servantFor(catalog,retirement.replacement?.svtId)}/><div><small>递补至前排 {retirement.slot+1}</small><strong>{memberLabel(retirement.replacement,catalog)}</strong></div></div>{!retirement.valid&&<p className="summary-retirement-error">{retirement.error}</p>}<Hint>此步骤用于标记游戏中已发生的退场，原生自动战斗会等待递补确认。技能立即退场可放在技能后；宝具后退场请放在下一回合开头。可在技能队列拖动调整时点或点击叉号删除。</Hint><Hint>退场是 MaaFGO 扩展，使用原生自动战斗。保存本工具 JSON 或导出一图流可完整保留。</Hint></div>;
}

function emptyAttackEntry(index:number):Entry {
 return {raw:{type:'attack',attacks:[]},index};
}

function ActionEditor({scope,entry,data,catalog,edit,error,npCardPreview,cardPreviewRegion,turnIndex}:{scope:string;entry:Entry;data:Json;catalog:Catalog;npCardPreview?:CardPreviewConfig;cardPreviewRegion:string;turnIndex:number;edit:(fn:(e:Entry,d:Json)=>void)=>void;error:(message:string)=>void}){
 const a=entry.raw,roster=rosterAt(data,entry.index),front=roster.slice(0,3),[cardSvt,setCardSvt]=useState<number|'any'>(0),[cardType,setCardType]=useState('np');const svt=(m:any)=>servantFor(catalog,m?.svtId);const swap=isSwap(data,a);
 const battleSlots=actionSlotLayout(data).battleSlots,position=(i:number)=>(battleSlots[i]??i)+1;
 const boundActor=actionMemberAt(data,entry.index,a),actorIssue=a?.type==='skill'&&a.svt!=null?resolveActionActor(actionRosterAt(data,entry.index),a).issue:undefined;
 const [cardEdit,setCardEdit]=useState<number|null>(null),[explicitIndex,setExplicitIndex]=useState<number|null>(null),[advancedCards,setAdvancedCards]=useState(false);
 const [specialOpen,setSpecialOpen]=useState(false);
 const specialGroup=a?.type==='skill'&&a.svt!=null?specialSkillChoiceFor(boundActor,svt(boundActor),a.skill,catalog):undefined;
 const specialLabel=specialSkillChoiceLabel(entry,catalog);
 useEffect(()=>setSpecialOpen(false),[scope,entry.index,a.svt,a.skill]);
 const anyServant=cardSvt==='any',cardMember=anyServant?undefined:front[cardSvt];
 const deckCards=svt(cardMember)?.cards??[],cardOrderKey=JSON.stringify(a?.attacks??[]);
 const canChooseCard=anyServant||hasServantIdentity(cardMember);
 const pickerNP=a?.type==='attack'&&!anyServant?(data.actions?.[entry.index]?.type==='attack'
  ? npAtAction(data,catalog,entry.index,cardSvt)
  : previewTurn(data,catalog,turnIndex).front[cardSvt]?.np):undefined;
 useEffect(()=>{
  if(a?.type!=='attack'||cardEdit!=null||canChooseCard)return;
  const known=front.findIndex(hasServantIdentity);
  setCardSvt(known<0?'any':known);
 },[data,entry.index,cardSvt,cardEdit]);
 const cardControlDrag=useRef(false);
 const clearCardEdit=()=>{setCardEdit(null);setExplicitIndex(null);setAdvancedCards(false);};
 useEffect(()=>{setCardEdit(null);setExplicitIndex(null);setAdvancedCards(false);},[scope,entry.index,cardOrderKey]);
 const openCardEdit=(card:Json,index:number)=>{
  const wildcard=isAnyServantAttackCard(card);
  setCardSvt(wildcard?'any':card.svt);
  setCardType(card.isTD?'np':String(colorOf(card.cardType)));
  setCardEdit(index);
  setExplicitIndex(!wildcard&&!card.isTD&&Number.isInteger(card.card)?card.card:null);
  setAdvancedCards(!wildcard&&!card.isTD);
 };
 const addCard=()=>{
  try{
   const card=makeCard(cardSvt,cardType==='np'?'np':Number(cardType),roster,catalog,(a.attacks??[]).filter((_:any,i:number)=>i!==cardEdit),explicitIndex??undefined);
   bindCardActor(card,data,entry.index);
   edit(e=>{
    e.raw.attacks??=[];
    if(cardEdit!=null&&cardEdit>=3)e.raw.attacks[cardEdit]=mergeAttackCard(e.raw.attacks[cardEdit],card);
    else setAttackCard(e.raw,card,cardEdit??undefined);
   });
   clearCardEdit();
  }catch(e){error((e as Error).message);}
 };
 const setEnemyTarget=(target:number|undefined)=>edit(item=>{
  if(target===undefined){
   if(item.raw.options)delete item.raw.options.enemyTarget;
  }else{
   item.raw.options??={};
   item.raw.options.enemyTarget=target;
  }
 });
 return <div className="detail-scroll"><div className="roster-preview"><div className="subsection-title">动作开始时的前排</div><div className="preview-members">{front.map((m,i)=><div key={i}><Avatar item={svt(m)}/><span>{i+1} · {memberLabel(m,catalog)}</span></div>)}</div></div><div className="action-detail-title">{actionTitle(entry,data,catalog)}</div>
  {actorIssue&&<p className="summary-retirement-error">此技能仍绑定 {memberLabel(boundActor,catalog)}：{actorIssue.message}。请重新选择执行者，或删除后为递补从者重新安排技能。</p>}
  {isRetire(a)&&<RetirementDetails data={data} entry={entry} catalog={catalog}/>}
  {a?.type==='skill'&&!swap&&<><label className="field"><span>执行者</span><select value={actorIssue?'stale':a.svt==null?'master':a.svt} onChange={event=>edit(item=>bindEntryActor(item,data,event.target.value==='master'?null:Number(event.target.value)))}><option value="master">御主</option>{actorIssue&&<option value="stale" disabled>{memberLabel(boundActor,catalog)}（需重新选择）</option>}{front.map((m,i)=><option value={i} key={i} disabled={!hasServantIdentity(m)}>前排 {position(i)} · {memberLabel(m,catalog)}</option>)}</select></label><label className="field"><span>技能</span><select disabled={a.svt!=null&&!hasServantIdentity(front[a.svt])} value={a.skill??''} onChange={e=>edit(e2=>e2.raw.skill=Number(e.target.value))}><option value="" disabled>请选择技能</option>{[0,1,2].map(i=><option key={i} value={i}>{i+1} · {(a.svt==null?catalog.mysticCodes.find(m=>m.id===data.team?.mysticCode?.mysticCodeId)?.skills?.[i]?.name:skillAt(front[a.svt],svt(front[a.svt]),i)?.name)??`技能 ${i+1}`}</option>)}</select></label><label className="field"><span>我方目标{(a.svt==null?catalog.mysticCodes.find(m=>m.id===data.team?.mysticCode?.mysticCodeId)?.skills?.[a.skill]:skillAt(front[a.svt],svt(front[a.svt]),a.skill))?.target==="ally"&&"（必选）"}</span><select value={resolveAllyTarget(data,a.options?.playerTarget)??''} onChange={e=>edit(e2=>{if(e.target.value===''){if(e2.raw.options)delete e2.raw.options.playerTarget;}else{e2.raw.options??={};e2.raw.options.playerTarget=Number(e.target.value);}})}><option value="">不指定 / 自动作用</option>{front.flatMap((m,i)=>m?[<option value={i} key={i}>前排 {position(i)} · {memberLabel(m,catalog)}</option>]:[])}</select></label>
   <EnemyTargetField label="敌方目标（此技能前切换）" value={a.options?.enemyTarget}
    defaultLabel="不指定 / 保持当前目标" onChange={setEnemyTarget}/>
   <Hint>没有可靠目标元数据时，按技能编号编辑；不强制为无目标技能指定从者。</Hint></>}
  {swap&&<><label className="field"><span>换出的当前前排</span><select value={entry.replacement?.[0]??0} onChange={event=>edit(e=>{e.replacement??=[0,0];e.replacement[0]=Number(event.target.value);e.paired=true;})}>{front.map((m,i)=><option key={i} value={i} disabled={!m}>{position(i)} · {memberLabel(m,catalog)}</option>)}</select></label><div className="swap-icon"><ArrowLeftRight size={22}/></div><label className="field"><span>换入的当前候补</span><select value={entry.replacement?.[1]!=null?entry.replacement[1]%3:0} onChange={event=>edit(e=>{e.replacement??=[0,0];e.replacement[1]=Number(event.target.value);e.paired=true;})}>{roster.slice(3,6).map((m,i)=><option key={i} value={i} disabled={!m}>{position(i+3)-3} · {memberLabel(m,catalog)}</option>)}</select></label>{!entry.paired&&<Hint>此换人动作没有对应的换人索引，请选择双方以补全。</Hint>}<div className="roster-preview after-swap"><div className="subsection-title">换人后的前排</div><div className="preview-members">{rosterAt(data,entry.index+1).slice(0,3).map((m,i)=><div key={i}><Avatar item={svt(m)}/><span>{position(i)} · {memberLabel(m,catalog)}</span></div>)}</div></div><Hint>换人依赖御主技能 3。后续动作使用交换后的当前前排位置；回合或动作排序时，换人索引与动作保持配对。</Hint></>}
  {a?.type==='attack'&&<>
   <EnemyTargetField label="敌方目标" value={a.options?.enemyTarget}
    defaultLabel="原生默认选敌" onChange={setEnemyTarget}/>
   <div className="subsection-title">出卡顺序 <small>宝具与 B / A / Q 混排</small></div>
   <div className="card-intents">{Array.from({length:Math.max(3,a.attacks?.length??0)},(_,i)=>{
    const card=a.attacks?.[i],concrete=!!card&&!isAutoAttackCard(card),wildcard=isAnyServantAttackCard(card);
    const member=concrete?actionMemberAt(data,entry.index,card):undefined;
    return <div key={i} className={`card-intent ${concrete?(card.isTD?'np':colorClass(card.cardType)):'empty'}`} draggable={concrete&&i<3}
     onPointerDownCapture={event=>{cardControlDrag.current=!!(event.target as Element).closest('.card-tools,.card-intent-remove');}}
     onDragStart={event=>{
      if(cardControlDrag.current||!concrete||i>=3){event.preventDefault();return;}
      event.dataTransfer.setData('text/plain',`card:${entry.index}:${i}`);
     }}
     onDragEnd={()=>{cardControlDrag.current=false;}} onDragOver={event=>event.preventDefault()}
     onDrop={event=>{
      event.preventDefault();
      const [kind,sourceEntry,sourceCard]=event.dataTransfer.getData('text/plain').split(':');
      if(kind==='card'&&Number(sourceEntry)===entry.index&&i<3){
       try{edit(e=>swapAttackCardPositions(e.raw,Number(sourceCard),i));clearCardEdit();}
       catch(e){error((e as Error).message);}
      }
     }}>
     <div className="card-intent-topline">
      <span className="card-index">{i+1}</span>
      {concrete&&<button type="button" className="card-intent-remove" draggable={false} aria-label={`删除第 ${i+1} 张卡`} title="移除后，后续卡片前移"
       onPointerDown={event=>event.stopPropagation()} onDragStart={event=>{event.preventDefault();event.stopPropagation();}}
       onClick={event=>{event.stopPropagation();edit(e=>{if(i<3)removeAttackCard(e.raw,i);else e.raw.attacks.splice(i,1);});clearCardEdit();}}>
       <X size={18} strokeWidth={2.5} aria-hidden="true"/>
      </button>}
     </div>
     {concrete?<>
      <button className="card-intent-label" onClick={()=>openCardEdit(card,i)}>
       <CardArtwork anyServant={wildcard} member={member} np={card.isTD&&!wildcard?npAtAction(data,catalog,entry.index,card.svt,card):undefined} kind={card.isTD?'np':'face'} color={card.cardType} region={cardPreviewRegion} config={npCardPreview} className="advanced-card-artwork"/>
       <b>{card.isTD?'宝具 NP':colorName(card.cardType)}</b>
       <small>{wildcard?'任意从者':`前排 ${position(Number(card.svt))} · ${memberLabel(member,catalog)}`}</small>
      </button>
      <div className="card-tools">
       <button type="button" className="icon" draggable={false} aria-label={`左移第 ${i+1} 张卡`} title="向左移动" disabled={i===0||i>=3}
        onDragStart={event=>{event.preventDefault();event.stopPropagation();}}
        onClick={()=>{edit(e=>swapAttackCardPositions(e.raw,i,i-1));clearCardEdit();}}><ArrowLeft size={16}/></button>
       <button type="button" className="icon" draggable={false} aria-label={`右移第 ${i+1} 张卡`} title="向右移动" disabled={i>=2}
        onDragStart={event=>{event.preventDefault();event.stopPropagation();}}
        onClick={()=>{edit(e=>swapAttackCardPositions(e.raw,i,i+1));clearCardEdit();}}><ArrowRight size={16}/></button>
      </div>
     </>:<span className="card-placeholder">默认选卡补齐</span>}
    </div>;
   })}</div>
   <div className="card-builder">
    <div className="subsection-title">
     {cardEdit!=null?`编辑第 ${cardEdit+1} 张卡`:'添加出卡意图'}
     {cardEdit!=null&&<button className="text-button" onClick={clearCardEdit}>取消编辑</button>}
    </div>
    <label className="field"><span>出卡从者</span>
     <select value={cardSvt} onChange={event=>{
      setCardSvt(event.target.value==='any'?'any':Number(event.target.value));
      setExplicitIndex(null);
      setAdvancedCards(false);
     }}>
      {front.map((m,i)=><option key={i} value={i} disabled={!hasServantIdentity(m)}>{position(i)} · {memberLabel(m,catalog)}</option>)}
      <option value="any">任意从者</option>
     </select>
    </label>
    <div className="card-type-picker">
     {[['np','宝具'],['2','B 红卡'],['1','A 蓝卡'],['3','Q 绿卡']].map(([value,label])=>
      <button key={value} disabled={!canChooseCard} className={`${value==='np'?'np':colorClass(Number(value))} ${cardType===value?'selected':''}`} onClick={()=>setCardType(value)} aria-pressed={cardType===value}>
       <CardArtwork anyServant={anyServant} member={cardMember} np={pickerNP} kind={value==='np'?'np':'face'} color={Number(value)} region={cardPreviewRegion} config={npCardPreview} className="picker-card-artwork"/>
       <span>{label}</span>
      </button>
     )}
    </div>
    {anyServant?<Hint>实战中选择符合卡色的普通卡，或可发动的宝具。有多张符合时，按当前选卡策略决定。</Hint>:
     <details className="advanced card-recolor" open={advancedCards} onToggle={event=>setAdvancedCards(event.currentTarget.open)}>
      <summary>技能改色 / 指定牌组卡</summary>
      <label className="field"><span>牌组卡位置（技能改色）</span>
       <select aria-label="牌组卡位置（技能改色）" value={explicitIndex??''} disabled={cardType==='np'||deckCards.length!==5} onChange={event=>setExplicitIndex(event.target.value===''?null:Number(event.target.value))}>
        <option value="">自动匹配所选颜色</option>
        {deckCards.length===5&&deckCards.map((base,index)=><option key={index} value={index}>第 {index+1} 张 · 基础 {colorName(base)} · 索引 {index}</option>)}
        {explicitIndex!=null&&(!Number.isInteger(explicitIndex)||explicitIndex<0||explicitIndex>4)&&<option value={explicitIndex}>导入的无效索引 {explicitIndex}</option>}
       </select>
      </label>
      <Hint>{cardType==='np'?'宝具使用标准索引 -1，指定牌组卡只作用于普通面卡。':deckCards.length!==5?'缺少完整五张牌组元数据，暂时不能指定牌组卡。':'默认按真实同色牌组自动匹配。只有前序技能会改变卡色时，才手动选择牌组卡，并在上方设置实际 B / A / Q 意图。'}</Hint>
      {explicitIndex!=null&&cardType!=='np'&&colorOf(deckCards[explicitIndex])!==Number(cardType)&&<div className="recolor-warning" role="status"><AlertTriangle size={15}/><span>所选牌组卡的基础颜色与出卡意图不同，需要实战技能改色生效。保存合法索引不会保证实战卡色或识别结果。</span></div>}
     </details>
    }
    <button className="button full" onClick={addCard} disabled={!canChooseCard||(cardEdit==null&&(a.attacks?.length??0)>=3&&!(a.attacks??[]).slice(0,3).some(isAutoAttackCard))}>
     <Plus size={16}/>{cardEdit!=null?'更新这张卡':'添加到出卡顺序'}
    </button>
   </div>
   <Hint>留空或实战没有符合的卡时，按当前策略补普通卡。单张宝具也可拖到第 2 或第 3 位。同一从者同色卡按实战画面选择，无法指定屏幕上的唯一一张。</Hint>
  </>}
  {!['skill','attack','retire'].includes(a?.type)&&<><Hint>当前编辑器不支持此动作。完整保留原始数据，可下载保真副本；正式可执行保存将被阻止。</Hint><pre className="raw-snippet">{JSON.stringify(a,null,2)}</pre></>}
  {specialGroup&&<div className="special-choice-setting"><strong>特殊技能效果</strong><span className="special-choice-selected">{specialLabel||'沿用自动战斗默认选择'}</span><button type="button" className="button" onClick={()=>setSpecialOpen(true)}><Settings2 size={14}/>选择效果</button><small>只修改这一次技能的选项；技能目标和执行顺序保持当前设置。</small></div>}
  <details className="advanced"><summary>查看此动作原始字段</summary><pre className="raw-snippet">{JSON.stringify(a,null,2)}</pre>{entry.replacement&&<pre className="raw-snippet">replaceMemberIndexes: {JSON.stringify(entry.replacement)}</pre>}{entry.specialChoice&&<pre className="raw-snippet">{entry.specialChoice.field}: {JSON.stringify(entry.specialChoice.value)}</pre>}</details>
  {specialOpen&&specialGroup&&<Modal title={`技能 ${a.skill+1} · 选择效果`} onClose={()=>setSpecialOpen(false)}><div className="modal-content battle-target-dialog"><SpecialSkillOptions group={specialGroup} member={boundActor} servant={svt(boundActor)} region={cardPreviewRegion} config={npCardPreview} value={entry.specialChoice?.missing?undefined:entry.specialChoice?.value} onSelect={value=>{edit(e=>setEntrySpecialSkillChoice(e,specialGroup,value));setSpecialOpen(false);}}/><div className="modal-bottom"><button className="button" onClick={()=>setSpecialOpen(false)}>取消</button></div></div></Modal>}
 </div>;
}
