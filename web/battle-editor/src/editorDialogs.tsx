import {useEffect,useState} from 'react';
import type {ComponentType} from 'react';
import {Modal} from './EditorModal';

// Opening a dialog bypasses the idle queue, reuses an in-flight import or
// renders the already loaded component synchronously.
function deferredDialog<Props extends {onClose:()=>void;open?:boolean}>(title:string,load:()=>Promise<ComponentType<Props>>) {
 let ready:ComponentType<Props>|undefined;
 let pending:Promise<ComponentType<Props>|null>|undefined;
 function preload() {
  return pending??=load().then(component=>ready=component,()=>{
   // Background failures stay local. An explicit open can try the import again.
   pending=undefined;
   return null;
  });
 }
 function Dialog(props:Props) {
  const open=props.open!==false;
  const [View,setView]=useState<ComponentType<Props>|null|undefined>(()=>open?ready:undefined);
  useEffect(()=>{
   if(!open){
    if(View===null)setView(undefined);
    return;
   }
   if(View!==undefined)return;
   let active=true;
   void preload().then(component=>{if(active)setView(()=>component);});
   return ()=>{active=false;};
  },[View,open]);
  // Keep an opened drawer mounted while hidden so its conversation can continue.
  if(View)return <View {...props}/>;
  if(!open)return null;
  return <Modal title={title} onClose={props.onClose}><div className="modal-content">
   {View===null?<p role="alert">未能加载“{title}”，当前编辑内容已保留。请关闭此窗口后重试。若仍无法打开，请先保存当前方案，再刷新页面。</p>
    :<p role="status">正在加载“{title}”…</p>}
  </div></Modal>;
 }
 return Object.assign(Dialog,{preload});
}

export const ImportDialog=deferredDialog('导入战斗方案',()=>import('./ImportDialog').then(m=>m.ImportDialog));
export const LocalBattleImport=deferredDialog('从 config/Battle 导入',()=>import('./LocalBattleImport').then(m=>m.LocalBattleImport));
export const CommonTeamsDialog=deferredDialog('常用队伍',()=>import('./CommonTeamsDialog').then(m=>m.CommonTeamsDialog));
export const AiTeamPanel=deferredDialog('AI 组队',()=>import('./AiTeamPanel').then(m=>m.AiTeamPanel));
export const BondLookup=deferredDialog('羁绊户口速查表',()=>import('./BondLookup').then(m=>m.BondLookup));
export const BondOptimizer=deferredDialog('自动羁绊最大化',()=>import('./BondOptimizer').then(m=>m.BondOptimizer));
export const ShareImageExport=deferredDialog('导出编队与战斗一图流',()=>import('./ShareImageExport').then(m=>m.ShareImageExport));
export const SupportCEInstallDialog=deferredDialog('安装礼装扩展',()=>import('./SupportCEInstallDialog').then(m=>m.SupportCEInstallDialog));

// Warm one dialog at a time so first-use imports and visible images retain
// available browser connections. Only import code here, never mount dialogs.
export function preloadEditorDialogs() {
 const queue=[ImportDialog,LocalBattleImport,CommonTeamsDialog,BondOptimizer,ShareImageExport,SupportCEInstallDialog];
 let stopped=false;
 let cancel=()=>{};
 function next() {
  const dialog=queue.shift();
  if(stopped||!dialog)return;
  const run=()=>{void dialog.preload().then(next);};
  if(typeof window.requestIdleCallback==='function'){
   const id=window.requestIdleCallback(run,{timeout:500});
   cancel=()=>window.cancelIdleCallback(id);
  }else{
   const id=window.setTimeout(run,50);
   cancel=()=>window.clearTimeout(id);
  }
 }
 next();
 return ()=>{stopped=true;cancel();};
}
