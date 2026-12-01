import {useEffect,useState} from 'react';
import {SlidersHorizontal} from 'lucide-react';
import type {Catalog,Json} from './model';
import {PreferredAttackerControl} from './PreferredAttackerControl';
import {ServantPickerButton} from './ServantPickerButton';
import {advancedStrategyOf,advancedStrategyIssues,parseNativeStrategyOverrides,strategyInteger,strategyObject,FILL_PRIORITIES,STRATEGY_PRESETS} from './advancedStrategy';

function StrategyNumber({label,value,min,max,onCommit,onError,onValidity,onInvalid,optional=false}:{label:string;value:number|null;min:number;max:number;onCommit:(value:number|null)=>void;onError:(message:string)=>void;onValidity:(message:string)=>void;onInvalid:(text:string)=>void;optional?:boolean}){
 const [text,setText]=useState(value==null?'':String(value));
 useEffect(()=>{setText(value==null?'':String(value));onValidity('');},[value]);
 return <label className="field"><span>{label}</span><input aria-label={label} type="number" min={min} max={max} step={1} placeholder={optional?'未指定':undefined} value={text} onChange={e=>{setText(e.target.value);try{if(!optional||e.target.value.trim())strategyInteger(e.target.value,min,max,label);onValidity('');}catch(error){onValidity((error as Error).message);onInvalid(e.target.value);}}} onBlur={()=>{try{onCommit(optional&&!text.trim()?null:strategyInteger(text,min,max,label));}catch(e){onError((e as Error).message);}}}/></label>;
}

