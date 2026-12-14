import {Fragment,useCallback,useEffect,useMemo,useRef,useState} from 'react';
import type {ReactNode} from 'react';
import type {FormEvent} from 'react';
import {AlertTriangle,CheckCircle2,ChevronRight,Copy,ListOrdered,LoaderCircle,MapPin,MessageSquarePlus,Search,Send,Sparkles,Square,ThumbsUp,Upload,UserRound,X} from 'lucide-react';
import {api,apiEventStream} from './api';
import {RosterSlot,useCommonTeamLookups} from './CommonTeamsDialog';
import type {RosterMark} from './CommonTeamsDialog';
import {CHOICE_LETTERS,TRAINING_STEP,THINKING_LEVELS,THINKING_SHORT,choiceStatus,pickChoice,applyAiTeamEvent,beginTurn,chatRequestBody,chatThinking,endTurn,readChatStream,FIT_LABEL,initialAiTeamState,loadThinkingLevel,mergeSteps,readAiQuests,readAiTeamStatus,readRankedPage,saveThinkingLevel,splitRunningSteps,trainingNeeds} from './aiTeamModel';
import type {AiChoice,AiQuest,AiTeamState,AiTeamStatus,ChatMessage,Constraints,RankedPage,RankedTeam,ScanStatus,Substitution,ThinkingLevel,TrainingNeeds} from './aiTeamModel';
import type {MxuTaskPlan} from './aiTeamModel';
import {bondTeamSnapshot,planMemberLines,planSummary,planTurnLines,previewPlan,previewRoster,workshopCheck} from './aiPlanModel';
import type {Plan,PlanOutcome} from './aiPlanModel';
import {members} from './model';
import type {Catalog,Json} from './model';
import {BB_SERVANT_ID} from './aiTeamFun';
import {BBAvatar,ReplyText,Thinking} from './AiTeamBB';
import './commonTeams.css';
import './aiTeam.css';

type Props={open:boolean;onClose:()=>void;catalog:Catalog;data:Json;costLimit:number;disabled:boolean;
 onOpen:(teamId:number,substitution:Substitution|null)=>Promise<boolean>;onApplyPlan:(plan:Plan,base:Json,confirmed:boolean)=>PlanOutcome};

const message=(cause:unknown,fallback:string)=>cause instanceof Error&&!(cause instanceof TypeError)&&cause.message?cause.message:fallback;
const isAbort=(cause:unknown)=>cause instanceof DOMException&&cause.name==='AbortError';

function scanLabel(kind:string,scan:ScanStatus):string {
 if(!scan.available)return `${kind}：未扫描`;
 const time=scan.generatedAt?new Date(scan.generatedAt).toLocaleDateString('zh-CN',{month:'2-digit',day:'2-digit'}):'';
 return `${kind} ${scan.count}${scan.scanComplete?'':'（部分扫描）'}${time?` · ${time}`:''}`;
}

function StatusChips({status}:{status:AiTeamStatus|null}){
 if(!status)return <div className="ai-team-chips"><span className="chip">正在读取状态…</span></div>;
 const {servants,equips}=status.inventory,complete=servants.scanComplete&&equips.scanComplete;
 return <div className="ai-team-chips" aria-label="AI 组队状态">
  <span className={`chip ${complete?'':'amber'}`} title={complete?'持有清单来自 MXU「构建个人从者礼装库」':'未完整扫描时无法判断“未持有”。可在 MXU 运行「构建个人从者礼装库」任务'}>{scanLabel('从者',servants)} · {scanLabel('礼装',equips)}</span>
  <span className="chip" title="在对话里说过的练度，例如“高扬是宝 1”">练度已登记 {status.training.count} 名</span>
  {!status.model.configured&&<span className="chip amber" title={status.model.problem??undefined}>模型未配置</span>}
 </div>;
}

/** Model and thinking level, right above the input. A change applies from the next message, also mid-turn. */
function ThinkingBar({model,thinking,onThinking}:{model:string;thinking:ThinkingLevel;onThinking:(level:ThinkingLevel)=>void}){
 return <div className="ai-team-thinking-bar">
  <span className="ai-team-thinking-model" title="模型来自 MXU 设置">{model}</span>
  <div className="ai-team-thinking-levels" role="radiogroup" aria-label="思考强度" title="思考强度越高，回答越慢，也越能处理昵称和复杂要求。只影响本浏览器，默认跟随 MXU 设置；从下一条消息开始生效">
   {THINKING_LEVELS.map(level=><button key={level} type="button" role="radio" aria-checked={thinking===level} className={thinking===level?'active':''} onClick={()=>onThinking(level)}>{THINKING_SHORT[level]}</button>)}
  </div>
 </div>;
}

