import {useEffect,useMemo,useRef,useState} from 'react';
import {ArrowDown,ArrowUp,ClipboardPaste,Copy,ListOrdered,Undo2,X} from 'lucide-react';
import {Avatar} from './Avatar';
import type {Catalog} from './model';
import {moveCandidate,parseRotationIds} from './rotationIds';

type Props={catalog:Catalog;ids:number[];onChange:(ids:number[])=>void;onUndo?:()=>void};

export function RotationQueue({catalog,ids,onChange,onUndo}:Props) {
 const [manual,setManual]=useState<'copy'|'paste'|null>(null);
 const [notice,setNotice]=useState<{ids:number[];text:string;error:boolean}>();
 const [over,setOver]=useState<number>();
 const drag=useRef<number|null>(null),field=useRef<HTMLTextAreaElement>(null);
 const current=useRef(ids),list=useRef<HTMLOListElement>(null);
 useEffect(()=>{
  current.current=ids;
  setNotice(previous=>previous?.ids===ids?previous:undefined);
 },[ids]);
 useEffect(()=>{if(manual)field.current?.select();},[manual]);
 const say=(text:string,error=false)=>setNotice({ids,text,error});
 const copy=async()=>{
  try{
   await navigator.clipboard.writeText(ids.join(','));
   setManual(null);
   say('已复制 '+ids.length+' 名从者的 ID，可粘贴到 MXU 的“追加名单”。');
  }catch{
   setManual('copy');
   say('浏览器未允许自动复制，请在下方复制已选中的 ID。');
  }
 };
 const fill=(text:string)=>{
  try{
   const parsed=parseRotationIds(text,catalog);
   const next=parsed.length===ids.length&&parsed.every((id,index)=>id===ids[index])?ids:parsed;
   if(next!==ids)onChange(next);
   list.current?.scrollTo({top:0});
   setManual(null);
   setNotice({ids:next,text:'已按粘贴顺序选中 '+next.length+' 名从者，重复 ID 只保留第一次。',error:false});
  }catch(error){
   setManual('paste');
   say((error as Error).message,true);
  }
 };
 const paste=async()=>{
  try{
   const text=await navigator.clipboard.readText();
   if(current.current===ids)fill(text);
  }catch{
   setManual('paste');
   say('浏览器未允许读取剪贴板，请在下方粘贴 ID 列表。');
  }
 };
 const move=(from:number,to:number)=>{
  const next=moveCandidate(ids,from,to);
  if(next!==ids)onChange(next);
 };
 const catalogById=useMemo(()=>new Map(catalog.servants.map(s=>[s.id,s])),[catalog.servants]);
 const resetDrag=()=>{drag.current=null;setOver(undefined);};
 return <aside className="rotation-queue" aria-label="换入顺序"
  onPaste={e=>{if(manual!=='copy'){e.preventDefault();fill(e.clipboardData.getData('text/plain'));}}}>
  <div className="queue-heading">
   <strong><ListOrdered size={17}/>换入顺序 <b>{ids.length}</b></strong>
   <button type="button" disabled={!onUndo} onClick={onUndo}><Undo2 size={14}/>撤销</button>
   <button type="button" disabled={!ids.length} onClick={()=>onChange([])}>清空</button>
  </div>
  <p>越靠前越优先。拖动或点击箭头调整顺序。</p>
  <ol ref={list}>
   {ids.map((id,index)=>{
    const servant=catalogById.get(id),name=servant?.name??'图鉴未收录 #'+id;
    return <li key={id} draggable data-over={over===index}
     onDragStart={e=>{drag.current=index;e.dataTransfer.effectAllowed='move';e.dataTransfer.setData('text/plain',String(id));}}
     onDragOver={e=>{if(drag.current!==null){e.preventDefault();setOver(index);}}}
     onDrop={e=>{if(drag.current!==null){e.preventDefault();move(drag.current,index);}resetDrag();}}
     onDragEnd={resetDrag}>
     <b>{index+1}</b>
     <Avatar item={servant} size="queue-avatar"/>
     <div className="queue-name"><strong title={name}>{name}</strong><small>{servant?.collectionNo?'No.'+servant.collectionNo+' · ':''}ID {id}</small></div>
     <button type="button" aria-label={'上移'+name} disabled={index===0} onClick={()=>move(index,index-1)}><ArrowUp size={16}/></button>
     <button type="button" aria-label={'下移'+name} disabled={index===ids.length-1} onClick={()=>move(index,index+1)}><ArrowDown size={16}/></button>
     <button type="button" aria-label={'移除'+name} onClick={()=>onChange(ids.filter(value=>value!==id))}><X size={16}/></button>
    </li>;
   })}
  </ol>
  {!ids.length&&<div className="queue-empty">勾选候选从者，或粘贴 ID 列表</div>}
  <div className="queue-tools">
   {notice?.ids===ids&&<p role="status" className={notice.error?'queue-error':''}>{notice.text}</p>}
   {manual&&<div className="queue-manual">
    <textarea key={manual} ref={field} aria-label={manual==='copy'?'手动复制 ID 列表':'手动粘贴 ID 列表'}
     readOnly={manual==='copy'} value={manual==='copy'?ids.join(','):undefined} placeholder="例如 100100,100300,100200"/>
    {manual==='paste'&&<button type="button" onClick={()=>fill(field.current?.value??'')}>填入</button>}
    <button type="button" aria-label="关闭手动输入" onClick={()=>{setManual(null);setNotice(undefined);}}><X size={16}/></button>
   </div>}
   <div className="queue-buttons">
    <button type="button" className="button" disabled={!ids.length} onClick={copy}><Copy size={15}/>复制 ID 列表</button>
    <button type="button" className="button" onClick={paste}><ClipboardPaste size={15}/>粘贴填入</button>
   </div>
   <p>粘贴将替换当前名单，可撤销。支持从者 ID 或图鉴编号，用逗号或换行分隔。</p>
  </div>
 </aside>;
}
