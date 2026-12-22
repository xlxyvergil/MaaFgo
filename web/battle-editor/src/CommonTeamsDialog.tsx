import {useCallback,useEffect,useMemo,useRef,useState} from 'react';
import {AlertTriangle,ArrowDownWideNarrow,CalendarDays,CloudDownload,ExternalLink,Globe,Heart,LoaderCircle,RefreshCw,Shield,Sparkles,ThumbsUp,Upload,UserRound,Users} from 'lucide-react';
import {api} from './api';
import {Modal} from './EditorModal';
import type {Catalog,Equip,Servant} from './model';
import {appendCommonTeams,commonTeamDate,commonTeamEquipId,commonTeamEventEnd,commonTeamQuery,GRAND_CLASS_ICONS,readCommonTeamCatalog,readCommonTeamEvents,readCommonTeamEventQuests,readCommonTeamPage} from './commonTeamsModel';
import type {CommonTeam,CommonTeamEvent,CommonTeamEventQuest,CommonTeamEventScope,CommonTeamMember,CommonTeamPage,CommonTeamRegion,CommonTeamRequest,CommonTeamSort} from './commonTeamsModel';
import './commonTeams.css';

type Props={catalog:Catalog;region:CommonTeamRegion;onRegionChange:(region:CommonTeamRegion)=>void;onClose:()=>void;onImport:(teamId:number)=>Promise<boolean>};
type TeamCategory='grand'|'event'|'finale';
const REGION_LABELS:Record<CommonTeamRegion,string>={CN:'国服',JP:'日服'};
const SCOPE_LABELS:Record<CommonTeamEventScope,string>={active:'进行中',all:'全部'};

function EventOption({event,showEnd}:{event:CommonTeamEvent;showEnd:boolean}){
 return <option value={event.id}>{showEnd?`${event.name}（至 ${commonTeamEventEnd(event.endedAt)}）`:event.name}</option>;
}

function eventQuestLabel(quest:CommonTeamEventQuest):string {
 return quest.level==='—'?quest.name:`${quest.name} · Lv.${quest.level}`;
}

function useCommonTeamsDirectory<T>(path:string|null,read:(value:unknown)=>T,fallback:string){
 const [attempt,setAttempt]=useState(0);
 const [result,setResult]=useState<{path:string;attempt:number;data?:T;error?:string}>();
 const current=result?.path===path&&result.attempt===attempt?result:undefined;
 useEffect(()=>{
  if(!path||current)return;
  const controller=new AbortController();
  void api<unknown>(path,'GET',undefined,controller.signal).then(value=>{
   if(!controller.signal.aborted)setResult({path,attempt,data:read(value)});
  }).catch(cause=>{
   if(controller.signal.aborted)return;
   const error=cause instanceof Error&&!(cause instanceof TypeError)&&!(cause instanceof SyntaxError)?cause.message||fallback:fallback;
   setResult({path,attempt,error});
  });
  return()=>controller.abort();
 },[path,attempt,current,read,fallback]);
 return {data:current?.data,error:current?.error,loading:path!==null&&!current,retry:()=>setAttempt(value=>value+1)};
}

export function Portrait({src,label,kind='servant'}:{src?:string|null;label:string;kind?:'servant'|'equip'|'class'}){
 const [failed,setFailed]=useState(false);useEffect(()=>setFailed(false),[src]);
 return <span className={`common-team-image ${kind}`} title={label}>{src&&!failed?<img src={src} alt={label} loading="lazy" draggable={false} onError={()=>setFailed(true)}/>:kind==='class'?<Shield size={27} aria-label={label}/>:<span className="common-team-image-fallback" aria-label={label}>{kind==='equip'?'◇':label==='空位'?'—':'?'}</span>}</span>;
}

export type RosterMark={tone:'missing'|'confirm'|'substitute';label:string};

/** Catalog lookups shared by every common-team roster view. */
export function useCommonTeamLookups(catalog:Catalog){
 const servants=useMemo(()=>new Map(catalog.servants.flatMap(item=>[[item.id,item] as const,...(item.aliases??[]).map(alias=>[Number(alias),item] as const)])),[catalog.servants]);
 const equips=useMemo(()=>new Map(catalog.equips.map(item=>[item.id,item])),[catalog.equips]);
 const bondOwners=useMemo(()=>new Map(catalog.equips.filter(equip=>equip.filters?.bondOwner).map(equip=>[equip.filters!.bondOwner!,equip.id])),[catalog.equips]);
 return {servants,equips,bondOwners};
}

