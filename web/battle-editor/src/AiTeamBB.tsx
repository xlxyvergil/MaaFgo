import {Fragment,useEffect,useState} from 'react';
import type {ReactNode} from 'react';
import {Bot} from 'lucide-react';
import {FOU_FIGURE,WAITING_LINES,parseReply} from './aiTeamFun';
import type {Inline} from './aiTeamFun';
import type {Servant} from './model';

const inline=(parts:Inline[]):ReactNode=>parts.map((part,index)=>part.kind==='strong'?<strong key={index}>{part.text}</strong>:part.kind==='code'?<code key={index}>{part.text}</code>:<Fragment key={index}>{part.text}</Fragment>);
const lines=(rows:Inline[][]):ReactNode=>rows.map((row,index)=><Fragment key={index}>{index>0&&<br/>}{inline(row)}</Fragment>);

/** Renders the reply as React nodes. No HTML from the model is ever injected. */
export function ReplyText({text}:{text:string}){
 return <div className="ai-team-reply">{parseReply(text).map((block,index)=>{
  switch(block.kind){
   case 'heading':return <p key={index} className="ai-team-reply-heading">{inline(block.text)}</p>;
   case 'quote':return <blockquote key={index}>{lines(block.lines)}</blockquote>;
   case 'list':{const List=block.ordered?'ol':'ul';return <List key={index}>{block.items.map((item,itemIndex)=><li key={itemIndex}>{inline(item)}</li>)}</List>;}
   default:return <p key={index}>{lines(block.lines)}</p>;
  }
 })}</div>;
}

/** BB's face from the local catalogue; falls back to the generic bot icon. */
export function BBAvatar({bb}:{bb:Servant|undefined}){
 const [failed,setFailed]=useState(false);
 return <span className="ai-team-avatar" aria-hidden="true">{bb?.image&&!failed?<img src={bb.image} alt="" onError={()=>setFailed(true)}/>:<Bot size={16}/>}</span>;
}

/** Fou hops along while the model works; the rotating line keeps saying that work is in progress. */
export function Thinking(){
 const [tick,setTick]=useState(0),[fou,setFou]=useState(true);
 useEffect(()=>{const timer=window.setInterval(()=>setTick(value=>value+1),2600);return()=>window.clearInterval(timer);},[]);
 return <li className="ai-team-thinking" role="status">
  <div className="ai-team-fou-track" aria-hidden="true">
   <span className="ai-team-fou-runner">{fou?<img className="ai-team-fou" src={FOU_FIGURE} alt="" draggable={false} onError={()=>setFou(false)}/>:<span className="ai-team-fou-dot"/>}</span>
  </div>
  <span className="ai-team-thinking-line">{WAITING_LINES[tick%WAITING_LINES.length]}</span>
 </li>;
}