function marksFor(item:RankedTeam,substitutions:Substitution[],servantName:(id:number)=>string):Map<number,RosterMark> {
 const marks=new Map<number,RosterMark>();
 for(const slot of item.fit.missing)marks.set(slot,{tone:'missing',label:'未持有'});
 for(const need of trainingNeeds(item.fit.confirm))marks.set(need.slot,{tone:'confirm',label:needLabel(need)});
 for(const sub of substitutions)if(sub.teamId===item.team.id)marks.set(sub.slot,{tone:'substitute',label:`换成 ${servantName(sub.svtId)}`});
 return marks;
}

const needLabel=(need:TrainingNeeds)=>[need.np!==null?`宝${need.np}`:'',need.skills?`技${need.skills.map(level=>level??'?').join('/')}`:''].filter(Boolean).join(' ')+'？';

type TrainingBody={np?:number;skills?:number[]};

const GREETING='前辈，告诉 BB 主输出是谁，或者直接指定前排吧♪ 局部修改会直接写入草稿，可以撤销。多人换阵或补位时，先看预览再点「应用」。';
const SUGGESTIONS=['打狂冠位战，用摩根 + 水 C 呆 + 助战水 C 呆，剩下的位置按羁绊最大化配','排一组 MXU 任务，摩根升到 90 级，水 C 呆升到 80 级','梅林强不强？','帮我找 90++ 的 3T 周回队'];

function MxuImportGuide({guide}:{guide:string}){
 return <p className="ai-mxu-guide">{guide}</p>;
}

function TaskPlanCard({plan}:{plan:MxuTaskPlan}){
 const [copy,setCopy]=useState<'idle'|'ok'|'manual'>('idle');
 const details=useRef<HTMLDetailsElement>(null),area=useRef<HTMLTextAreaElement>(null);
 const copyText=async()=>{
  try{
   await navigator.clipboard.writeText(plan.text);
   setCopy('ok');
  }catch{
   setCopy('manual');
   if(details.current)details.current.open=true;
   area.current?.focus();
   area.current?.select();
  }
 };
 return <section className="ai-mxu" aria-label="MXU 任务编排">
  <header><ListOrdered size={16} aria-hidden="true"/><strong>MXU 任务编排</strong><span>{plan.tasks.length} 项 · 待导入</span></header>
  <ol>{plan.tasks.map((row,i)=><li key={i}>
   <span className="ai-mxu-index">{i+1}</span>
   <div><strong>{row.title}</strong>
    {row.task!==row.title&&<small>{row.task}</small>}
    {row.resources.length>0&&<small>适用资源 · {row.resources.join('、')}</small>}
    {row.settings.length>0&&<details><summary>任务设置 · {row.settings.length}</summary>
     {row.settings.map((setting,j)=><small key={j}>{setting}</small>)}
    </details>}
   </div>
  </li>)}</ol>
  {plan.notes.map(note=><p key={note}>{note}</p>)}
  {plan.tasks.map((row,i)=>row.warning&&<div key={i} className="ai-mxu-warning" role="note">
   <AlertTriangle size={16} aria-hidden="true"/>
   <div><strong>{row.warning.title}</strong>{plan.tasks.length>1&&<span> · 第 {i+1} 项</span>}
    <p>{row.warning.message}</p>
   </div>
  </div>)}
  <button type="button" className="button primary" onClick={copyText}>
   {copy==='ok'?<CheckCircle2 size={15}/>:<Copy size={15}/>}{copy==='ok'?'已复制 MXU 导入文本':'复制 MXU 导入文本'}
  </button>
  <details ref={details}><summary>查看导入文本</summary>
   <textarea ref={area} aria-label="MXU 导入文本" rows={3} readOnly spellCheck={false} value={plan.text} onFocus={event=>event.target.select()}/>
  </details>
  {copy==='manual'&&<p role="alert">浏览器未允许复制。请选中上面的整段文本，按 Ctrl+C 复制。</p>}
  <MxuImportGuide guide={plan.guide}/>
 </section>;
}

