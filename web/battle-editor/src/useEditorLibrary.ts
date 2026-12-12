import {useCallback,useEffect,useRef,useState} from 'react';
import {api} from './api';
import type {BattleLibraryItem} from './battleLibraryModel';
import type {Json} from './model';
import {LatestRequest} from './catalogRefresh';

// Do not let a draft scan delay the first list of playable plans. Opening a
// view promotes its queued read or joins it, keeping previous results usable.
function useListing<T>(path:string,ready:boolean,visible:boolean,delay:number,message:string) {
 const request=useRef(new LatestRequest<T>());
 const timer=useRef<ReturnType<typeof setTimeout>|undefined>(undefined);
 const [listing,setListing]=useState<T>();
 const [error,setError]=useState('');
 const refresh=useCallback(async()=>{
  clearTimeout(timer.current);
  setError('');
  try{
   await request.current.join(signal=>api<T>(path,'GET',undefined,signal),setListing);
  }catch(cause){
   setError(message+(cause instanceof Error?' '+cause.message:''));
  }
 },[path,message]);
 useEffect(()=>{
  if(!ready)return;
  const pending=request.current;
  timer.current=setTimeout(()=>void refresh(),delay);
  return ()=>{clearTimeout(timer.current);pending.invalidate();};
 },[ready,refresh,delay]);
 useEffect(()=>{
  if(ready&&visible)void refresh();
 },[ready,visible,refresh]);
 return {listing,setListing,refresh,error,request};
}

export function useEditorLibrary(ready:boolean,modal:string|null) {
 const plans=useListing<{battles:BattleLibraryItem[];libraryWarning?:string}>(
  '/battles',ready,modal==='library'||modal==='local-import',40,
  '未能读取本地方案列表，请点击“刷新”重试。');
 const draftList=useListing<{drafts:Json[]}>('/drafts',ready,modal==='drafts',700,
  '未能读取草稿列表，请点击“刷新”重试。');
 const {request,setListing}=plans;
 const favoriteBattle=async(name:string,favorite:boolean)=>{
  const result=await api<{name:string;favorite:boolean}>('/library/favorite','PUT',{name,favorite});
  if(result.name!==name||typeof result.favorite!=='boolean')throw new Error('收藏结果与所选方案不一致，无法确认收藏状态。请刷新方案库后重试。');
  request.current.invalidate();
  setListing(previous=>({battles:(previous?.battles??[]).map(item=>item.name===name?{...item,favorite:result.favorite}:item)}));
  return result;
 };
 const publishBattles=useCallback((listing:{battles:BattleLibraryItem[];libraryWarning?:string})=>{
  request.current.invalidate();
  setListing(listing);
 },[request,setListing]);
 const refreshAfterSave=()=>{
  request.current.invalidate();
  return plans.refresh();
 };
 return {plans:{...plans,refreshAfterSave},draftList,favoriteBattle,publishBattles};
}
