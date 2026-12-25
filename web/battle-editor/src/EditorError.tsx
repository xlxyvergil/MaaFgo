import {useCallback,useEffect,useLayoutEffect,useRef} from 'react';
import {AlertTriangle,X} from 'lucide-react';

export function EditorError({title,message,onClose}:{title:string;message:string;onClose:()=>void}){
 const box=useRef<HTMLDivElement>(null);
 const previousFocus=useRef<HTMLElement|null>(null);
 useLayoutEffect(()=>{
  // Older webviews still display the fixed alert without the native top layer.
  box.current?.showPopover?.();
 },[]);
 const dismiss=useCallback(()=>{
  if(box.current?.contains(document.activeElement))previousFocus.current?.focus({preventScroll:true});
  onClose();
 },[onClose]);
 useEffect(()=>{
  const escape=(event:KeyboardEvent)=>{
   if(event.key!=='Escape'||event.isComposing||event.defaultPrevented)return;
   // Dismiss the alert before its underlying dialog without discarding any input.
   if(document.querySelector('[role="dialog"][aria-modal="true"]')){
    event.preventDefault();
    event.stopPropagation();
   }
   dismiss();
  };
  window.addEventListener('keydown',escape,true);
  return()=>window.removeEventListener('keydown',escape,true);
 },[dismiss]);
 return <div ref={box} className="editor-error" popover="manual" role="region" aria-label="错误提示"
  onFocus={event=>{
   const from=event.relatedTarget;
   if(from instanceof HTMLElement&&!event.currentTarget.contains(from))previousFocus.current=from;
  }}>
  <AlertTriangle size={21} aria-hidden="true"/>
  <div role="alert" aria-atomic="true">
   <strong>{title}</strong>
   <p>{message}</p>
  </div>
  <button type="button" className="icon" aria-label="关闭错误提示" onClick={dismiss}><X size={17}/></button>
 </div>;
}