/** The service keeps the three skills together, so a skill confirmation asks for all three explicit levels. */
function TrainingConfirm({need,name,busy,onSave}:{need:TrainingNeeds;name:string;busy:boolean;onSave:(body:TrainingBody)=>void}){
 const [open,setOpen]=useState(false);
 const [np,setNp]=useState(String(need.np??'')),[skills,setSkills]=useState((need.skills??[]).map(level=>String(level??'')));
 if(!open)return <button type="button" className="text-button" disabled={busy} onClick={()=>setOpen(true)}>确认{name}的练度</button>;
 const field=(label:string,value:string,max:number,change:(value:string)=>void,key?:number):ReactNode=><label key={key} className="ai-team-level"><span>{label}</span><input type="number" required min={1} max={max} value={value} disabled={busy} onChange={event=>change(event.target.value)}/></label>;
 return <form className="ai-team-training" onSubmit={event=>{event.preventDefault();onSave({...(need.np!==null?{np:Number(np)}:{}),...(need.skills?{skills:skills.map(Number)}:{})});setOpen(false);}}>
  <b>{name}</b>
  {need.np!==null&&field('宝具',np,5,setNp)}
  {need.skills&&skills.map((value,index)=>field(`技能${index+1}`,value,10,next=>setSkills(current=>current.map((item,i)=>i===index?next:item)),index))}
  <button type="submit" className="button" disabled={busy}>保存</button><button type="button" className="text-button" onClick={()=>setOpen(false)}>取消</button>
 </form>;
}

function TeamResult({item,recommended,substitution,marks,lookups,busy,onOpen,onConfirm}:{item:RankedTeam;recommended:boolean;substitution:Substitution|null;marks:Map<number,RosterMark>;lookups:ReturnType<typeof useCommonTeamLookups>;busy:boolean;onOpen:()=>void;onConfirm:(svtId:number,body:TrainingBody)=>void}){
 const {team,fit}=item,grandRows=team.servants.some(member=>member?.grandSvt);
 return <li className={`common-team-card ai-team-card ${recommended?'recommended':''}`}>
  <div className="common-team-card-heading"><div><h3 title={team.name}>{team.name}</h3><span className="common-team-author"><UserRound size={12} aria-hidden="true"/><span title={team.author}>{team.author}</span><code>#{team.id}</code></span></div><span className="common-team-votes" title={`${team.upvotes} 个赞，${team.downvotes} 个踩`}><ThumbsUp size={14} aria-hidden="true"/>{team.upvotes}</span></div>
  <div className="ai-team-fit">
   {recommended&&<span className="chip"><Sparkles size={12} aria-hidden="true"/>推荐</span>}
   <span className={`chip ${fit.status==='usable'?'':'amber'}`}>{FIT_LABEL[fit.status]}</span>
   <span className="chip">{team.turnCount===null?'回合未记录':`${team.turnCount} 回合`}</span>
   {fit.cost!==null&&<span className="chip">COST {fit.cost}</span>}
   {fit.confirm.length>0&&<span className="chip amber">{trainingNeeds(fit.confirm).length} 名从者练度待确认</span>}
  </div>
  <ol className="common-team-roster">{team.servants.map((member,index)=><RosterSlot key={index} member={member} position={index+1} {...lookups} grandRows={grandRows} mark={marks.get(index)}/>)}</ol>
  {fit.notes.length>0&&<p className="ai-team-notes">{fit.notes.join('；')}</p>}
  <div className="common-team-card-footer"><div className="ai-team-confirms">{trainingNeeds(fit.confirm).map(need=><TrainingConfirm key={need.svtId} need={need} name={lookups.servants.get(need.svtId)?.name??`从者 #${need.svtId}`} busy={busy} onSave={body=>onConfirm(need.svtId,body)}/>)}</div>
   <button type="button" className="button primary common-team-import" disabled={busy} onClick={onOpen}><Upload size={15}/><span>{substitution?'替换后在编辑器中打开':'在编辑器中打开'}</span></button></div>
 </li>;
}

/** Steps come from the service; a recorded-training step is the authoritative "saved" signal, so it gets a check. */
function Step({text,current}:{text:string;current:boolean}){
 const saved=text.startsWith(TRAINING_STEP);
 return <li className={`ai-team-step ${current?'current':''} ${saved?'saved':''}`}>{saved?<CheckCircle2 size={13} aria-hidden="true"/>:<span className="diamond" aria-hidden="true"/>}<span>{text}</span></li>;
}

