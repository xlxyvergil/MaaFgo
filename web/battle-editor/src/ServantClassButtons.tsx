import {useMemo} from 'react';
import {LayoutGrid,Shield} from 'lucide-react';
import type {Catalog,Servant} from './model';

const classOrder=['saber','archer','lancer','rider','caster','assassin','berserker','shielder','ruler','avenger','moonCancer','alterEgo','foreigner','pretender','beast','unBeast','grandCaster'];

export function shortClassName(key:string,name?:string){
 // Both beast classes use the same icon and the same “兽” prefix in the catalog.
 if(key==='unBeast')return '异兽';
 if(key==='grandCaster'||key==='loreGrandCaster')return '冠术';
 return name?.split('(')[0]||key;
}

export function ServantClassButtons({catalog,selectedKeys,onToggle,onClear,label='职阶筛选',descriptionId,allLabel='全部职阶'}:{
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
  <button type="button" className={!selectedKeys.length?'selected':''} onClick={onClear} aria-pressed={!selectedKeys.length} aria-label={allLabel} title={allLabel}>
   <LayoutGrid size={20} aria-hidden="true"/><span>{allLabel.replace(/职阶$/,'')}</span>
  </button>
  {classes.map(([key,servant])=>{
   const name=servant.className??key;
   const icon=catalog.uiAssets?.classes?.[key]||servant.classIcon;
   const selected=selectedKeys.includes(key);
   const short=shortClassName(key,name),title=name.startsWith(short)?name:`${short} · ${name}`;
   return <button type="button" key={key} className={selected?'selected':''} onClick={()=>onToggle(key)} aria-pressed={selected} aria-label={`职阶：${title}`} title={title}>
    {icon?<img src={icon} alt="" draggable={false}/>:<Shield size={22} aria-hidden="true"/>}<span>{short}</span>
   </button>;
  })}
 </div>;
}