/** `className` lets a caller tone a slot down or up, e.g. the AI preview's unchanged workshop members. */
export function RosterSlot({member,position,servants,equips,bondOwners,grandRows,mark,className=''}:{member:CommonTeamMember|null;position:number;servants:Map<number,Servant>;equips:Map<number,Equip>;bondOwners:Map<number,number>;grandRows:boolean;mark?:RosterMark;className?:string}){
 const servant=member?servants.get(member.svtId):undefined;
 const name=member?(servant?.name||(member.svtId?`从者 #${member.svtId}`:member.support?'仅礼装助战':'未指定从者')):'空位';
 const effect=member?.bondEffect==='np50'?'NP50%':member?.bondEffect==='original'?'原始效果':'效果不限';
 return <li className={`common-team-slot ${member?'':'empty'} ${className}`} aria-label={`位置 ${position}：${name}${member?.support?'，助战':''}`}>
  <div className="common-team-face"><Portrait src={servant?.image} label={name}/>{member?.support&&<span className="common-team-support">助战</span>}{member?.grandSvt&&<span className="common-team-grand" title="冠位从者" aria-label="冠位从者">冠</span>}{mark&&<span className={`chip ai-team-mark ${mark.tone==='substitute'?'':'amber'}`} title={mark.label}>{mark.label}</span>}</div>
  <span className="common-team-servant-name" title={name}>{name}</span>
  <div className="common-team-equip-stack">{([0,...(grandRows?[1,2]:[])] as (0|1|2)[]).map(index=>{
   const active=index===0||member?.grandSvt===true,record=member?.equips[index];
   const id=member?commonTeamEquipId(member,index,bondOwners,servant?.id??member.svtId):0,equip=equips.get(id);
   const role=['主礼装','羁绊礼装','追加礼装'][index],bond=index===1&&member?.grandSvt===true;
   const equipName=id?(equip?.name??`礼装 #${id}`):bond?'羁绊礼装':'未指定礼装';
   const label=`${role}：${equipName}${bond?` · ${effect}`:''}${record?.lv?` · Lv.${record.lv}`:''}${record?.limitBreak===true?' · 满破':record?.limitBreak===false?' · 未满破':''}`;
   return <div key={index} className={`common-team-equip-slot ${active?'':'inactive'} ${bond?'bond':''}`} aria-hidden={!active||undefined} title={label} aria-label={active?label:undefined}>
    {id?<Portrait kind="equip" src={equip?.image} label={equipName}/>:bond?<span className="common-team-bond-placeholder"><Heart size={13}/><span>羁绊礼装</span></span>:<span className="common-team-no-equip">—</span>}
    {grandRows&&active&&<span className="common-team-equip-role" aria-hidden="true">{index+1}</span>}
    {record?.limitBreak===true&&<span className="common-team-equip-mlb" aria-label="满破">◆</span>}
    {bond&&<span className={`common-team-bond-effect ${member?.bondEffect==='np50'?'np50':''}`}>{effect}</span>}
   </div>;
  })}</div>
 </li>;
}

function TeamCard({team,servants,equips,bondOwners,importing,blocked,onImport}:{team:CommonTeam;servants:Map<number,Servant>;equips:Map<number,Equip>;bondOwners:Map<number,number>;importing:boolean;blocked:boolean;onImport:()=>void}){
 const grandRows=team.servants.some(member=>member?.grandSvt);
 return <li className={`common-team-card ${importing?'importing':''}`}>
  <div className="common-team-card-heading"><div><h3 title={team.name}>{team.name}</h3><span className="common-team-author"><UserRound size={12} aria-hidden="true"/><span title={team.author}>{team.author}</span><code>#{team.id}</code></span></div><span className="common-team-votes" title={`${team.upvotes} 个赞，${team.downvotes} 个踩`}><ThumbsUp size={14} aria-hidden="true"/>{team.upvotes}</span></div>
  <ol className="common-team-roster">{team.servants.map((member,index)=><RosterSlot key={index} member={member} position={index+1} servants={servants} equips={equips} bondOwners={bondOwners} grandRows={grandRows}/>)}</ol>
  {grandRows&&<p className="common-team-equip-legend">礼装 1 主礼装 · 2 羁绊 · 3 追加</p>}
  <div className="common-team-card-footer"><div className="common-team-metadata"><span><Sparkles size={13} aria-hidden="true"/>{team.turnCount===null?'回合未记录':`${team.turnCount} 回合`}</span><span><CalendarDays size={13} aria-hidden="true"/>{commonTeamDate(team.createdAt)}</span></div><button type="button" className="button primary common-team-import" disabled={blocked} aria-label={`导入 ${team.name}，Chaldea 队伍 ${team.id}`} onClick={onImport}>{importing?<LoaderCircle size={15} className="common-teams-spinner"/>:<Upload size={15}/>}<span>{importing?'正在导入…':'导入'}</span></button></div>
 </li>;
}

