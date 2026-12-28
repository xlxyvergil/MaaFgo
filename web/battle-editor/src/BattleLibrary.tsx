import {useEffect,useId,useLayoutEffect,useMemo,useRef,useState} from 'react';
import {AlertTriangle,ArrowDownWideNarrow,ArrowUpWideNarrow,BookOpen,Copy,ExternalLink,FolderOpen,Info,LoaderCircle,Plus,RefreshCw,Search,Star,Trash2,Upload} from 'lucide-react';
import {Modal} from './EditorModal';
import type {Catalog,Servant} from './model';
import {BATTLE_LIBRARY_SORT_OPTIONS,battleLibraryTimeText,battleLibraryTitle,changeBattleLibrarySort,filterAndSortBattleLibrary,loadBattleLibraryPreferences,saveBattleLibraryPreferences} from './battleLibraryModel';
import type {BattleLibraryItem,BattleLibrarySortKey,DraftLibraryItem} from './battleLibraryModel';
import './battleLibrary.css';
import {turnCountText} from './turnSummary';

export type BattleLibraryProps={
 catalog:Catalog;battles:BattleLibraryItem[];draftCount:number;battleDirectory?:string;busy?:boolean;loading?:boolean;listError?:string;warning?:string;
 query:string;onQuery:(value:string)=>void;onClose:()=>void;
 onOpen:(name:string)=>Promise<unknown>;onCopy:(name:string)=>Promise<unknown>;onNew:()=>Promise<unknown>;
 onImport:()=>void;onDrafts:()=>void;onRefresh:()=>Promise<void>;
 onFavorite:(name:string,favorite:boolean)=>Promise<{name:string;favorite:boolean}>;
 onDelete:(name:string,expectedHash:string)=>Promise<void>;
};

function LibraryAvatar({servant}:{servant?:Servant}){
 const [failed,setFailed]=useState(false);useEffect(()=>setFailed(false),[servant?.image]);
 return <span className="avatar small" title={servant?.name}>{servant?.image&&!failed?<img src={servant.image} alt={servant.name} loading="lazy" onError={()=>setFailed(true)}/>:<span>{servant?.name?.slice(0,1)||'◇'}</span>}</span>;
}

function DeleteBattleDialog({item,onCancel,onDelete}:{item:BattleLibraryItem;onCancel:()=>void;onDelete:()=>void}){
 const title=battleLibraryTitle(item);
 const dialog=useRef<HTMLDialogElement>(null),id=useId();
 useLayoutEffect(()=>{
  const element=dialog.current!;
  element.showModal();
  return ()=>element.close();
 },[]);
 return <dialog ref={dialog} className="battle-delete-dialog" aria-labelledby={id} aria-describedby={`${id}-file ${id}-message`}
  onCancel={onCancel} onKeyDown={event=>event.stopPropagation()}>
  <header><Trash2 size={20} aria-hidden="true"/><h1 id={id}>确认删除方案？</h1></header>
  <div className="modal-content">
   <div className="battle-delete-file" id={`${id}-file`}><strong>{title}</strong>{title!==item.name&&<span>{item.name}</span>}</div>
   <p id={`${id}-message`}>删除后，使用此文件的任务需要重新选择方案。草稿会保留，原文件将备份到 <bdi>config/BattleEditor/backups</bdi>。</p>
  </div>
  <div className="modal-bottom">
   <button type="button" className="button" autoFocus onClick={onCancel}>取消</button>
   <button type="button" className="button battle-delete-confirm" onClick={onDelete}><Trash2 size={16}/>确认删除</button>
  </div>
 </dialog>;
}

