import {useId,useState} from 'react';
import {Layers,SlidersHorizontal,UserRound,UserRoundMinus,Zap} from 'lucide-react';
import {SkillIcon} from './PartyCard';
import {appendSkillAt,fillMissingTaskSkillDefaults,hasServantIdentity,isSupportMember,isUnspecifiedSupport,setMemberSupportType,skillAt,updateValue} from './model';
import type {Json,Servant} from './model';
import {starMapFieldEnabled,supportStarMapFields} from './supportStarMap';
import type {SupportStarMapField} from './supportStarMap';
import './memberSettings.css';

type EditMember=(edit:(member:Json)=>void)=>void;

export function NumberField({label,value,onChange,min=0,max=999}:{
 label:string;value:number|undefined;onChange:(value:number|undefined)=>void;min?:number;max?:number;
}){
 return <label className="field"><span>{label}</span>
  <input type="number" min={min} max={max} value={value??''} placeholder="未指定"
   onChange={e=>onChange(e.target.value===''?undefined:Number(e.target.value))}/>
 </label>;
}

export function SupportStarMapFields({values,onChange}:{values:Json;onChange:(key:SupportStarMapField,value:number|undefined)=>void}){
 const helpId=useId();
 return <>{supportStarMapFields.map(({key,label,help})=>{
  const disabled=!starMapFieldEnabled(values,key);
  const value=disabled?undefined:values[key];
  return <label className="field" key={key}><span>{label}</span>
   <input type="text" inputMode="numeric" pattern="[0-9]{0,4}" disabled={disabled} placeholder={disabled?'仅限冠位助战':'不限'} aria-label={label} aria-describedby={helpId+key}
    value={typeof value==='number'||typeof value==='string'?value:''}
    onChange={e=>{
     const text=e.target.value;
     if(/^[0-9]{0,4}$/.test(text))onChange(key,text===''?undefined:Number(text));
    }}/>
   <small id={helpId+key}>{disabled?'勾选“冠位从者”后生效':help}</small>
  </label>;
 })}</>;
}

function SkillLevels({member,servant,editMember,append=false}:{
 member:Json;servant?:Servant;editMember:EditMember;append?:boolean;
}){
 const key=append?'appendLvs':'skillLvs';
 const count=append?5:3;
 const title=append?'追加技能':'主动技能等级';
 const [clearedIndex,setClearedIndex]=useState<number|null>(null);
 const changeLevel=(index:number,value:number|undefined)=>editMember(m=>{
  const levels=m[key]??=[];
  if(!append&&value===undefined&&index===levels.length-1){
   levels.pop();
   return;
  }
  // 旧方案可只存三项追加技能，编辑第 4、5 项时再补齐五项。
  const length=append&&index>=3?count:index+1;
  while(levels.length<length)levels.push(0);
  levels[index]=value??0;
 });
 return <section className="member-group" aria-label={title}>
  <div className="member-group-heading">
   <strong>{append?<Layers size={15}/>:<Zap size={15}/>}{title}</strong>
   <small>{append?'新选默认 0，表示不限':'新选默认 10，未填或 0 不限'}</small>
   {!append&&<button className="text-button" title="主动默认 10/10/10，追加默认 0/0/0/0/0。仅补空项，保留已有等级" onClick={()=>editMember(fillMissingTaskSkillDefaults)}>补齐技能默认值</button>}
  </div>
  <div className={`member-levels${append?' member-append-levels':''}`}>
   {Array.from({length:count},(_,i)=>{
    const prefix=append?'追加':'技能';
    const skill=append?appendSkillAt(servant,i):skillAt(member,servant,i);
    const level=member[key]?.[i];
    return <label className="member-level" key={i}>
     <SkillIcon skill={skill} index={i} append={append}/>
     <span><span className="level-prefix">{prefix} </span>{i+1}</span>
     <input type="number" aria-label={`${prefix} ${i+1}`} min={0} max={10} value={clearedIndex===i&&level===0?'':level??''} placeholder="未指定"
      onBlur={()=>setClearedIndex(null)}
      onChange={e=>{
       const value=e.target.value===''?undefined:Number(e.target.value);
       if(append)setClearedIndex(value===undefined?i:null);
       changeLevel(i,value);
      }}/>
    </label>;
   })}
  </div>
 </section>;
}