function ChoiceCard({choice,picked,status,locked,onPick}:{choice:AiChoice;picked?:number;status:'open'|'picked'|'expired';locked:boolean;onPick:(option:number)=>void}){
 return <article className={`ai-team-choice ${status}`} aria-label={choice.question}>
  <h3>{choice.question}</h3>
  <ol>{choice.options.map((option,index)=><li key={index}>
   <button type="button" className={picked===index?'picked':''} disabled={status!=='open'||locked} aria-pressed={picked===index} onClick={()=>onPick(index)}>
    <span className="ai-team-choice-letter" aria-hidden="true">{picked===index?<CheckCircle2 size={14}/>:CHOICE_LETTERS[index]}</span>
    <span className="ai-team-choice-text"><b>{option.label}{choice.recommended===index+1&&<span className="ai-team-choice-recommended">推荐</span>}</b><small>{option.detail}</small></span>
   </button>
  </li>)}</ol>
  {status==='expired'&&<p className="ai-team-choice-note">已直接回复，这张选择卡已过期。</p>}
 </article>;
}

function PlanPreview({plan,data,catalog,busy,onApply,outcome}:{plan:Plan;data:Json;catalog:Catalog;busy:boolean;onApply?:()=>void;outcome:PlanOutcome}){
 const result=useMemo(()=>previewPlan(data,plan,catalog),[data,plan,catalog]);
 const lookups=useCommonTeamLookups(catalog);
 const roster=useMemo(()=>previewRoster(data,plan,result.draft),[data,plan,result]),lines=useMemo(()=>planTurnLines(plan,catalog,members(result.draft)),[plan,catalog,result]),fields=useMemo(()=>planMemberLines(plan,catalog),[plan,catalog]);
 const lineup=outcome==='confirm'||outcome==='applied';
 const mystic=plan.mysticCodeId===null?null:catalog.mysticCodes.find(code=>code.id===plan.mysticCodeId);
 const bond=plan.bond,bondLabels={equip1:'普通礼装',equip2:'羁绊礼装',equip3:'追加礼装'};
 const title=lineup?'方案预览':outcome==='updated'?'已更新草稿':outcome==='unchanged'?'与当前草稿相同':'未更新草稿';
 return <article className="common-team-card ai-team-card ai-team-plan" aria-label={title}>
  <div className="common-team-card-heading"><h3>{title}</h3>
   {outcome==='updated'&&<span className="ai-team-plan-applied"><CheckCircle2 size={13}/>Ctrl+Z 撤销</span>}
   {bond&&<span className="chip" title={`COST ${bond.summary.beforeCost} → ${bond.summary.afterCost} / ${bond.summary.costLimit}`}>羁绊 {bond.summary.beforeBond}→{bond.summary.afterBond}</span>}</div>
  {(lineup||roster.some(slot=>slot.changed))&&<ol className="common-team-roster">{roster.map((slot,index)=><RosterSlot key={index} member={slot.member} position={index+1} {...lookups} grandRows={false} mark={slot.mark}
   className={slot.changed?'ai-team-slot-changed':slot.member?'ai-team-slot-kept':''}/>)}</ol>}
  {fields.length>0&&<ul className="ai-team-plan-turns ai-team-plan-fields">{fields.map(line=><li key={line} title={line}><span>{line}</span></li>)}</ul>}
  {(mystic||lines.length>0)&&<ul className="ai-team-plan-turns">
   {mystic&&<li className="ai-team-plan-mystic">{mystic.image&&<img src={mystic.image} alt=""/>}<span>{mystic.name}</span></li>}
   {lines.map(line=><li key={line.turn} className={line.issue?'issue':''} title={line.text}>{line.issue&&<AlertTriangle size={12} aria-label="有待确认的动作"/>}<span>{line.text}</span></li>)}
  </ul>}
  {bond&&<details className="ai-team-plan-issues"><summary>羁绊优化改动 · COST {bond.summary.beforeCost} → {bond.summary.afterCost} / {bond.summary.costLimit}</summary>
   <ul>{bond.changes.map(row=><li key={row.slot}>
    第 {row.slot} 位 · {row.added?'补位 ':''}{row.name}
    {row.equips.map(item=><span key={item.field}> · {bondLabels[item.field]} {item.from??'空'} → {item.to??'空'}</span>)}
   </li>)}{bond.warnings.map(warning=><li key={warning}>{warning}</li>)}</ul>
  </details>}
  {result.failed.length>0&&<div className="ai-team-plan-issues"><b>未能写入</b><ul>{result.failed.map((item,index)=><li key={index}>{item}</li>)}</ul></div>}
  {plan.workshop&&plan.workshop.errors.length>0&&<div className="ai-team-plan-issues"><b>生成时发现保存阻断</b>
   <ul>{plan.workshop.errors.map((item,index)=><li key={index}>{item}</li>)}</ul></div>}
  {plan.workshop&&plan.workshop.warnings.length>0&&<details className="ai-team-plan-issues"><summary>工坊提醒 · {plan.workshop.warnings.length} 条</summary>
   <ul>{plan.workshop.warnings.map((item,index)=><li key={index}>{item}</li>)}</ul></details>}
  {plan.unresolved.length>0&&<div className="ai-team-plan-issues"><b>待确认</b><ul>{plan.unresolved.map((item,index)=><li key={index}>{item.text}</li>)}</ul></div>}
  {outcome==='incomplete'&&<p className="ai-team-plan-issues">本次修改未完整确认，请补充后再试。</p>}
  {outcome==='stale'&&<p className="ai-team-plan-issues">草稿已变化或正在保存，请按当前编队重新提出修改。</p>}
  {lineup&&<div className="common-team-card-footer">
   {outcome==='applied'?<span className="ai-team-plan-applied"><CheckCircle2 size={13} aria-hidden="true"/>已应用到工坊</span>
    :onApply?<button type="button" className="button primary" disabled={busy} onClick={onApply}>应用</button>
    :<span className="muted">这份预览已过期</span>}
  </div>}
 </article>;
}

