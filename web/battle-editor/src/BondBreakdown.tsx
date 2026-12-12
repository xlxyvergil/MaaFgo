import {useState} from 'react';
import {ArrowRight,Calculator} from 'lucide-react';
import {members,servantFor} from './model';
import type {Catalog,Json} from './model';
import {SummaryPortrait} from './SummaryPortrait';

interface BondBonus {
 slot:number; equipKey:'equip1'|'equip2'|'equip3'; equipId:number; name:string|null;
 support:boolean; limitBreak:boolean|null; targetLabel:string; conditional:boolean;
 percent:number; flat:number;
}

interface BondRow {
 slot:number; servantId:number; frontPercent:number; basePoints:number;
 percent:number; percentPoints:number; flatPoints:number; total:number; bonuses:BondBonus[];
}

interface Breakdown {
 bondBase:number; frontSupportPercent:number; before:BondRow[]; after:BondRow[];
}

const points=(value:number)=>value.toLocaleString('zh-CN');

function BonusTile({bonus,catalog}:{bonus:BondBonus;catalog:Catalog}) {
 const equip=catalog.equips.find(e=>e.id===bonus.equipId);
 const name=equip?.name||bonus.name||`礼装 #${bonus.equipId}`;
 const target=bonus.targetLabel+(bonus.conditional?'（需核对灵基或灵衣）':'');
 const limitBreak=bonus.limitBreak===null?'':bonus.limitBreak?' · 满破':' · 按未满破估算';
 return <div className={`bond-bonus${bonus.support?' borrowed':''}`}>
  <div className="bond-bonus-value">
   <SummaryPortrait className="bond-equip-art" src={equip?.image} label={name}/>
   <strong>{bonus.support&&<small>助战</small>}+{bonus.percent?`${points(bonus.percent)}%`:`${points(bonus.flat)}点`}</strong>
  </div>
  <span className="bond-bonus-name">{name}</span>
  <span className="bond-bonus-target">{target}{limitBreak}</span>
 </div>;
}

export function BondBreakdown({breakdown,data,catalog}:{breakdown:Breakdown;data:Json;catalog:Catalog}) {
 const [stage,setStage]=useState<'before'|'after'>('after');
 const {bondBase,frontSupportPercent}=breakdown;
 const rows=breakdown[stage],roster=members(data);
 return <section className="bond-breakdown" aria-label="羁绊计算明细">
  <div className="bond-breakdown-heading">
   <h4><Calculator size={16} aria-hidden="true"/>羁绊计算明细</h4>
   <div className="bond-stage" role="group" aria-label="对比优化前后">
    {(['before','after'] as const).map(key=><button key={key} type="button" aria-pressed={stage===key} onClick={()=>setStage(key)}>{key==='after'?'优化后':'优化前'}</button>)}
   </div>
  </div>
  {rows.length===0?<p>这支队伍没有自有从者，预估总羁绊为 0。</p>:<>
   <p>关卡基础 {points(bondBase)}{frontSupportPercent>0&&` · 助战在前排，全体 +${frontSupportPercent}%`}。先计算站位加成后的羁绊，再乘以礼装百分比之和算出额外点数。两步分别向下取整，最后加固定点数。</p>
   {rows.map(row=>{
    const servant=servantFor(catalog,row.servantId,roster[row.slot]);
    const name=servant?`${servant.name}${servant.formLabel?`【${servant.formLabel}】`:''}`:`从者 #${row.servantId}`;
    const previous=breakdown.before.find(old=>old.slot===row.slot);
    const diff=row.total-(previous?.total??0);
    return <article className="bond-member" key={row.slot}>
     <div className="bond-member-main">
      <SummaryPortrait className="bond-member-art" src={servant?.image} label={name}/>
      <div className="bond-member-info">
       <div className="bond-member-title"><strong>{name}</strong><span>第{row.slot+1}槽 · {row.frontPercent?`前排 +${row.frontPercent}%`:'候补'}</span></div>
       <div className="bond-equation">
        {row.frontPercent+frontSupportPercent>0&&<span>{points(bondBase)} × {100+row.frontPercent+frontSupportPercent}% <ArrowRight size={13} aria-label="得到"/></span>}
        <b>{points(row.basePoints)}</b>
        {row.percent>0&&<span>+ <b>{points(row.percentPoints)}</b>（礼装 {points(row.percent)}%）</span>}
        {row.flatPoints>0&&<span>+ <b>{points(row.flatPoints)}</b>（固定）</span>}
        {!row.bonuses.length&&<span>· 无礼装加成</span>}
       </div>
      </div>
      <div className="bond-subtotal"><strong>{points(row.total)}</strong>
       {stage==='after'&&diff!==0&&<small className={diff<0?'loss':''}>{previous?diff.toLocaleString('zh-CN',{signDisplay:'always'}):'新补入'}</small>}
      </div>
     </div>
     {row.bonuses.length>0&&<div className="bond-bonuses" aria-label={`${name}生效的礼装`}>
      {row.bonuses.map(bonus=><BonusTile key={`${bonus.slot}-${bonus.equipKey}`} bonus={bonus} catalog={catalog}/>)}
     </div>}
    </article>;
   })}
  </>}
 </section>;
}
