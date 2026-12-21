import {useState} from 'react';
import {Check,ChevronDown,ChevronUp,SlidersHorizontal,X} from 'lucide-react';
import {advancedFilterCount,newServantAdvancedFilters} from './model';
import type {ServantAdvancedFilters,Catalog} from './model';
import {bondScopes,type Target} from './bondLookupModel';
import {Avatar} from './Avatar';

const fields:{key:'alignment'|'attribute'|'gender'|'subAttribute'|'npType'|'npCard';label:string;options:[string,string][]}[]=[
 {key:'alignment',label:'阵营',options:[['lawful','秩序'],['neutral','中立'],['chaotic','混沌']]},
 {key:'attribute',label:'善恶属性',options:[['good','善'],['balanced','中庸'],['evil','恶'],['summer','夏'],['madness','狂']]},
 {key:'gender',label:'性别特性',options:[['male','男性特性'],['female','女性特性'],['unknown','不明']]},
 {key:'subAttribute',label:'天地人星兽',options:[['sky','天'],['earth','地'],['human','人'],['star','星'],['beast','兽']]},
 {key:'npType',label:'宝具类型',options:[['单体输出','单体输出'],['群体输出','群体输出'],['辅助宝具','辅助']]},
 {key:'npCard',label:'宝具色卡',options:[['Buster','Buster · 红'],['Arts','Arts · 蓝'],['Quick','Quick · 绿']]},
];
const traits:[string,string][]=[['has_sprite','拥有灵衣之人'],['beast_species','兽科'],['living_human','活在当下的人类'],['fsn','FSN'],['star_power','星之力']];

export function AdvancedServantFilters({catalog,value,onChange}:{catalog:Catalog;value:ServantAdvancedFilters;onChange:(filters:ServantAdvancedFilters)=>void}) {
 const [open,setOpen]=useState(false),count=advancedFilterCount(value),tags=value.tags??[];
 const targets=value.bondTargets??[],mode=value.bondMode??'all';
 const toggle=(target:Target)=>onChange({...value,bondTargets:targets.includes(target)
  ?targets.filter(item=>item!==target):[...targets,target]});
 return <section className={`servant-advanced-filters ${open?'open':''}`} aria-label="从者高级筛选">
  <div className="advanced-filter-heading">
   <button type="button" className="advanced-filter-toggle" aria-expanded={open} aria-controls={open?'advanced-servant-options':undefined} onClick={()=>setOpen(!open)}>
    <SlidersHorizontal size={15} aria-hidden="true"/><strong>高级筛选</strong>
    {count>0&&<b>已选 {count} 项</b>}{value.includeConditional&&<small>含条件形态</small>}
    <span>{open?'收起':'展开'}{open?<ChevronUp size={14} aria-hidden="true"/>:<ChevronDown size={14} aria-hidden="true"/>}</span>
   </button>
   <button type="button" className="advanced-filter-clear" disabled={!count&&!value.includeConditional} onClick={()=>onChange(newServantAdvancedFilters())}><X size={13} aria-hidden="true"/>清除高级</button>
  </div>
  {open&&<div id="advanced-servant-options" className="advanced-filter-options">
   <div className="advanced-filter-fields">
    {fields.map(field=><label className="field" key={field.key}>
     <span>{field.label}</span>
     <select aria-label={`高级筛选：${field.label}`} value={value[field.key]??''} onChange={event=>onChange({...value,[field.key]:event.target.value})}>
      <option value="">不限</option>
      {field.options.map(([key,label])=><option value={key} key={key}>{label}</option>)}
     </select>
    </label>)}
   </div>
   <div className="advanced-traits" role="group" aria-label="羁绊特性筛选">
    <span>羁绊特性 <small>多选时同时满足</small></span>
    <div>{traits.map(([tag,label])=>{
     const selected=tags.includes(tag);
     return <button type="button" className={selected?'selected':''} key={tag} aria-pressed={selected}
      onClick={()=>onChange({...value,tags:selected?tags.filter(item=>item!==tag):[...tags,tag]})}>
      {selected&&<Check size={12} strokeWidth={2.5} aria-hidden="true"/>}{label}
     </button>;
    })}</div>
   </div>
   <label className="check-field advanced-condition-toggle"><input type="checkbox" checked={!!value.includeConditional} onChange={event=>onChange({...value,includeConditional:event.target.checked})}/>包含灵基 / 灵衣条件</label>
   <details className="servant-bond-scopes">
    <summary>按羁绊礼装筛选{targets.length>0&&<span>已选 {targets.length} 组 · {mode==='all'?'全部满足':'满足任一'}</span>}</summary>
    <div className="scope-controls" role="group" aria-label="礼装匹配方式">
     <button aria-pressed={mode==='all'} onClick={()=>onChange({...value,bondMode:'all'})}>全部满足</button>
     <button aria-pressed={mode==='any'} onClick={()=>onChange({...value,bondMode:'any'})}>满足任一</button>
     <button disabled={!targets.length} onClick={()=>onChange({...value,bondTargets:[]})}>清除礼装</button>
    </div>
    <div className="scope-choices" role="group" aria-label="羁绊礼装多选">
     {bondScopes.map(([id,name,label,target])=><button key={id} aria-pressed={targets.includes(target)} onClick={()=>toggle(target)}>
      <Avatar item={catalog.equips.find(item=>item.id===id)??{name}}/>
      <span>{name}<small>{label}</small></span>
     </button>)}
    </div>
   </details>
   <p className="advanced-filter-help">勾选后可查限定灵基或灵衣的加成。多项条件须在同一形态生效。宝具类型与色卡须来自同一变体。候选不会自动切换灵基、灵衣或宝具模式，请核对实际形态。</p>
  </div>}
 </section>;
}
