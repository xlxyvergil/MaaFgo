import {Fragment,useEffect,useLayoutEffect,useMemo,useRef,useState} from 'react';
import type {ReactNode} from 'react';
import {Bot} from 'lucide-react';
import {WAITING_LINES,graphemes,layoutReply,revealReply} from './aiTeamFun';
import type {Inline} from './aiTeamFun';
import type {Servant} from './model';

// Keep only the four fading glyphs (200 ms) in spans. Completed lines stay plain text.
function ink(text:string){
 const glyphs=graphemes.segment(text),tail:ReactNode[]=[];
 let end=text.length;
 while(end&&tail.length<4){
  const {index,segment}=glyphs.containing(end-1)!;
  tail.unshift(<span className="ai-team-ink" key={index}>{segment}</span>);
  end=index;
 }
 return <>{text.slice(0,end)}{tail}</>;
}

function inline(parts:(Inline&{at:number})[],offset:number,typing:boolean){
 return parts.map(({text,at,kind})=>{
  if(at>=offset)return null;
  const content=typing&&offset<=at+text.length?ink(text.slice(0,offset-at)):text;
  return kind==='strong'?<strong key={at}>{content}</strong>:kind==='code'?<code key={at}>{content}</code>:<Fragment key={at}>{content}</Fragment>;
 });
}

/** Keep one animation clock when several network chunks arrive between paints. */
function useReplyText(text:string,animate:boolean){
 const [shown,setShown]=useState(0);
 const cursor=useRef({text:'',offset:0,frame:0,due:0});
 useLayoutEffect(()=>{
  const state=cursor.current;
  state.text=text;
  if(!animate||document.hidden||window.matchMedia('(prefers-reduced-motion: reduce)').matches){
   cancelAnimationFrame(state.frame);
   state.frame=0;
   state.offset=text.length;
   setShown(text.length);
   return;
  }
  if(state.frame||state.offset>=text.length)return;
  const paint=(now:number)=>{
   if(now>=state.due&&state.offset<state.text.length){
    const next=revealReply(state.text,state.offset);
    state.offset=next.offset;
    state.due=now+next.delay;
    setShown(state.offset);
   }
   state.frame=state.offset<state.text.length?requestAnimationFrame(paint):0;
  };
  state.frame=requestAnimationFrame(paint);
 },[text,animate]);
 useLayoutEffect(()=>{
  const state=cursor.current;
  return ()=>{cancelAnimationFrame(state.frame);state.frame=0;};
 },[]);
 return animate?shown:text.length;
}

/** Renders the reply as React nodes. No HTML from the model is ever injected. */
export function ReplyText({text,animate,streaming,children}:{text:string;animate:boolean;streaming?:boolean;children?:ReactNode}){
 const {text:plain,blocks}=useMemo(()=>layoutReply(text),[text]);
 const [skip,setSkip]=useState(false);
 const offset=useReplyText(plain,animate&&!skip);
 const typing=streaming||offset<plain.length;
 return <><div className="ai-team-reply" aria-busy={typing}>{blocks.map(({kind,ordered,rows},index)=>{
  if(rows[0].start>=offset)return null;
  const list=kind==='list';
  const Tag=list?(ordered?'ol':'ul'):kind==='quote'?'blockquote':'p';
  return <Tag key={index} className={kind==='heading'?'ai-team-reply-heading':undefined}>{rows.map(({parts,start},row)=>{
   if(start>=offset)return null;
   const content=inline(parts,offset,typing);
   return list?<li key={start}>{content}</li>:<Fragment key={start}>{row>0&&<br/>}{content}</Fragment>;
  })}</Tag>;
 })}</div>
 {typing&&streaming===false&&<button type="button" className="text-button ai-team-skip" onClick={()=>setSkip(true)}>显示全文</button>}
 {!typing&&children}</>;
}

/** BB's face from the local catalogue; falls back to the generic bot icon. */
export function BBAvatar({bb}:{bb:Servant|undefined}){
 const [failed,setFailed]=useState(false);
 return <span className="ai-team-avatar" aria-hidden="true">{bb?.image&&!failed?<img src={bb.image} alt="" onError={()=>setFailed(true)}/>:<Bot size={16}/>}</span>;
}

export function Thinking(){
 const [tick,setTick]=useState(0);
 useEffect(()=>{const timer=window.setInterval(()=>setTick(value=>value+1),2600);return()=>window.clearInterval(timer);},[]);
 return <li className="ai-team-thinking" role="status">
  <span className="ai-team-fou" aria-hidden="true"/>
  <div className="ai-team-wait">
   <span className="ai-team-loading" aria-hidden="true">LOADING</span>
   <span className="ai-team-thinking-line">{WAITING_LINES[tick%WAITING_LINES.length]}</span>
  </div>
 </li>;
}