export function AiTeamPanel({open,onClose,catalog,data,costLimit,disabled,onOpen,onApplyPlan}:Props){
 const lookups=useCommonTeamLookups(catalog);
 const servantName=useCallback((id:number)=>lookups.servants.get(id)?.name??`从者 #${id}`,[lookups.servants]);
 const [status,setStatus]=useState<AiTeamStatus|null>(null),[statusError,setStatusError]=useState('');
 const [state,setState]=useState<AiTeamState>(initialAiTeamState);
 const lastPlan=[...state.messages].reverse().find(item=>item.role==='plan');
 const pending=lastPlan?.outcome==='confirm'&&lastPlan.base===data?lastPlan:null;
 const [input,setInput]=useState(''),[query,setQuery]=useState(''),[questResults,setQuestResults]=useState<AiQuest[]|null>(null);
 const [working,setWorking]=useState(false);
 const [savedThinking,setSavedThinking]=useState<ThinkingLevel|null>(()=>loadThinkingLevel());
 const thinking=chatThinking(savedThinking,status);
 const chooseThinking=(level:ThinkingLevel)=>{setSavedThinking(level);saveThinkingLevel(level);};
 const stream=useRef<AbortController|null>(null),thread=useRef<HTMLOListElement|null>(null);
 const follow=useRef(true);
 const input$=useRef<HTMLTextAreaElement|null>(null);

 const loadStatus=useCallback(async()=>{
  try{setStatus(readAiTeamStatus(await api('/ai-team/status')));setStatusError('');}
  catch(cause){setStatusError(message(cause,'无法读取 AI 组队状态，请检查本地服务后点击“重试”。'));}
 },[]);
 useEffect(()=>{if(open)void loadStatus();},[open,loadStatus]);
 // Closing the drawer keeps the conversation running. Abort only on unmount.
 useEffect(()=>()=>stream.current?.abort(),[]);

 // Paging and re-ranking reuse the constraints the page was ranked with; a fresh manual search starts from the editor's COST.
 const search=useCallback(async(questKey:string,offset=0,constraints:Constraints={require:[],exclude:[],costLimit})=>{
  setWorking(true);setState(current=>({...current,error:''}));
  try{
   const page:RankedPage=readRankedPage(await api('/ai-team/search','POST',{questKey,offset,constraints}));
   setState(current=>({...current,questKey,page:offset&&current.page?.questKey===questKey?{...page,teams:[...current.page.teams,...page.teams]}:page,...(offset?{}:{recommend:[],substitutions:[]})}));
  }catch(cause){setState(current=>({...current,error:message(cause,'未能查询分享队伍，请检查网络后重试。')}));}
  finally{setWorking(false);}
 },[costLimit]);

 // Only complete responses and explicit confirmations may change the draft.
 // Keep each receipt tied to what the user was editing when the request started.
 const deliver=(plan:Plan,confirmed:boolean)=>{
  const outcome=onApplyPlan(plan,data,confirmed);
  setState(current=>({...current,messages:current.messages.map(item=>
   item.role==='plan'&&item.plan===plan?{...item,base:data,outcome}:item)}));
 };
 const send=async(text:string)=>{
  const trimmed=text.trim();if(!trimmed||state.running)return;
  const controller=new AbortController();stream.current=controller;follow.current=true;
  setInput('');setState(current=>beginTurn(current,trimmed));
  try{
   let proposal:Plan|undefined,failed=false;
   const body=await apiEventStream('/ai-team/chat',chatRequestBody({stream:true,checkPreview:true,resumePreview:!!pending,conversationId:state.conversationId,message:trimmed,costLimit,plan:planSummary(data),bondTeam:bondTeamSnapshot(data)},thinking),controller.signal);
   const finished=await readChatStream(body,async items=>{
    controller.signal.throwIfAborted();
    setState(current=>items.reduce(applyAiTeamEvent,current));
    for(const item of items){
     if(item.event==='plan')proposal=item.data;
     if(item.event==='error')failed=true;
     if(item.event==='check'){
      const result=workshopCheck(data,item.data.plan,catalog,costLimit);
      await api('/ai-team/check','POST',{id:item.data.id,...result},controller.signal);
     }
    }
   });
   if(stream.current===controller&&finished&&!failed&&proposal&&!controller.signal.aborted)deliver(proposal,false);
   if(stream.current===controller)setState(current=>endTurn(current,finished?'done':'interrupted'));
  }catch(cause){
   if(stream.current!==controller)return;
   if(!isAbort(cause))controller.abort(); // Stop the service's turn too, instead of reading on after a bad frame.
   setState(current=>endTurn({...current,error:isAbort(cause)?'':message(cause,'')},isAbort(cause)?'stopped':'interrupted'));
  }finally{
   if(stream.current===controller){
    stream.current=null;
    void loadStatus();
   }
  }
 };

 const restart=()=>{stream.current?.abort();stream.current=null;setState(initialAiTeamState());setQuestResults(null);setInput('');};

 const findQuests=async(event:FormEvent)=>{
  event.preventDefault();if(!query.trim())return;
  setWorking(true);
  try{setQuestResults(readAiQuests(await api(`/ai-team/quests?${new URLSearchParams({q:query.trim()})}`)));}
  catch(cause){setState(current=>({...current,error:message(cause,'关卡搜索失败，请稍后重试。')}));}
  finally{setWorking(false);}
 };

 // Only the fields the player just confirmed are sent; omitted fields keep their stored values.
 const confirm=async(svtId:number,body:TrainingBody)=>{
  try{await api(`/ai-team/training/${svtId}`,'PUT',body);}
  catch(cause){setState(current=>({...current,error:message(cause,'练度未能保存，请重试。')}));return;}
  await loadStatus();
  if(state.page)await search(state.page.questKey,0,state.page.constraints);
 };

 const teams=state.page?.teams??[];
 const quest=[...state.quests,...(questResults??[])].find(item=>item.key===state.questKey);
 const stepLines=useMemo(()=>mergeSteps(state.steps),[state.steps]);
 const running=splitRunningSteps(stepLines);
 const lastUser=state.messages.map(item=>item.role).lastIndexOf('user');
 // A running turn holds back only what is sent as a message, since one conversation runs one turn at a time.
 // Typing, opening a shared team, applying a preview and saving training read or write the workshop and stay open.
 const chat=status?.model.configured===true,busy=disabled||working,waiting=disabled||state.running;
 const messages:ChatMessage[]=state.partial?[...state.messages,{role:'assistant',text:state.partial}]:state.messages;
 useEffect(()=>{
  const list=thread.current,scroller=list?.parentElement;
  if(!open||!list||!scroller)return;
  // Follow the reply as it wraps. Leave the viewport alone when the reader scrolls up.
  const below=()=>Math.round(list.getBoundingClientRect().bottom-scroller.getBoundingClientRect().bottom);
  const track=()=>{follow.current=below()<=0;};
  const resize=new ResizeObserver(()=>{if(follow.current)scroller.scrollTop+=Math.max(0,below());});
  resize.observe(list);
  scroller.addEventListener('scroll',track);
  return ()=>{resize.disconnect();scroller.removeEventListener('scroll',track);};
 },[open,chat]);
 const bb=lookups.servants.get(BB_SERVANT_ID);
 const suggest=(text:string)=>{setInput(text);input$.current?.focus();};

 return <aside className="ai-team-drawer" hidden={!open} aria-label="AI 组队">
  <header className="ai-team-drawer-head">
   <div className="ai-team-drawer-title"><div><span className="eyebrow">BB CHANNEL ♪</span><h2>AI 组队</h2></div><div className="ai-team-drawer-actions"><button type="button" className="icon" title="新对话" aria-label="开始新对话" disabled={!state.messages.length&&!state.page} onClick={restart}><MessageSquarePlus size={18}/></button><button type="button" className="icon" aria-label="关闭 AI 组队" onClick={onClose}><X size={18}/></button></div></div>
   <StatusChips status={status}/>
  </header>
  <div className="ai-team-scroll" aria-live="polite">
   {status&&!(status.inventory.servants.scanComplete&&status.inventory.equips.scanComplete)&&<p className="hint"><AlertTriangle size={15}/><span>持有清单不完整。可以直接指定主输出或前排，未扫描到的从者和礼装需要自行确认。</span></p>}
   {statusError&&<div className="error-banner" role="alert"><AlertTriangle size={18}/><span>{statusError}</span><button className="text-button" onClick={()=>void loadStatus()}>重试</button></div>}
   {chat?<ol className="ai-team-messages" ref={thread}>
    {!state.messages.length&&<li className="ai-team-welcome">
     <div className="ai-team-turn assistant"><BBAvatar bb={bb}/><div className="ai-team-bubble assistant" data-greeting={GREETING}><ReplyText animate={open} text={GREETING}/></div></div>
     <div className="ai-team-suggestions" aria-label="试试这样问">{SUGGESTIONS.map(text=><button key={text} type="button" className="ai-team-suggestion" disabled={disabled} onClick={()=>suggest(text)}>{text}</button>)}</div>
    </li>}
    {messages.map((item,index)=><Fragment key={item.role==='assistant'&&index===messages.length-1?'answer-'+lastUser:index}>
     {item.role==='choice'
      ?<li><ChoiceCard choice={item.choice} picked={item.picked} status={choiceStatus(state.messages,index)} locked={waiting}
        onPick={option=>{const pick=pickChoice(state,index,option);if(pick){setState(pick.state);void send(pick.message);}}}/></li>
      :item.role==='mxuTasks'
      ?<li><TaskPlanCard plan={item.plan}/></li>
      :item.role==='plan'
      ?item.outcome&&item.base&&<li><PlanPreview plan={item.plan} data={item.base} catalog={catalog} busy={busy||state.running} outcome={item.outcome} onApply={pending===item?()=>deliver(item.plan,true):undefined}/></li>
      :item.role==='user'
      ?<li className="ai-team-bubble user"><p>{item.text}</p></li>
      :<li className="ai-team-turn assistant"><BBAvatar bb={bb}/><div className="ai-team-bubble assistant">
       <ReplyText text={item.text} animate={open&&index===messages.length-1&&(state.running||state.done)} streaming={!!state.partial&&index===messages.length-1}>
        {item.mxuGuide&&<MxuImportGuide guide={item.mxuGuide}/>}
        {item.note&&<small title={item.sent?.map(summary=>`发给模型：${summary}`).join('\n')}>{item.note}</small>}
       </ReplyText>
      </div></li>}
     {index===lastUser&&state.steps.length>0&&<li className="ai-team-steps">
      {state.running?<ol>
        {running.folded.length>0&&<li><details><summary><ChevronRight size={13} aria-hidden="true"/>已完成 {running.foldedSteps} 步</summary>
         <ol>{running.folded.map((line,lineIndex)=><Step key={lineIndex} text={line.text} current={false}/>)}</ol></details></li>}
        {running.open.map((line,lineIndex)=><Step key={running.folded.length+lineIndex} text={line.text} current={lineIndex===running.open.length-1}/>)}
       </ol>
       :<details><summary><ChevronRight size={13} aria-hidden="true"/>BB 做了 {state.steps.length} 件事</summary><ol>{stepLines.map((line,lineIndex)=><Step key={lineIndex} text={line.text} current={false}/>)}</ol></details>}
     </li>}
     {index===lastUser&&state.running&&!state.partial&&index===messages.length-1&&<Thinking/>}
    </Fragment>)}
    {state.questChoice&&state.quests.length>0&&<li className="ai-team-quest-choices" aria-label="请选择关卡">{state.quests.map(item=><button key={item.key} type="button" className={`button ${state.questKey===item.key?'primary':''}`} disabled={waiting} onClick={()=>void send(`就打 ${item.name}（key: ${item.key}）`)}><MapPin size={14}/>{item.name}{item.detail&&<small>{item.detail}</small>}</button>)}</li>}
   </ol>:<>
    {status&&<div className="hint"><AlertTriangle size={15}/><span>{status.model.problem??'请在 MXU 设置 → AI 组队配置模型'}<br/>保存设置后，关闭并重新打开「AI 组队」即可对话。现在也可以按关卡查找分享队伍。</span></div>}
    {questResults&&<ol className="ai-team-quest-choices">{questResults.length?questResults.map(item=><li key={item.key}><button type="button" className={`button ${state.questKey===item.key?'primary':''}`} disabled={busy} onClick={()=>void search(item.key)}><MapPin size={14}/>{item.name}{item.detail&&<small>{item.detail}</small>}</button></li>):<li className="muted">没有找到这个关卡，换个说法试试，例如从者名加“幕间”。</li>}</ol>}
   </>}
   {state.error&&<div className="error-banner" role="alert"><AlertTriangle size={18}/><span>{state.error}</span></div>}
   {quest&&<div className="ai-team-quest"><b>{quest.name}</b>{quest.detail&&<span>{quest.detail}</span>}{state.page&&<span>共 {state.page.total} 支分享队伍</span>}</div>}
   {(working&&!state.page)&&<p className="ai-team-step"><LoaderCircle size={14} className="common-teams-spinner"/>正在查询…</p>}
   {state.page&&!teams.length&&<p className="hint"><Search size={15}/><span>这一页没有你能用的分享队伍。{state.page.nextOffset!==null?'可以继续查看下一页。':'这个关卡的分享队伍都需要你没有的从者，或缺 2 人以上。'}</span></p>}
   {teams.length>0&&<ul className="common-teams-list ai-team-list">{teams.map(item=>{
    const substitution=state.substitutions.find(sub=>sub.teamId===item.team.id)??null;
    return <TeamResult key={item.team.id} item={item} recommended={state.recommend.includes(item.team.id)} substitution={substitution} marks={marksFor(item,state.substitutions,servantName)} lookups={lookups} busy={busy} onOpen={()=>void onOpen(item.team.id,substitution)} onConfirm={(svtId,body)=>void confirm(svtId,body)}/>;
   })}</ul>}
   {state.page?.nextOffset!=null&&<button type="button" className="button full" disabled={busy} onClick={()=>void search(state.page!.questKey,state.page!.nextOffset!,state.page!.constraints)}>{working?'正在加载…':'查看更多分享队伍'}</button>}
  </div>
  {chat&&status&&<ThinkingBar model={status.model.model} thinking={thinking??status.model.thinking} onThinking={chooseThinking}/>}
  {chat?<form className="ai-team-input" onSubmit={event=>{event.preventDefault();void send(input);}}>
   <label className="field"><span className="visually-hidden">对 AI 说</span><textarea id="ai-team-input" ref={input$} rows={2} value={input} placeholder="跟 BB 说说要打哪关，或者直接描述编队和回合" onChange={event=>setInput(event.target.value)} onKeyDown={event=>{if(event.key==='Enter'&&!event.shiftKey&&!event.nativeEvent.isComposing){event.preventDefault();void send(input);}}}/></label>
   {state.running?<button type="button" className="button" onClick={()=>stream.current?.abort()}><Square size={14}/>停止</button>:<button type="submit" className="button primary" disabled={waiting||!input.trim()}><Send size={15}/>发送</button>}
  </form>:<form className="ai-team-input" onSubmit={event=>void findQuests(event)}>
   <label className="field"><span className="visually-hidden">关卡</span><input id="ai-team-quest" value={query} disabled={disabled} placeholder="关卡，例如：摩根 幕间物语、90++" onChange={event=>setQuery(event.target.value)}/></label>
   <button type="submit" className="button primary" disabled={busy||!query.trim()}><Search size={15}/>查找</button>
  </form>}
 </aside>;
}