export function BattleLibrary({catalog,battles,draftCount,battleDirectory,busy=false,loading,listError,warning,query,onQuery,onClose,onOpen,onCopy,onNew,onImport,onDrafts,onRefresh,onFavorite,onDelete}:BattleLibraryProps){
 const [preferences,setPreferences]=useState(loadBattleLibraryPreferences),[error,setError]=useState(''),[action,setAction]=useState(''),[favorites,setFavorites]=useState<Set<string>>(()=>new Set());
 const [deleting,setDeleting]=useState<(BattleLibraryItem&{hash:string})|null>(null);
 const mounted=useRef(false),actionPending=useRef(false),favoritePending=useRef(new Set<string>());
 useEffect(()=>{mounted.current=true;return()=>{mounted.current=false;};},[]);
 useEffect(()=>{saveBattleLibraryPreferences(preferences);},[preferences]);
 const rows=useMemo(()=>filterAndSortBattleLibrary(battles,query,preferences),[battles,query,preferences]);
 const servants=useMemo(()=>new Map(catalog.servants.flatMap(servant=>[[servant.id,servant] as const,...(servant.aliases??[]).map(alias=>[Number(alias),servant] as const)])),[catalog.servants]);
 const locked=busy||!!action;
 const run=async(name:string,operation:()=>Promise<unknown>)=>{
  if(actionPending.current||busy||(name==='refresh'&&favoritePending.current.size))return;
  actionPending.current=true;setAction(name);setError('');
  try{const result=await operation();if(mounted.current&&result===false)setError('方案未切换，当前编辑内容已保留。请处理提示后重试。');}
  catch(cause){if(mounted.current)setError((cause as Error).message||'方案操作未完成，请刷新方案库后重试。');}
  finally{actionPending.current=false;if(mounted.current)setAction('');}
 };
 const toggleFavorite=async(item:BattleLibraryItem)=>{
  if(favoritePending.current.has(item.name)||actionPending.current||busy)return;
  const next=item.favorite!==true;favoritePending.current.add(item.name);setFavorites(new Set(favoritePending.current));setError('');
  try{
   const result=await onFavorite(item.name,next);
   if(result.name!==item.name||result.favorite!==next)throw new Error('收藏结果与所选方案不一致，请刷新方案库后重试。');
  }catch(cause){if(mounted.current)setError(`收藏未更新：${(cause as Error).message||'请检查本地编辑服务后重试。'}`);}
  finally{favoritePending.current.delete(item.name);if(mounted.current)setFavorites(new Set(favoritePending.current));}
 };
 const requestDelete=(item:BattleLibraryItem)=>{
  if(actionPending.current||favoritePending.current.has(item.name)||busy)return;
  if(!item.hash){setError(`无法核对“${item.name}”的文件内容，未删除。请在 config/Battle 中检查该文件，再点击方案库“刷新”重试。`);return;}
  setError('');
  setDeleting({...item,hash:item.hash});
 };
 const directionLabel=preferences.sortKey==='name'?(preferences.direction==='asc'?'名称 A → Z':'名称 Z → A'):(preferences.direction==='desc'?'最新在前':'最早在前');

 return <Modal title="方案库" wide closeDisabled={locked} onClose={()=>{if(!actionPending.current&&!busy)onClose();}}>
  <section className="battle-library-body" aria-label="本地方案库">
   <div className="library-toolbar">
    <label className="search-field"><Search size={18}/><input value={query} onChange={event=>onQuery(event.target.value)} placeholder="搜索队名或文件名" aria-label="搜索方案"/></label>
    <button type="button" className="button" disabled={locked} onClick={onDrafts}><BookOpen size={16}/>草稿 {draftCount}</button>
    <button type="button" className="button" disabled={locked} onClick={onImport}><Upload size={16}/>导入</button>
    <button type="button" className="button primary" disabled={locked} onClick={()=>void run('new',onNew)}><Plus size={16}/>新建方案</button>
   </div>
   <div className="battle-library-order">
    <label><span>排序</span><select aria-label="方案排序" value={preferences.sortKey} onChange={event=>setPreferences(previous=>changeBattleLibrarySort(previous,event.target.value as BattleLibrarySortKey))}>{BATTLE_LIBRARY_SORT_OPTIONS.map(option=><option value={option.key} key={option.key}>{option.label}</option>)}</select></label>
    <button type="button" className="button battle-library-direction" aria-label={`切换排序方向，当前${directionLabel}`} title="切换升序 / 降序" onClick={()=>setPreferences(previous=>({...previous,direction:previous.direction==='asc'?'desc':'asc'}))}>{preferences.direction==='desc'?<ArrowDownWideNarrow size={15}/>:<ArrowUpWideNarrow size={15}/>}<span>{directionLabel}</span></button>
    <span className="battle-library-count"><Star size={12} aria-hidden="true"/>收藏优先<span>·</span>{rows.length} / {battles.length} 个方案</span>
   </div>
   {listError&&<div className="battle-library-message error" role="alert">{listError}</div>}
   {warning&&<div className="battle-library-message warning" role="status"><AlertTriangle size={16}/><span>{warning}</span></div>}
   {error&&<div className="battle-library-message error" role="alert"><AlertTriangle size={16}/><span>{error}</span></div>}
   <div className="library-list">
    {rows.map(item=>{
     const title=battleLibraryTitle(item),favorited=item.favorite===true,pending=favorites.has(item.name);
     return <div className={`library-item ${item.error?'damaged ':''}${favorited?'battle-library-favorited':''}`} key={item.name}>
      <div className="library-portraits">{(item.servants??[]).slice(0,3).map((id,index)=><LibraryAvatar key={index} servant={servants.get(id??0)}/>)}</div>
      <div className="library-info"><h3 title={title}>{title}</h3><span>{item.error?String(item.error):`${item.name} · ${turnCountText(item.turnCount??0,item.extraTurnCount)} · ${battleLibraryTimeText(item,preferences.sortKey)}`}</span></div>
      <button type="button" className="icon battle-library-delete" title="删除方案" aria-label={`删除方案 ${item.name}`} disabled={locked||pending} onClick={()=>requestDelete(item)}>{action===`delete:${item.name}`?<LoaderCircle size={18} className="battle-library-spinner"/>:<Trash2 size={18}/>}</button>
      <button type="button" className={`icon battle-library-favorite ${favorited?'active':''}`} aria-label={`${favorited?'取消收藏':'收藏'} ${title}`} aria-pressed={favorited} aria-busy={pending||undefined} title={pending?'正在保存收藏…':favorited?'取消收藏':'收藏方案并置顶'} disabled={locked||pending} onClick={()=>void toggleFavorite(item)}>{pending?<LoaderCircle size={19} className="battle-library-spinner"/>:<Star size={20} fill={favorited?'currentColor':'none'}/>}</button>
      <button type="button" className="icon battle-library-copy" title="复制到新草稿" aria-label={`复制 ${title}`} disabled={locked||!!item.error} onClick={()=>void run(`copy:${item.name}`,()=>onCopy(item.name))}><Copy size={17}/></button>
      <button type="button" className="button battle-library-open" disabled={locked||!!item.error} onClick={()=>void run(`open:${item.name}`,()=>onOpen(item.name))}>打开 <ExternalLink size={14}/></button>
     </div>;
    })}
    {loading?<div className="large-empty" role="status"><LoaderCircle className="battle-library-spinner" size={24}/>正在读取本地方案…</div>:!listError&&!rows.length&&<div className="large-empty"><FolderOpen size={35}/><h3>{battles.length?'没有匹配的方案':'还没有本地战斗方案'}</h3><p>{battles.length?'可以调整搜索内容后重试。':'新建编队，或导入已有 Chaldea JSON。'}</p>{query&&<button type="button" className="button" onClick={()=>onQuery('')}>清除搜索</button>}</div>}
   </div>
   <div className="modal-bottom"><span className="muted">{battleDirectory}</span><button type="button" className="text-button" disabled={locked||favorites.size>0} onClick={()=>void run('refresh',onRefresh)}><RefreshCw size={14} className={action==='refresh'?'battle-library-spinner':''}/>刷新</button></div>
  </section>
  {deleting&&<DeleteBattleDialog item={deleting} onCancel={()=>setDeleting(null)} onDelete={()=>{
   const {name,hash}=deleting;
   setDeleting(null);
   void run(`delete:${name}`,()=>onDelete(name,hash));
  }}/>}
 </Modal>;
}

