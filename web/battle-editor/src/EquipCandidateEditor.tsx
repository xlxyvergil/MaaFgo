import {useEffect,useState} from 'react';
import {ArrowRightLeft,Crown,GalleryHorizontalEnd,Image as ImageIcon,Info,Plus,X} from 'lucide-react';
import type {Catalog,Json} from './model';
import {MAX_EQUIP_CANDIDATES,equipCandidatesForDisplay,hasStoredEquipRequirement,supportsEquipCandidates} from './equipRequirements';
import {GrandBondEffectControl} from './GrandBondEffectControl';
import type {GrandBondEffect} from './grandBondEffect';
import './equipCandidateEditor.css';

function CandidateAvatar({src,name}:{src?:string|null;name:string}) {
 const [failed,setFailed]=useState(false);
 useEffect(()=>setFailed(false),[src]);
 return <span className="equip-candidate-avatar">{src&&!failed?<img src={src} alt={name} onError={()=>setFailed(true)}/>:<ImageIcon size={20}/>}</span>;
}

export function EquipCandidateEditor({member,catalog,onChoose,onRemove,onClear,onUpdate,onGrandChange,onBondEffectChange,onError}:{
 member:Json;catalog:Catalog;onChoose:(key:string,index:number)=>void;onRemove:(key:string,index:number)=>void;onClear:(key:string)=>void;
 onUpdate:(key:string,index:number,changes:Json)=>void;onError:(message:string)=>void;
 onGrandChange:(checked:boolean)=>void;onBondEffectChange:(value:GrandBondEffect)=>void;
}) {
 const grand=member.grandSvt===true;
 const keys=grand||member.equip2||member.equip3?['equip1','equip2','equip3']:['equip1'];
 const support=supportsEquipCandidates(member,'equip1');
 const safely=(fn:()=>void)=>{try{fn();}catch(error){onError((error as Error).message);}};
 return <section className="equip-candidates-editor" aria-label="概念礼装候选设置">
  <div className="subsection-title">
   <strong><GalleryHorizontalEnd size={15}/>概念礼装</strong>
   {support&&<small>每格最多 {MAX_EQUIP_CANDIDATES} 张，匹配其中一张即可</small>}
   <label className="member-grand">
    <input type="checkbox" checked={grand} onChange={e=>onGrandChange(e.target.checked)}/>
    <Crown size={15}/>冠位从者
   </label>
  </div>
  <div className="equip-slots">
   {keys.map((key,slotIndex)=>{
    const slot=slotIndex+1,bond=grand&&key==='equip2';
    const choices=equipCandidatesForDisplay(member,key),allowed=supportsEquipCandidates(member,key);
    const rawCount=Array.isArray(member[key]?.candidates)?member[key].candidates.length:0;
    const canAdd=choices.length<(allowed?MAX_EQUIP_CANDIDATES:1);
    return <div className="equip-candidate-slot" key={key}>
     <div className="equip-candidate-slot-heading">
      <strong><span>0{slot}</span>{grand?['普通礼装','羁绊礼装','追加礼装'][slotIndex]:slot===1?'普通礼装':'礼装'}</strong>
      {allowed&&<small>{choices.length} / {MAX_EQUIP_CANDIDATES}</small>}
      {!bond&&hasStoredEquipRequirement(member,key)&&<button className="text-button" aria-label={`清除礼装 ${slot} 全部候选`} onClick={()=>onClear(key)}>清除全部</button>}
     </div>
     {bond?<GrandBondEffectControl member={member} onChange={value=>safely(()=>onBondEffectChange(value))}/>:<>
      <div className="equip-candidate-grid" role="group" aria-label={`礼装 ${slot} 候选`}>
       {choices.map((ce,index)=>{
        const item=catalog.equips.find(e=>e.id===ce.id),name=item?.name??(ce.id?`礼装 #${ce.id}`:'未添加礼装');
        const label=`礼装 ${slot} 候选 ${index+1}`;
        return <article className="equip-candidate-editor" key={index}>
         <button className="equip-candidate-choose" disabled={index>0&&!allowed} title={`更换礼装 · ${name}`} aria-label={`更换${label}`} onClick={()=>onChoose(key,index)}>
          <CandidateAvatar src={item?.image} name={name}/>
          <span className="equip-candidate-name">
           {(allowed||choices.length>1)&&<small>{index===0?'首选':`候选 ${index+1}`}</small>}
           <strong>{name}</strong><ArrowRightLeft size={13} aria-hidden="true"/>
          </span>
         </button>
         <button className="icon danger" aria-label={`移除${label}`} title="移除此候选" onClick={()=>safely(()=>onRemove(key,index))}><X size={16}/></button>
         <div className="equip-candidate-fields">
          <label>等级<input type="number" aria-label={`${label} 等级`} min={0} max={100} placeholder="未指定" value={ce.lv??''} onChange={e=>safely(()=>onUpdate(key,index,{lv:e.target.value===''?undefined:Number(e.target.value)}))}/></label>
          <label>满破要求<select aria-label={`${label} 满破要求`} value={ce.limitBreak===true?'yes':ce.limitBreak===false?'no':'any'} onChange={e=>safely(()=>onUpdate(key,index,{limitBreak:e.target.value==='any'?undefined:e.target.value==='yes'}))}>
           <option value="any">不限制</option><option value="yes">满破</option><option value="no">非满破</option>
          </select></label>
         </div>
        </article>;
       })}
       {canAdd&&<button className="equip-candidate-add" aria-label={`添加礼装 ${slot} 候选 ${choices.length+1}`} onClick={()=>onChoose(key,choices.length)}>
        <Plus size={16}/>{choices.length?'添加候选':'添加礼装'}
       </button>}
      </div>
      {rawCount>=MAX_EQUIP_CANDIDATES&&<p className="import-error">礼装 {slot} 有 {rawCount+1} 个候选，超过 {MAX_EQUIP_CANDIDATES} 项上限。数据已保留，请在“检查与保存”中点击“查看 / 编辑原始 JSON”，删去多余候选后重试。</p>}
     </>}
    </div>;
   })}
  </div>
  <p className="equip-candidate-help"><Info size={14}/><span>
   {support&&'选择“非满破”也接受同款满破礼装。'}等级仅用于记录和方案检查。{grand&&'自动编队会跳过冠位从者的礼装修改。'}
  </span></p>
 </section>;
}