export function CommonTeamsDialog({catalog,region,onRegionChange,onClose,onImport}:Props){
 const [category,setCategory]=useState<TeamCategory>('grand');
 const [scope,setScope]=useState<CommonTeamEventScope>('active');
 const [grandClassId,setGrandClassId]=useState(''),[grandQuestId,setGrandQuestId]=useState('');
 const [finaleSpot,setFinaleSpot]=useState(''),[finaleLevel,setFinaleLevel]=useState('');
 const [eventId,setEventId]=useState(''),[eventQuestId,setEventQuestId]=useState('');
 const [sort,setSort]=useState<CommonTeamSort>('upvotes');
 const [teams,setTeams]=useState<CommonTeam[]>([]),[page,setPage]=useState<CommonTeamPage|null>(null),[loading,setLoading]=useState(false),[listError,setListError]=useState(''),[importError,setImportError]=useState(''),[importing,setImporting]=useState<number|null>(null),[attempt,setAttempt]=useState(0);
 const mounted=useRef(false),generation=useRef(0),request=useRef<AbortController|null>(null),pending=useRef(false),importPending=useRef(false);
 const {servants,equips,bondOwners}=useCommonTeamLookups(catalog);
 const local=useCommonTeamsDirectory(category!=='event'?'/common-teams/catalog':null,readCommonTeamCatalog,'无法读取副本目录，请点击“重试”。');
 const readEvents=useCallback((value:unknown)=>readCommonTeamEvents(value,region,scope),[region,scope]);
 const events=useCommonTeamsDirectory(category==='event'?`/common-teams/events?${new URLSearchParams({region,scope})}`:null,readEvents,'未能连接 Chaldea 获取活动目录，请检查网络后点击“重试”。');
 const selectedEvent=events.data?.find(item=>item.id===eventId);
 const limitedEvents=events.data?.filter(item=>!item.permanent)??[],permanentEvents=events.data?.filter(item=>item.permanent)??[];
 const readFreeQuests=useCallback((value:unknown)=>readCommonTeamEventQuests(value,eventId,region),[eventId,region]);
 const free=useCommonTeamsDirectory(selectedEvent?`/common-teams/event-quests?${new URLSearchParams({eventId,region})}`:null,readFreeQuests,'未能获取所选活动的 Free 本，请检查网络后点击“重试”。');
 const directory=local.data;
 const classId=grandClassId||directory?.classes.find(item=>directory.quests.some(quest=>quest.classId===item.id))?.id||'';
 const grandQuests=directory?.quests.filter(item=>item.classId===classId)??[];
 const grandQuest=grandQuests.find(item=>item.id===grandQuestId)??grandQuests[0];
 const eventQuest=free.data?.find(item=>item.id===eventQuestId);
 const spots=[...new Set(directory?.finale.map(item=>item.spot))];
 const spot=finaleSpot||spots[0];
 const finaleQuests=directory?.finale.filter(item=>item.spot===spot)??[];
 const finaleQuest=finaleQuests.find(item=>item.label===finaleLevel)??finaleQuests[0];
 const questId=(category==='grand'?grandQuest:category==='finale'?finaleQuest:eventQuest)?.id??'';
 const questName=category==='grand'?grandQuest?.label:category==='finale'?
  finaleQuest&&`${spot}　${finaleQuest.label}`:eventQuest&&eventQuestLabel(eventQuest);
 const queryEventId=selectedEvent?.id,queryRegion=queryEventId?region:undefined;
 const source=category!=='event'?local:selectedEvent?free:events;
 const emptySelection=category==='finale'?'当前编辑器未提供终章追忆战目录，无法查询队伍。请更新 MaaFGO 后重新启动编辑器。':
  category==='grand'?'请选择副本':!events.data?.length?(scope==='active'?`${REGION_LABELS[region]}当前没有可查询 Free 本的进行中活动，可切换到“全部”查看`:'Chaldea 暂无可查询的活动'):!selectedEvent?'请选择活动名':!free.data?.length?'这个活动暂时没有 Free 本':'请选择 Free 本';

 useEffect(()=>{mounted.current=true;return()=>{mounted.current=false;generation.current++;request.current?.abort();};},[]);

 useEffect(()=>{
  request.current?.abort();const sequence=++generation.current;pending.current=false;
  setTeams([]);setPage(null);setListError('');setImportError('');
  if(!questId){setLoading(false);return;}
  const controller=new AbortController();request.current=controller;pending.current=true;setLoading(true);
  const query={questId,eventId:queryEventId,region:queryRegion,sort,offset:0};
  void api(commonTeamQuery(query),'GET',undefined,controller.signal).then(value=>{
   if(!mounted.current||controller.signal.aborted||sequence!==generation.current)return;
   const result=readCommonTeamPage(value,query);setTeams(appendCommonTeams([],result.teams));setPage(result);
  }).catch(cause=>{if(mounted.current&&!controller.signal.aborted&&sequence===generation.current)setListError((cause as Error).message||'无法连接 Chaldea，队伍列表尚未获取。请检查网络后点击“重试”。');}).finally(()=>{
   if(mounted.current&&!controller.signal.aborted&&sequence===generation.current){pending.current=false;setLoading(false);}
  });
  return()=>controller.abort();
 },[questId,queryEventId,queryRegion,sort,attempt]);

 const loadMore=async()=>{
  if(pending.current||importPending.current||!page?.hasMore||page.nextOffset===null)return;
  const query:CommonTeamRequest={questId,eventId:queryEventId,region:queryRegion,sort,offset:page.nextOffset},sequence=generation.current,controller=new AbortController();
  request.current=controller;pending.current=true;setLoading(true);setListError('');
  try{
   const value=await api(commonTeamQuery(query),'GET',undefined,controller.signal);
   if(!mounted.current||controller.signal.aborted||sequence!==generation.current)return;
   const result=readCommonTeamPage(value,query);setTeams(current=>appendCommonTeams(current,result.teams));setPage(result);
  }catch(cause){if(mounted.current&&!controller.signal.aborted&&sequence===generation.current)setListError((cause as Error).message||'没有获取到更多队伍，已保留当前列表。请检查网络后点击“重试”。');}
  finally{if(mounted.current&&!controller.signal.aborted&&sequence===generation.current){pending.current=false;setLoading(false);}}
 };
 const changingFilter=()=>{request.current?.abort();generation.current++;pending.current=false;setLoading(false);setTeams([]);setPage(null);setListError('');setImportError('');};
 const selectCategory=(value:TeamCategory)=>{
  if(importPending.current||value===category)return;
  changingFilter();setCategory(value);
 };
 const selectClass=(id:string)=>{
  if(importPending.current||id===classId)return;
  changingFilter();setGrandClassId(id);setGrandQuestId('');
 };
 // 区服和范围都会换掉活动目录，原来选中的活动与 Free 本不再有效。
 const selectRegion=(value:CommonTeamRegion)=>{
  if(importPending.current||value===region)return;
  changingFilter();setEventId('');setEventQuestId('');onRegionChange(value);
 };
 const selectScope=(value:CommonTeamEventScope)=>{
  if(importPending.current||value===scope)return;
  changingFilter();setEventId('');setEventQuestId('');setScope(value);
 };
 const selectEvent=(id:string)=>{
  if(importPending.current||id===eventId)return;
  changingFilter();setEventId(id);setEventQuestId('');
 };
 const importTeam=async(id:number)=>{
  if(importPending.current||pending.current)return;importPending.current=true;setImporting(id);setImportError('');
  try{const accepted=await onImport(id);if(mounted.current&&!accepted)setImportError('未切换方案，当前编辑内容已保留。请处理当前草稿的问题后重新导入。');}
  catch(cause){if(mounted.current)setImportError(`导入失败：${(cause as Error).message||'请检查网络后重试。'}`);}
  finally{importPending.current=false;if(mounted.current)setImporting(null);}
 };
 const locked=importing!==null,blocked=locked||loading;
 const retryList=()=>{if(page?.hasMore)void loadMore();else setAttempt(value=>value+1);};

 return <Modal title="常用队伍" wide onClose={()=>{if(!importPending.current)onClose();}} closeDisabled={locked}>
  <section className="common-teams-dialog" aria-label="查找 Chaldea 共享队伍" aria-busy={source.loading||loading||locked}>
   <div className="common-teams-intro"><Globe size={17} aria-hidden="true"/><span>Chaldea 共享队伍<span className="common-teams-intro-dot">·</span>可导入编队与战斗行动</span></div>
   <div className="common-teams-category" role="group" aria-label="队伍分类">
    <button type="button" aria-pressed={category==='grand'} disabled={locked} onClick={()=>selectCategory('grand')}>冠位戴冠战</button>
    <button type="button" aria-pressed={category==='event'} disabled={locked} onClick={()=>selectCategory('event')}>活动</button>
    <button type="button" aria-pressed={category==='finale'} disabled={locked} onClick={()=>selectCategory('finale')}>终章追忆战</button>
   </div>
   {(category==='event'||(category==='grand'?directory:finaleQuest))&&
    <div className="common-teams-filters">
     {category==='grand'&&directory&&<>
      <div className="common-teams-class-label"><span>冠位职介</span><small>GRAND CLASS</small></div>
      <div className="common-teams-classes" aria-label="冠位职介筛选">{directory.classes.map(item=><button type="button" className={classId===item.id?'selected':''} disabled={locked||!directory.quests.some(quest=>quest.classId===item.id)} key={item.id} aria-pressed={classId===item.id} onClick={()=>selectClass(item.id)}><Portrait kind="class" src={catalog.uiAssets?.classes?.[GRAND_CLASS_ICONS[item.id]??item.id]} label=""/><span>{item.label}</span></button>)}</div>
     </>}
     {category==='event'&&<div className="common-teams-event-switches">
      <div className="common-teams-segment" role="group" aria-label="区服">{(['CN','JP'] as const).map(value=><button type="button" key={value} aria-pressed={region===value} disabled={locked} title={value==='CN'?'国服含 B 服与各渠道服':undefined} onClick={()=>selectRegion(value)}>{REGION_LABELS[value]}</button>)}</div>
      <div className="common-teams-segment" role="group" aria-label="活动范围">{(['active','all'] as const).map(value=><button type="button" key={value} aria-pressed={scope===value} disabled={locked} onClick={()=>selectScope(value)}>{SCOPE_LABELS[value]}</button>)}</div>
     </div>}
     <div className={`common-teams-query-row ${category!=='grand'?'event':''}`}>
      {category==='grand'?
       <label className="field common-teams-quest"><span>冠位战副本</span><select value={questId} disabled={locked} onChange={event=>{changingFilter();setGrandQuestId(event.target.value);}}>{grandQuests.map(item=><option key={item.id} value={item.id}>{item.label}{item.difficulty&&!item.label.includes(item.difficulty)?` · ${item.difficulty}`:''}</option>)}</select></label>:category==='finale'?<>
       <label className="field common-teams-event"><span>终章地点</span><select value={spot} title={spot} disabled={locked} onChange={event=>{changingFilter();setFinaleSpot(event.target.value);}}>
        {spots.map(name=><option key={name} value={name}>{name}</option>)}
       </select></label>
       <label className="field common-teams-quest"><span>追忆战难度</span><select value={finaleQuest?.label} disabled={locked} onChange={event=>{changingFilter();setFinaleLevel(event.target.value);}}>
        {finaleQuests.map(item=><option key={item.id} value={item.label}>{item.label}</option>)}
       </select></label>
      </>:<>
       <label className="field common-teams-event"><span>活动名</span><select value={eventId} title={selectedEvent?.name} disabled={locked||!events.data?.length} onChange={event=>selectEvent(event.target.value)}>
        <option value="" disabled>{events.loading?'正在读取活动…':'请选择活动'}</option>
        {scope==='active'?<>
         {limitedEvents.length>0&&<optgroup label="限时活动">{limitedEvents.map(item=><EventOption key={item.id} event={item} showEnd/>)}</optgroup>}
         {permanentEvents.length>0&&<optgroup label="常驻活动">{permanentEvents.map(item=><EventOption key={item.id} event={item} showEnd={false}/>)}</optgroup>}
        </>:events.data?.map(item=><EventOption key={item.id} event={item} showEnd={false}/>)}
       </select></label>
       <label className="field common-teams-quest"><span>Free 本</span><select value={eventQuestId} title={questName} disabled={locked||!free.data?.length} onChange={event=>{changingFilter();setEventQuestId(event.target.value);}}>
        <option value="" disabled>{!selectedEvent?'请先选择活动':free.loading?'正在读取 Free 本…':'请选择副本'}</option>
        {free.data?.map(item=><option key={item.id} value={item.id}>{eventQuestLabel(item)}</option>)}
       </select></label>
      </>}
      <label className="field common-teams-sort"><span><ArrowDownWideNarrow size={14} aria-hidden="true"/>队伍排序</span><select value={sort} disabled={locked||!questId} onChange={event=>{changingFilter();setSort(event.target.value as CommonTeamSort);}}><option value="upvotes">高赞优先</option><option value="created">最新发布</option></select></label>
     </div>
    </div>}
    {questName&&<div className="common-teams-results-heading"><span title={questName}>{questName}</span><small role="status" aria-live="polite">{locked?'正在导入方案…':loading&&!page?'正在联网查询…':page?`已展示 ${teams.length} / ${page.total} 个队伍`:'按点赞数或发布时间查询'}</small></div>}
    <div className="common-teams-results">
     {source.loading&&<div className="common-teams-state" role="status"><LoaderCircle className="common-teams-spinner" size={28}/><strong>{category!=='event'?'正在读取副本目录…':selectedEvent?'正在获取活动 Free 本…':'正在获取 Chaldea 活动…'}</strong></div>}
     {source.error&&<div className="common-teams-state error" role="alert"><AlertTriangle size={28}/><p>{source.error}</p><button type="button" className="button" onClick={source.retry}><RefreshCw size={15}/>重试</button></div>}
     {!source.loading&&!source.error&&!questName&&<div className="common-teams-state"><Users size={30} aria-hidden="true"/><strong>{emptySelection}</strong></div>}
     {importError&&<div className="common-teams-error" role="alert"><AlertTriangle size={17} aria-hidden="true"/><span>{importError}</span></div>}
     {teams.length>0&&<ul className="common-teams-list">{teams.map(team=><TeamCard key={team.id} team={team} servants={servants} equips={equips} bondOwners={bondOwners} importing={importing===team.id} blocked={blocked} onImport={()=>void importTeam(team.id)}/>)}</ul>}
     {listError&&<div className="common-teams-error" role="alert"><AlertTriangle size={17} aria-hidden="true"/><span>{listError}</span><button type="button" className="button" disabled={blocked} onClick={retryList}><RefreshCw size={14}/>重试</button></div>}
     {loading&&!page&&<div className="common-teams-state"><LoaderCircle className="common-teams-spinner" size={30}/><strong>正在获取 Chaldea 队伍…</strong><p>每次最多获取 12 个队伍</p></div>}
     {!loading&&!listError&&page&&teams.length===0&&<div className="common-teams-state"><Users size={34} aria-hidden="true"/><strong>{page.hasMore?'这一页没有可展示的队伍':page.total?'暂时没有可展示的队伍':'这个副本暂时没有共享队伍'}</strong><p>{page.hasMore?'可以点击下方“加载更多队伍”，继续读取下一页。':'可以选择其他副本，或稍后再试。'}</p>{!page.hasMore&&<button type="button" className="button" disabled={locked} onClick={()=>setAttempt(value=>value+1)}><RefreshCw size={15}/>重新查询</button>}</div>}
     {page&&(teams.length>0||page.hasMore)&&!listError&&<div className="common-teams-pagination">{page.hasMore?<button type="button" className="button common-teams-load-more" disabled={blocked} onClick={()=>void loadMore()}>{loading?<LoaderCircle size={16} className="common-teams-spinner"/>:<CloudDownload size={16}/>}<span>{loading?'正在加载更多…':'加载更多队伍'}</span><small>每次最多 12 个</small></button>:<span>已展示全部队伍</span>}</div>}
    </div>
   <footer className="common-teams-footer">
    <p className="common-teams-footer-hint"><Shield size={14} aria-hidden="true"/><span>导入后会进入编辑器草稿并检查方案；确认编队与行动后再保存。</span></p>
    <p className="common-teams-credit"><span>感谢</span><a href="https://chaldea.center/" target="_blank" rel="noopener noreferrer" aria-label="Chaldea 官网（新标签页）">Chaldea<ExternalLink size={12} aria-hidden="true"/></a><span>开发者与分享队伍的各位御主。</span></p>
   </footer>
  </section>
 </Modal>;
}