const draftTime=new Intl.DateTimeFormat('zh-CN',{month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit'});
function draftDescription(item:DraftLibraryItem,currentId:string){
 const title=item.title||item.sourceName||'未命名草稿';
 const date=Date.parse(item.savedAt??'');
 const detail=item.error?`${item.error} · ${item.id}.json`:
  `${item.id===currentId?'当前窗口 · ':''}${Number.isFinite(date)?draftTime.format(date):'时间未记录'} · 来源 ${item.sourceName||'新建'} · 版本 ${item.revision}`;
 return {title,detail};
}

export function DraftLibrary({drafts,currentId,busy,loading,listError,onClose,onRefresh,onRestore,onDelete}:{
 drafts:DraftLibraryItem[];currentId:string;busy:boolean;loading:boolean;listError:string;
 onClose:()=>void;onRefresh:()=>Promise<void>;onRestore:(id:string)=>Promise<void>;onDelete:(id:string,hash:string)=>Promise<void>;
}){
 const [pending,setPending]=useState(false),[error,setError]=useState('');
 const locked=busy||pending;
 const run=async(operation:()=>Promise<void>)=>{
  if(locked)return;
  setError('');setPending(true);
  try{await operation();}
  catch(cause){setError((cause as Error).message||'草稿操作未完成，请点击“刷新”后重试。');}
  finally{setPending(false);}
 };
 return <Modal title="恢复编辑草稿" wide closeDisabled={locked} onClose={onClose}>
  <div className="modal-content">
   <div className="draft-toolbar">
    <div className="hint"><Info size={15}/><span>每个窗口使用独立草稿，恢复会创建新的编辑会话。点击垃圾桶直接删除草稿，不影响正式方案。</span></div>
    <button type="button" className="text-button" disabled={locked} onClick={()=>void run(onRefresh)}><RefreshCw size={14}/>刷新</button>
   </div>
   {(error||listError)&&<div role="alert" className="battle-library-message error">{error||listError}</div>}
   <div className="draft-list">
    {drafts.map(item=>{
     const {title,detail}=draftDescription(item,currentId);
     return <div className={`library-item ${item.error?'damaged':''}`} key={item.id}>
      <div className="library-info"><h3>{title}</h3><span>{detail}</span></div>
      <button type="button" className="icon battle-library-delete" title="删除草稿" aria-label={`删除草稿 ${title}，${detail}`} disabled={locked} onClick={()=>{
       const {id,hash}=item;
       if(!hash){
        setError(item.error?`无法核对草稿“${item.id}.json”的内容，未删除。请在 config/BattleEditor/drafts 中检查该文件，再点击“刷新”重试。`:'当前编辑器服务未提供草稿版本校验信息，无法删除。请保存编辑内容，点击“停止服务”后重新启动编辑器再试。');
        return;
       }
       void run(()=>onDelete(id,hash));
      }}><Trash2 size={18}/></button>
      <button type="button" className="button" disabled={locked||!!item.error} onClick={()=>void run(()=>onRestore(item.id))}>恢复草稿</button>
     </div>;
    })}
    {loading?<p role="status">正在读取历史草稿…</p>:!listError&&!drafts.length&&<div className="large-empty"><BookOpen size={32}/><h3>暂无可恢复草稿</h3></div>}
   </div>
  </div>
 </Modal>;
}