export function GlobalAdvancedStrategy({data,catalog,onChange,onError,onValidityChange,onChooseServant,onChooseOpeningServant}:{data:Json;catalog?:Catalog;onChange:(patch:Json)=>void;onError:(message:string)=>void;onValidityChange?:(message:string)=>void;onChooseServant?:()=>void;onChooseOpeningServant?:()=>void}){
 const value=advancedStrategyOf(data),opening=value.openingHand,documentIssues=advancedStrategyIssues(data);
 const nativeOpening=strategyObject(value.nativeStrategyOverrides)&&strategyObject(value.nativeStrategyOverrides.opening_hand)?value.nativeStrategyOverrides.opening_hand:{};
 const inheritedOpeningTarget=opening.servantId==null&&nativeOpening.servant_id!=null?String(nativeOpening.servant_id):null;
 const encoded=typeof value.nativeStrategyOverrides==='string'?value.nativeStrategyOverrides:JSON.stringify(value.nativeStrategyOverrides,null,2)??'{}';
 const [overrides,setOverrides]=useState(encoded),[colors,setColors]=useState(Array.isArray(opening.requiredColors)?opening.requiredColors.join(', '):String(opening.requiredColors??''));
 const [draftIssues,setDraftIssues]=useState<Record<string,string>>({});
 const validity=(key:string,message:string)=>setDraftIssues(previous=>({...previous,[key]:message}));
 useEffect(()=>onValidityChange?.(Object.values(draftIssues).filter(Boolean).join('；')),[draftIssues,onValidityChange]);
 useEffect(()=>()=>onValidityChange?.(''),[onValidityChange]);
 useEffect(()=>{setOverrides(encoded);validity('overrides','');},[encoded]);
 const colorKey=JSON.stringify(opening.requiredColors);
 useEffect(()=>{setColors(Array.isArray(opening.requiredColors)?opening.requiredColors.join(', '):String(opening.requiredColors??''));validity('colors','');},[colorKey]);
 const openingChange=(patch:Json)=>onChange({openingHand:patch});
 const issues=[...documentIssues,...Object.values(draftIssues).filter(Boolean)];
 const saveColors=()=>{const list=colors.toUpperCase().split(/[\s,，、]+/).filter(Boolean);if(!list.length||list.length>3||list.some(c=>!['B','A','Q'].includes(c))){onError('所需牌色请填写 1～3 项 B、A、Q，例如 B, Q；重复牌色表示需要多张。');return;}openingChange({requiredColors:list});};
 const saveOverrides=()=>{try{onChange({nativeStrategyOverrides:parseNativeStrategyOverrides(overrides)});}catch(e){onError((e as Error).message);}};
 return <details className="battle-action-inspector global-advanced-strategy" id="global-advanced-strategy">
  <summary><SlidersHorizontal size={18}/><span>全局高级策略</span><small>{STRATEGY_PRESETS.find(([key])=>key===value.preset)?.[1]??'待修正'} · 最多 {String(value.maxTurns)} 回合</small></summary>
  <div className="global-strategy-body">
   <p className="global-strategy-help">作用于整场战斗。MXU 的「高级策略」选择「使用编辑器/chaldea配置」后生效；明确安排的技能、宝具和出卡顺序优先。未设置回合时也可使用。</p>
   {issues.length>0&&<div role="alert" className="global-strategy-errors">{issues.map(message=><p key={message}>{message}</p>)}</div>}
   <label className="field global-fill-priority"><span>补牌优先级</span><select aria-label="补牌优先级" value={String(value.fillPriority)} onChange={event=>onChange({fillPriority:event.target.value})}>{!FILL_PRIORITIES.some(([key])=>key===value.fillPriority)&&<option value={String(value.fillPriority)}>待修正：{String(value.fillPriority)}</option>}{FILL_PRIORITIES.map(([key,label])=><option key={key} value={key}>{label}</option>)}</select></label>
   <div className="global-strategy-grid"><label className="field"><span>连携策略</span><select aria-label="全局连携策略" value={value.preset} onChange={e=>onChange({preset:e.target.value})}>{!STRATEGY_PRESETS.some(([key])=>key===value.preset)&&<option value={value.preset}>无效预设：{String(value.preset)}</option>}{STRATEGY_PRESETS.map(([key,label])=><option key={key} value={key}>{label}</option>)}</select></label><StrategyNumber label="最大战斗回合" value={value.maxTurns} min={1} max={100} onCommit={maxTurns=>onChange({maxTurns})} onError={onError} onValidity={message=>validity('maxTurns',message)} onInvalid={maxTurns=>onChange({maxTurns})}/></div>
   {value.preset==='stars'&&<p className="global-strategy-help">尽量多补可用绿卡。没有可用绿卡时，按平衡策略评分。</p>}
   {value.preset==='same_color'&&<p className="global-strategy-help">方案回合优先补与首个已确认颜色的宝具同色的普通卡。方案外回合按红、蓝、绿的顺序优先组成同色链。</p>}
   <PreferredAttackerControl value={value.preferredAttacker} catalog={catalog} fillPriority={value.fillPriority} onChange={preferredAttacker=>onChange({preferredAttacker})} onChooseServant={onChooseServant}/>
   <label className="check-field"><input type="checkbox" checked={value.autoServantSkills===true} onChange={e=>onChange({autoServantSkills:e.target.checked})}/>自动补放从者技能</label><p className="global-strategy-help">当前回合没有方案或已超出方案时，自动使用可用的从者技能。需要选队友时，优先选当前前排的主输出。未设置或在前排找不到主输出时，选最靠左且确认拥有攻击宝具的从者。都无法确认时，选最靠左的前排从者。回合方案中指定的技能目标按方案执行。</p>
   <label className="check-field"><input type="checkbox" checked={opening.enabled===true} onChange={e=>openingChange({enabled:e.target.checked})}/>开局等待关键牌</label>
   {opening.enabled===true&&<fieldset className="global-opening-settings"><legend>开局等牌条件</legend><p className="global-strategy-help">在原计划首回合放技能前检查目标从者的牌。没有回合方案时跳过等待；有方案时仅适合从新战斗主界面启动。点击头像按钮选择目标从者；清除头像选择后仍会沿用微调中的目标。要按当前前排位置等待，请同时移除微调 opening_hand.servant_id。从者身份优先于前排位置。</p><div className="global-strategy-grid"><div className="field"><span>目标从者</span><ServantPickerButton value={opening.servantId} catalog={catalog} label="选择开局等牌目标从者" placeholder={inheritedOpeningTarget?`继承微调目标：${inheritedOpeningTarget}`:"未指定目标从者"} emptyHelp={inheritedOpeningTarget?"该从者身份优先于前排位置；可在微调中移除目标":"打开图鉴选择，或使用前排位置"} onChoose={onChooseOpeningServant} onClear={()=>openingChange({servantId:null})} clearLabel="清除开局等牌目标从者"/></div><StrategyNumber label="目标当前前排位置" value={opening.servantSlot} min={1} max={3} optional onCommit={servantSlot=>openingChange({servantSlot})} onError={onError} onValidity={message=>validity('servantSlot',message)} onInvalid={servantSlot=>openingChange({servantSlot})}/><label className="field"><span>所需牌色</span><input aria-label="开局等牌所需牌色" placeholder="B, Q" value={colors} onChange={e=>{setColors(e.target.value);const list=e.target.value.toUpperCase().split(/[\s,，、]+/).filter(Boolean);if(!list.length||list.length>3||list.some(c=>!['B','A','Q'].includes(c)))openingChange({requiredColors:e.target.value});validity('colors',!list.length||list.length>3||list.some(c=>!['B','A','Q'].includes(c))?'所需牌色必须为 1～3 项 B、A、Q。':'');}} onBlur={saveColors}/><small>B 红 / A 蓝 / Q 绿；重复表示多张</small></label><StrategyNumber label="最多普攻等待回合" value={opening.maxWaitTurns} min={0} max={5} onCommit={maxWaitTurns=>openingChange({maxWaitTurns})} onError={onError} onValidity={message=>validity('maxWaitTurns',message)} onInvalid={maxWaitTurns=>openingChange({maxWaitTurns})}/></div><p className="global-strategy-help">等待期间不释放原计划技能和宝具；0 表示只检查首回合，不满足即停止。</p></fieldset>}
   <label className="field global-strategy-json"><span>补牌策略微调（JSON）</span><textarea aria-label="全局补牌策略 JSON" rows={5} spellCheck={false} value={overrides} onChange={e=>{setOverrides(e.target.value);try{parseNativeStrategyOverrides(e.target.value);validity('overrides','');}catch(error){validity('overrides',(error as Error).message);onChange({nativeStrategyOverrides:e.target.value});}}} onBlur={saveOverrides}/></label><p className="global-strategy-help">留空或 {'{}'} 使用预设。补牌优先级按界面选择执行；尚未单独设置时可继承微调中的 fill_priority。「主输出偏好」选择位置或从者时，以该选项为准；未单独指定时保留微调中的主输出偏好。也可设置宝具颜色和链权重，例如 {'{"brave_chain_weight":20}'}。只补方案未固定的普通卡。{value.preset==='same_color'?'优先使用实际识别到的宝具颜色，未识别到时使用微调中指定的颜色。':'宝具颜色需要明确配置。'}当前不根据敌方血量、暴击率或增益图标判断。</p>
  </div>
 </details>;
}