export function MemberSettings({member,servant,editMember,onClearServant,onChooseForm}:{
 member:Json;servant?:Servant;editMember:EditMember;onClearServant:()=>void;onChooseForm:()=>void;
}){
 const identified=hasServantIdentity(member),friend=member.supportType==='friend';
 const classFilter=member.supportClassFilter??'def',validClassFilter=classFilter==='def'||classFilter==='all';
 const setField=(key:string,value:string|number|undefined)=>editMember(m=>updateValue(m,key,value));
 return <div className="member-settings">
  <div className="member-settings-row">
   <section className="member-group" aria-label="基础属性">
    <div className="member-group-heading">
     <strong><UserRound size={15}/>基础属性</strong>
    </div>
    <div className="member-attributes">
     <label className="field"><span>成员类型</span>
      <select aria-label="成员类型" value={member.supportType??''} onChange={e=>editMember(m=>setMemberSupportType(m,e.target.value))}>
       <option value="" disabled={!identified}>未指定</option>
       <option value="none" disabled={!identified}>自有从者</option>
       <option value="friend">好友助战</option>
       <option value="npc" disabled={!identified}>NPC 助战</option>
       {member.supportType==='fixed'&&<option value="fixed">固定助战</option>}
      </select>
     </label>
     {identified&&<>
      <NumberField label={friend?'要求等级':'等级'} value={member.lv} min={1} max={120} onChange={v=>setField('lv',v)}/>
      <NumberField label="宝具等级" value={member.tdLv} min={1} max={5} onChange={v=>setField('tdLv',v)}/>
      {servant?.forms?.length?<div className="field">
       <span>{servant.formLabel??'形态待确认'}</span>
       <button className="button" onClick={onChooseForm}>{member.svtId===800100?'切换马修形态':'切换形态'}</button>
      </div>:<NumberField label="灵基阶段" value={member.limitCount} max={4} onChange={v=>setField('limitCount',v)}/>}
     </>}
    </div>
    {isUnspecifiedSupport(member)&&<small>补选从者后可编排该位置的技能、宝具与指定面卡。</small>}
    {member.supportType==='fixed'&&<small>保留原方案的固定助战标记。新建方案可选择好友助战或 NPC 助战。</small>}
   </section>
   {(friend||identified&&isSupportMember(member))&&<section className="member-group" aria-label="助战筛选">
    <div className="member-group-heading">
     <strong><SlidersHorizontal size={15}/>助战筛选</strong>
     {friend&&<small>星图填写最低值，留空不限</small>}
     {friend&&identified&&<button className="text-button" onClick={onClearServant}><UserRoundMinus size={14}/>清除从者要求</button>}
    </div>
    <div className="member-filters">
     {identified&&<label className="field member-class-filter"><span>职介筛选</span>
      <select aria-label="职介筛选" value={validClassFilter?classFilter:''} onChange={e=>setField('supportClassFilter',e.target.value==='all'?'all':undefined)}>
       {!validClassFilter&&<option disabled value="">请重新选择</option>}
       <option value="def">默认</option><option value="all">ALL</option>
      </select>
      {validClassFilter&&<small>{classFilter==='all'?'只在 ALL 栏查找':'按从者所属职介查找'}</small>}
     </label>}
     {friend&&<SupportStarMapFields values={member} onChange={setField}/>}
    </div>
   </section>}
  </div>
  {identified&&<div className="member-settings-row">
   <SkillLevels member={member} servant={servant} editMember={editMember}/>
   <SkillLevels member={member} servant={servant} editMember={editMember} append/>
  </div>}
 </div>;
}
