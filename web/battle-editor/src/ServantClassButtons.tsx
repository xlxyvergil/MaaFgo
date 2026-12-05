import {useMemo} from 'react';
import {Shield} from 'lucide-react';
import type {Catalog,Servant} from './model';

const classOrder=['saber','archer','lancer','rider','caster','assassin','berserker','shielder','ruler','avenger','moonCancer','alterEgo','foreigner','pretender','beast','unBeast','grandCaster'];

export function ServantClassButtons({catalog,selectedKeys,onToggle,onClear,label='职阶筛选',descriptionId,allLabel}:{
 catalog:Catalog;
 selectedKeys:readonly string[];
 onToggle:(key:string)=>void;
 onClear:()=>void;
 label?:string;
 descriptionId?:string;
 allLabel?:string;
}) {
 const classes=useMemo(()=>{
  const choices=new Map<string,Servant>();
  for(const servant of catalog.servants){
   if(servant.classKey&&!choices.has(servant.classKey))choices.set(servant.classKey,servant);
  }
  const order=(key:string)=>classOrder.includes(key)?classOrder.indexOf(key):classOrder.length;
  return [...choices].sort(([a],[b])=>order(a)-order(b)||a.localeCompare(b));
 },[catalog.servants]);
 return <div className="class-filters" role="group" aria-label={label} aria-describedby={descriptionId}>
  <button type="button" className={!selectedKeys.length?'selected':''} onClick={onClear} aria-pressed={!selectedKeys.length}><span>{allLabel??<>全部<br/>职阶</>}</span></button>
  {classes.map(([key,servant])=>{
   const name=servant.className??key;
   const icon=catalog.uiAssets?.classes?.[key]||servant.classIcon;
   const selected=selectedKeys.includes(key);
   return <button type="button" key={key} className={selected?'selected':''} onClick={()=>onToggle(key)} aria-pressed={selected} aria-label={`职阶：${name}`} title={name}>
    {icon?<img src={icon} alt="" draggable={false}/>:<Shield size={25} aria-hidden="true"/>}<span>{name}</span>
   </button>;
  })}
 </div>;
}
