import {useEffect,useRef,useState} from 'react';
import {ChevronDown,ChevronUp,Copy,Info,Plus,Trash2} from 'lucide-react';
import type {Json,Turn} from './model';
import {isAutoAttackCard} from './attackCards';
import {canMoveTurn,extraTurnsOf} from './extraTurns';
import type {TurnEdit,TurnPosition} from './extraTurns';

interface TurnSidebarProps {
 turns:Turn[];
 active:TurnPosition;
 onSelect:(at:TurnPosition)=>void;
 onEdit:(edit:TurnEdit)=>void;
}

export function TurnSidebar({turns,active,onSelect,onEdit}:TurnSidebarProps) {
 const list=useRef<HTMLDivElement>(null);
 const [drag,setDrag]=useState<TurnPosition|null>(null);
 const [drop,setDrop]=useState<TurnPosition|null>(null);
 const clearDrag=()=>{setDrag(null);setDrop(null);};
 const extraCount=turns.reduce((sum,turn)=>sum+extraTurnsOf(turn).length,0);
 useEffect(()=>{
  const panel=list.current,card=panel?.querySelector<HTMLElement>('.turn-card.active');
  if(!panel||!card)return;
  const reveal=()=>{
   const box=panel.getBoundingClientRect(),item=card.getBoundingClientRect();
   panel.scrollBy({
    left:Math.min(0,item.left-box.left)+Math.max(0,item.right-box.right),
    top:Math.min(0,item.top-box.top)+Math.max(0,item.bottom-box.bottom),
   });
  };
  reveal();
  window.addEventListener('resize',reveal);
  return ()=>window.removeEventListener('resize',reveal);
 },[active.parent,active.extra,turns.length,extraCount]);

 const card=(at:TurnPosition,actions:Json[],count:number)=>{
  const {parent,extra}=at,selected=parent===active.parent&&extra===active.extra;
  const label=`第 ${parent+1} 回合`,name=extra===null?label:`额外回合 ${extra+1}`;
  const fullName=extra===null?label:`${label}的${name}`;
  const skills=actions.filter(a=>a?.type==='skill').length;
  const cards=actions.find(a=>a?.type==='attack')?.attacks?.filter((c:Json)=>!isAutoAttackCard(c)).length??0;
  const index=extra??parent;
  const moveBy=(n:number)=>onEdit({kind:'move',at,to:extra===null?{parent:parent+n,extra:null}:{parent,extra:extra+n}});
  const validDrop=drag&&canMoveTurn(drag,at);
  const target=drop?.parent===parent&&drop?.extra===extra;
  return <div key={extra??'main'} className={`turn-card${selected?' active':''}${extra===null?'':' extra-turn'}${target?' turn-drop':''}`}
   draggable
   onDragStart={event=>{
    event.dataTransfer.effectAllowed='move';
    event.dataTransfer.setData('text/plain',fullName);
    setDrag(at);
   }}
   onDragEnd={clearDrag}
   onDragOver={event=>{
    if(!validDrop){if(drop)setDrop(null);return;}
    event.preventDefault();event.dataTransfer.dropEffect='move';
    if(!target)setDrop(at);
   }}
   onDrop={event=>{
    event.preventDefault();
    if(drag&&validDrop)onEdit({kind:'move',at:drag,to:at});
    clearDrag();
   }}>
   <button className="turn-select" aria-current={selected?'step':undefined} onClick={()=>onSelect(at)}>
    <span className="turn-node">{extra===null?String(parent+1).padStart(2,'0'):`${parent+1}.${extra+1}`}</span>
    <span><b>{name}</b><small>{skills} 次技能 · {cards} 张出卡</small></span>
   </button>
   <div className="turn-tools">
    <button className="icon" aria-label={`上移${fullName}`} disabled={index===0} onClick={()=>moveBy(-1)}><ChevronUp size={14}/></button>
    <button className="icon" aria-label={`下移${fullName}`} disabled={index===count-1} onClick={()=>moveBy(1)}><ChevronDown size={14}/></button>
    <button className="icon" aria-label={`复制${fullName}`} onClick={()=>onEdit({kind:'duplicate',at})}><Copy size={13}/></button>
    <button className="icon danger" aria-label={`删除${fullName}`} title={extra===null&&extraTurnsOf(turns[parent]).length?'删除此回合及其所有额外回合':`删除${fullName}`} onClick={()=>onEdit({kind:'delete',at})}><Trash2 size={13}/></button>
   </div>
  </div>;
 };
 return <aside className="turn-sidebar">
  <div className="panel-heading"><div><span className="eyebrow">BATTLE PLAN</span><h2>回合列表 <span>{turns.length}</span></h2></div><button className="icon" aria-label="新增回合" onClick={()=>onEdit({kind:'add'})}><Plus size={20}/></button></div>
  <div className="turn-list" ref={list}>
   {turns.map((turn,parent)=>{
    const extras=extraTurnsOf(turn);
    return <div key={parent} className={`turn-group${drag?.parent===parent&&drag.extra===null?' moving-group':''}`}>
     {card({parent,extra:null},turn.entries.map(entry=>entry.raw),turns.length)}
     {extras.length>0&&<div className="turn-children" role="group" aria-label={`第 ${parent+1} 回合的额外回合`}>
      {extras.map((item,extra)=>card({parent,extra},item.actions,extras.length))}
     </div>}
    </div>;
   })}
  </div>
  <button className="add-turn" onClick={()=>onEdit({kind:'add'})}><Plus size={17}/>添加回合</button>
  <div className="sidebar-foot"><Info size={15}/><p>{extraCount?'主回合移动、复制或删除时，会带上所属的额外回合。额外回合只能在同一组内排序。':'每次攻击结束一个回合。脚本结束后，恢复原生默认战斗策略。'}</p></div>
 </aside>;
}
