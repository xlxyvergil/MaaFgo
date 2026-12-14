import {readTeam} from './commonTeamsModel';
import type {CommonTeam} from './commonTeamsModel';
import {clone,replaceServant,setMember} from './model';
import type {Catalog,Json} from './model';
import {readPlan} from './aiPlanModel';
import type {Plan,PlanOutcome} from './aiPlanModel';

/** Contract: .dev/codex-prompts/AT-接口约定-AI组队.md. Readers reject drifted shapes instead of guessing. */
export type ScanStatus={available:boolean;scanComplete:boolean;count:number;generatedAt:string|null};
export type AiTeamStatus={inventory:{servants:ScanStatus;equips:ScanStatus};training:{count:number};model:{configured:boolean;model:string;thinking:ThinkingLevel;problem:string|null}};
export type ThinkingLevel='disabled'|'low'|'high'|'max';
export type QuestKind='grand'|'event'|'interlude'|'main';
export type AiQuest={key:string;kind:QuestKind;name:string;detail:string;questIds:number[];phase:number};
export type FitStatus='usable'|'replace'|'unknown'|'excluded';
export type TrainingField='np'|'skill1'|'skill2'|'skill3';
export type FitConfirm={slot:number;svtId:number;field:TrainingField;need:number;declared:number|null};
export type TeamFit={status:FitStatus;missing:number[];confirm:FitConfirm[];cost:number|null;notes:string[]};
export type RankedTeam={team:CommonTeam;fit:TeamFit};
export type Constraints={require:number[];exclude:number[];maxTurns?:number;costLimit:number};
export type RankedPage={questKey:string;total:number;nextOffset:number|null;teams:RankedTeam[];constraints:Constraints};
export type Substitution={teamId:number;slot:number;svtId:number};
/** A question the model asks with 2–4 options; the answer goes back as an ordinary message. */
export type AiChoice={question:string;options:{label:string;detail:string}[];recommended:number|null};
export type MxuTaskPlan={
 title:string;text:string;notes:string[];guide:string;
 tasks:{task:string;title:string;settings:string[];resources:string[];warning?:{title:string;message:string}}[];
};
export type AiTeamEvent=
 |{event:'conversation';data:{conversationId:string}}
 |{event:'delta';data:{text:string}}
 |{event:'step';data:{text:string}}
 |{event:'quests';data:{quests:AiQuest[]}}
 |{event:'teams';data:RankedPage}
 |{event:'training';data:{updated:{svtId:number;np?:number|null;skills?:number[]|null}[]}}
 |{event:'check';data:{id:string;plan:Plan}}
 |{event:'plan';data:Plan}
 |{event:'mxuTasks';data:MxuTaskPlan}
 |{event:'choice';data:AiChoice}
 |{event:'reply';data:{text:string;recommend:number[];substitutions:Substitution[];mxuGuide?:string}}
 |{event:'sent';data:{summary:string}}
 |{event:'error';data:{code:string;message:string}}
 |{event:'done';data:Record<string,never>};

const object=(value:unknown):value is Record<string,unknown>=>value!=null&&typeof value==='object'&&!Array.isArray(value);
const integer=(value:unknown,min=0):value is number=>typeof value==='number'&&Number.isSafeInteger(value)&&value>=min;
const text=(value:unknown)=>typeof value==='string'?value:'';
const invalid=(what:string)=>new Error(`AI 组队服务返回的${what}不完整，无法显示。请点击“重试”；若仍失败，请重新打开编辑器。`);
const QUEST_KINDS:QuestKind[]=['grand','event','interlude','main'];
const FIT_STATUSES:FitStatus[]=['usable','replace','unknown','excluded'];
const TRAINING_FIELDS:TrainingField[]=['np','skill1','skill2','skill3'];
export const THINKING_LEVELS:ThinkingLevel[]=['disabled','low','high','max'];
export const THINKING_SHORT:Record<ThinkingLevel,string>={disabled:'关',low:'低',high:'高',max:'最高'};
const THINKING_STORAGE_KEY='maafgo.aiTeam.thinking';
const thinkingLevel=(value:unknown):value is ThinkingLevel=>THINKING_LEVELS.includes(value as ThinkingLevel);

function browserStorage():Storage|null {
 try{return typeof window==='undefined'?null:window.localStorage;}catch{return null;}
}
/** The sidebar choice overrides the MXU default for this browser; null means follow MXU. */
export function loadThinkingLevel(storage?:Pick<Storage,'getItem'>|null):ThinkingLevel|null {
 try{const value=(storage===undefined?browserStorage():storage)?.getItem(THINKING_STORAGE_KEY);return thinkingLevel(value)?value:null;}
 catch{return null;}
}
export function saveThinkingLevel(level:ThinkingLevel,storage?:Pick<Storage,'setItem'>|null):boolean {
 try{const target=storage===undefined?browserStorage():storage;if(!target)return false;target.setItem(THINKING_STORAGE_KEY,level);return true;}
 catch{return false;}
}
/** The level a chat request sends: the saved sidebar choice, else the MXU setting from /status. */
export const chatThinking=(saved:ThinkingLevel|null,status:AiTeamStatus|null):ThinkingLevel|undefined=>saved??status?.model.thinking;
/** Without a known level the service falls back to the MXU setting. */
export const chatRequestBody=<T extends object>(fields:T,thinking:ThinkingLevel|undefined):T&{thinking?:ThinkingLevel}=>thinking?{...fields,thinking}:fields;

function readScan(value:unknown):ScanStatus {
 if(!object(value)||typeof value.available!=='boolean'||typeof value.scanComplete!=='boolean'||!integer(value.count))throw invalid('持有清单状态');
 return {available:value.available,scanComplete:value.scanComplete,count:value.count,generatedAt:typeof value.generatedAt==='string'?value.generatedAt:null};
}

export function readAiTeamStatus(value:unknown):AiTeamStatus {
 if(!object(value)||!object(value.inventory)||!object(value.training)||!object(value.model))throw invalid('状态');
 const model=value.model;
 if(!integer(value.training.count)||typeof model.configured!=='boolean'||!thinkingLevel(model.thinking)||typeof model.model!=='string')throw invalid('状态');
 return {inventory:{servants:readScan(value.inventory.servants),equips:readScan(value.inventory.equips)},training:{count:value.training.count},
  model:{configured:model.configured,model:model.model,thinking:model.thinking as ThinkingLevel,problem:typeof model.problem==='string'&&model.problem?model.problem:null}};
}

export function readAiQuest(value:unknown):AiQuest {
 if(!object(value)||typeof value.key!=='string'||!value.key||!QUEST_KINDS.includes(value.kind as QuestKind)||!text(value.name)
  ||!Array.isArray(value.questIds)||!value.questIds.length||!value.questIds.every(id=>integer(id,1))||!integer(value.phase,1))throw invalid('关卡');
 return {key:value.key,kind:value.kind as QuestKind,name:text(value.name),detail:text(value.detail),questIds:value.questIds as number[],phase:value.phase};
}

export function readAiQuests(value:unknown):AiQuest[] {
 if(!object(value)||!Array.isArray(value.quests))throw invalid('关卡列表');
 return value.quests.map(readAiQuest);
}

function readFit(value:unknown):TeamFit {
 if(!object(value)||!FIT_STATUSES.includes(value.status as FitStatus)||!Array.isArray(value.missing)||!value.missing.every(slot=>integer(slot)&&slot<6)
  ||!Array.isArray(value.confirm)||!Array.isArray(value.notes))throw invalid('方案评估');
 const confirm=value.confirm.map(item=>{
  if(!object(item)||!integer(item.slot)||item.slot>5||!integer(item.svtId,1)||!TRAINING_FIELDS.includes(item.field as TrainingField)||!integer(item.need,1)||(item.declared!==null&&!integer(item.declared,0)))throw invalid('方案评估');
  return {slot:item.slot,svtId:item.svtId,field:item.field as TrainingField,need:item.need,declared:item.declared as number|null};
 });
 return {status:value.status as FitStatus,missing:value.missing as number[],confirm,cost:integer(value.cost)?value.cost:null,notes:value.notes.map(note=>text(note)).filter(Boolean)};
}

const ids=(value:unknown):value is number[]=>Array.isArray(value)&&value.every(id=>integer(id,1));

function readConstraints(value:unknown):Constraints {
 if(!object(value)||!ids(value.require)||!ids(value.exclude)||!integer(value.costLimit,1)||(value.maxTurns!==undefined&&!integer(value.maxTurns,1)))throw invalid('队伍限制');
 return {require:value.require,exclude:value.exclude,costLimit:value.costLimit,...(value.maxTurns===undefined?{}:{maxTurns:value.maxTurns as number})};
}

/** Each team reuses the common-teams reader, so both views accept exactly the same summaries. */
export function readRankedPage(value:unknown):RankedPage {
 if(!object(value)||typeof value.questKey!=='string'||!integer(value.total)||(value.nextOffset!==null&&!integer(value.nextOffset,1))||!Array.isArray(value.teams))throw invalid('方案列表');
 const teams=value.teams.map(item=>{
  if(!object(item))throw invalid('方案列表');
  return {team:readTeam(item.team),fit:readFit(item.fit)};
 });
 return {questKey:value.questKey,total:value.total,nextOffset:value.nextOffset as number|null,teams,constraints:readConstraints(value.constraints)};
}

function isTaskPlan(data:unknown):data is MxuTaskPlan {
 const strings=(v:unknown)=>Array.isArray(v)&&v.every(s=>typeof s==='string');
 return object(data)&&!!text(data.title)&&!!text(data.guide)&&strings(data.notes)&&Array.isArray(data.tasks)&&data.tasks.length>0&&
  data.tasks.every(t=>object(t)&&!!text(t.task)&&!!text(t.title)&&strings(t.settings)&&strings(t.resources)&&
   (t.warning===undefined||(object(t.warning)&&!!text(t.warning.title)&&!!text(t.warning.message))))&&
  typeof data.text==='string'&&/^\[MXU\] [^\r\n]+\n[^:\r\n]+:\/\/tab-sharing\/v1\/[^/\r\n]+\/[\w-]+$/.test(data.text);
}

function readEvent(event:string,data:unknown):AiTeamEvent {
 switch(event){
  case 'conversation':if(object(data)&&typeof data.conversationId==='string'&&data.conversationId)return {event,data:{conversationId:data.conversationId}};break;
  case 'delta':
  case 'step':if(object(data)&&typeof data.text==='string')return {event,data:{text:data.text}};break;
  case 'quests':if(object(data))return {event,data:{quests:readAiQuests(data)}};break;
  case 'teams':return {event,data:readRankedPage(data)};
  case 'training':if(object(data)&&Array.isArray(data.updated)&&data.updated.every(item=>object(item)&&integer(item.svtId,1)))return {event,data:{updated:data.updated as {svtId:number}[]}};break;
  case 'check':if(object(data)&&typeof data.id==='string'&&data.id)return {event,data:{id:data.id,plan:readPlan(data.plan)}};break;
  case 'plan':return {event,data:readPlan(data)};
  case 'mxuTasks':if(isTaskPlan(data))return {event,data};break;
  case 'choice':
   if(object(data)&&typeof data.question==='string'&&Array.isArray(data.options)&&data.options.length>=2&&data.options.length<=4
    &&data.options.every(item=>object(item)&&typeof item.label==='string'&&typeof item.detail==='string')
    &&(data.recommended===null||integer(data.recommended,1)&&data.recommended<=data.options.length))
    return {event,data:{question:data.question,options:data.options.map(item=>({label:item.label as string,detail:item.detail as string})),recommended:data.recommended as number|null}};
   break;
  case 'reply':
   if(object(data)&&typeof data.text==='string'&&(data.mxuGuide===undefined||typeof data.mxuGuide==='string')
    &&Array.isArray(data.recommend)&&data.recommend.every(id=>integer(id,1))&&Array.isArray(data.substitutions)
    &&data.substitutions.every(item=>object(item)&&integer(item.teamId,1)&&integer(item.slot)&&item.slot<6&&integer(item.svtId,1)))
    return {event,data:{text:data.text,recommend:data.recommend as number[],substitutions:data.substitutions as Substitution[],
     ...(data.mxuGuide?{mxuGuide:data.mxuGuide}:{})}};
   break;
  case 'sent':if(object(data)&&typeof data.summary==='string')return {event,data:{summary:data.summary}};break;
  case 'error':if(object(data)&&typeof data.message==='string')return {event,data:{code:typeof data.code==='string'?data.code:'error',message:data.message}};break;
  case 'done':return {event,data:{}};
 }
 throw invalid(`对话事件（${event||'未命名'}）`);
}

/** Incremental text/event-stream reader (WHATWG framing: blank line ends an event; `data:` lines join with \n). */
export class EventStreamReader {
 private buffer='';
 private pendingCR=false;
 feed(chunk:string):AiTeamEvent[] {
  // A CRLF pair can straddle two chunks; hold a trailing CR until the next byte is known.
  let raw=(this.pendingCR?'\r':'')+chunk;
  this.pendingCR=raw.endsWith('\r');
  if(this.pendingCR)raw=raw.slice(0,-1);
  this.buffer+=raw.replace(/\r\n?/g,'\n');
  const events:AiTeamEvent[]=[];
  let end:number;
  while((end=this.buffer.indexOf('\n\n'))>=0){
   const block=this.buffer.slice(0,end);this.buffer=this.buffer.slice(end+2);
   let name='',data:string[]=[];
   for(const line of block.split('\n')){
    if(!line||line.startsWith(':'))continue;
    const colon=line.indexOf(':'),field=colon<0?line:line.slice(0,colon);
    let value=colon<0?'':line.slice(colon+1);if(value.startsWith(' '))value=value.slice(1);
    if(field==='event')name=value;else if(field==='data')data.push(value);
   }
   if(!name&&!data.length)continue;
   let parsed:unknown;
   try{parsed=JSON.parse(data.join('\n')||'{}');}catch{throw invalid(`对话事件（${name||'未命名'}）`);}
   events.push(readEvent(name,parsed));
  }
  return events;
 }
 /** A stream that ends mid-event lost data; surface it rather than dropping it silently. */
 finish():void {if(this.buffer.trim())throw invalid('对话（连接提前结束）');this.pendingCR=false;}
}

/** The step text the service's `training` event becomes; the sidebar marks it as saved. */
export const TRAINING_STEP='已记录练度';

/** One sidebar line: a run of consecutive steps with the same action, e.g. 搜索从者 ×3：水CD、水C呆. */
export type StepLine={text:string;count:number};

/** Step text is '<action>：<detail>' (detail optional); consecutive steps of one action share a line. */
export function mergeSteps(steps:string[]):StepLine[] {
 const runs:{action:string;details:string[];count:number}[]=[];
 for(const step of steps){
  const cut=step.indexOf('：'),action=cut<0?step:step.slice(0,cut),detail=cut<0?'':step.slice(cut+1);
  const last=runs[runs.length-1];
  if(last&&last.action===action){
   last.count+=1;
   if(detail&&!last.details.includes(detail))last.details.push(detail);
  }else runs.push({action,details:detail?[detail]:[],count:1});
 }
 return runs.map(({action,details,count})=>({count,
  text:`${action}${count>1?` ×${count}`:''}${details.length?`：${details.join('、')}`:''}`}));
}

/** While a turn runs, the newest lines stay open and the rest fold into one 已完成 N 步 line. */
export const OPEN_STEP_LINES=3;
export function splitRunningSteps(lines:StepLine[]):{folded:StepLine[];open:StepLine[];foldedSteps:number} {
 const folded=lines.slice(0,Math.max(0,lines.length-OPEN_STEP_LINES));
 return {folded,open:lines.slice(folded.length),foldedSteps:folded.reduce((sum,line)=>sum+line.count,0)};
}

export type ChatMessage={role:'user'|'assistant';text:string;note?:string;sent?:string[];mxuGuide?:string}|{role:'plan';plan:Plan;base?:Json;outcome?:PlanOutcome}
 |{role:'choice';choice:AiChoice;picked?:number}|{role:'mxuTasks';plan:MxuTaskPlan};
export type AiTeamState={conversationId:string|null;messages:ChatMessage[];steps:string[];sent:string[];quests:AiQuest[];questChoice:boolean;questKey:string|null;
 taskDraft?:MxuTaskPlan;
 page:RankedPage|null;recommend:number[];substitutions:Substitution[];partial:string;error:string;running:boolean;done:boolean};

export const initialAiTeamState=():AiTeamState=>({conversationId:null,messages:[],steps:[],sent:[],quests:[],questChoice:false,questKey:null,page:null,recommend:[],substitutions:[],partial:'',error:'',running:false,done:false});

/** Start a turn: steps and errors belong to one turn; results stay until a newer turn replaces them. */
export function beginTurn(state:AiTeamState,message:string):AiTeamState {
 return {...state,messages:[...state.messages,{role:'user',text:message}],steps:[],sent:[],partial:'',questChoice:false,error:'',running:true,done:false};
}

export const CHOICE_LETTERS=['A','B','C','D'];

/** A choice card can be picked until the user picks or writes any later message. */
export function choiceStatus(messages:ChatMessage[],index:number):'open'|'picked'|'expired' {
 const item=messages[index];
 if(item?.role==='choice'&&item.picked!==undefined)return 'picked';
 return messages.slice(index+1).some(message=>message.role==='user')?'expired':'open';
}

/** Mark the pick and return the message that carries it, e.g. 选择：A. 两处都删. */
export function pickChoice(state:AiTeamState,index:number,option:number):{state:AiTeamState;message:string}|null {
 const item=state.messages[index];
 if(item?.role!=='choice'||choiceStatus(state.messages,index)!=='open'||!item.choice.options[option])return null;
 const messages=state.messages.map((message,i)=>i===index?{...item,picked:option}:message);
 return {state:{...state,messages},message:`选择：${CHOICE_LETTERS[option]}. ${item.choice.options[option].label}`};
}

/** The line a turn leaves when its stream ends without `done` for a reason other than the user's stop. */
export const INTERRUPTED_TURN='连接中断，本轮未完成。';

/** However the stream ended, the turn is over; `done` already said so, stop and interruption say it here. */
export function endTurn(state:AiTeamState,outcome:'done'|'stopped'|'interrupted'):AiTeamState {
 const ended={...state,taskDraft:undefined,partial:'',running:false};
 if(state.partial&&outcome!=='done')return {...ended,messages:[...state.messages,
  {role:'assistant',text:state.partial,note:outcome==='stopped'?'已停止':INTERRUPTED_TURN}]};
 if(outcome==='stopped')return {...ended,steps:[...state.steps,'已停止']};
 if(outcome==='interrupted')return {...ended,messages:[...state.messages,{role:'assistant',text:INTERRUPTED_TURN}]};
 return ended;
}

/** Feed a chat stream into `onEvents`; true only when the service sent `done`. A reader error propagates. */
export async function readChatStream(body:ReadableStream<Uint8Array>,onEvents:(items:AiTeamEvent[])=>void|Promise<void>):Promise<boolean> {
 const reader=body.getReader(),decoder=new TextDecoder(),events=new EventStreamReader();
 let finished=false;
 for(;;){
  const {value,done}=await reader.read();
  if(done)break;
  const items=events.feed(decoder.decode(value,{stream:true}));
  finished||=items.some(item=>item.event==='done');
  if(items.length)await onEvents(items);
 }
 const rest=events.feed(decoder.decode());events.finish();
 finished||=rest.some(item=>item.event==='done');
 if(rest.length)await onEvents(rest);
 return finished;
}

export function applyAiTeamEvent(state:AiTeamState,item:AiTeamEvent):AiTeamState {
 switch(item.event){
  case 'conversation':return {...state,conversationId:item.data.conversationId};
  case 'delta':return {...state,partial:state.partial+item.data.text};
  case 'check':return {...state,steps:[...state.steps,'检查工坊预览']};
  // A tool call can start with a short preamble. It is not the final answer.
  case 'step':return {...state,partial:'',steps:[...state.steps,item.data.text]};
  // Candidates are only shown; a click is sent as an ordinary message. A new teams event replaces the old page.
  case 'quests':return {...state,quests:item.data.quests,questChoice:item.data.quests.length>0};
  case 'teams':return {...state,page:item.data,questKey:item.data.questKey,recommend:[],substitutions:[]};
  case 'training':return {...state,steps:[...state.steps,`${TRAINING_STEP}：${item.data.updated.length} 名从者`]};
  case 'plan':return {...state,messages:[...state.messages,{role:'plan',plan:item.data}]};
  case 'mxuTasks':return {...state,taskDraft:item.data};
  case 'choice':return {...state,messages:[...state.messages,{role:'choice',choice:item.data}]};
  case 'reply':return {...state,partial:'',messages:[...state.messages,{role:'assistant',text:item.data.text,
   ...(item.data.mxuGuide&&!state.taskDraft?{mxuGuide:item.data.mxuGuide}:{}),...(state.sent.length?{note:`本轮调用模型 ${state.sent.length} 次`,sent:state.sent}:{})}],
   recommend:item.data.recommend,substitutions:item.data.substitutions};
  // `sent` arrives after each model call and before the reply; the reply carries the turn's whole list.
  case 'sent':return {...state,sent:[...state.sent,item.data.summary]};
  case 'error':return {...state,partial:'',error:item.data.message};
  case 'done':{
   const messages=[...state.messages];
   // Keep the last reply last for its text animation. Never offer an interrupted list.
   if(state.taskDraft&&!state.error&&messages.at(-1)?.role==='assistant'){
    messages.splice(-1,0,{role:'mxuTasks',plan:state.taskDraft});
   }
   return {...state,messages,taskDraft:undefined,partial:'',running:false,done:true};
  }
 }
}

/** One confirmation form per servant. The service stores all three skills together, so any skill need asks for all three. */
export type TrainingNeeds={svtId:number;slot:number;np:number|null;skills:(number|null)[]|null};
export function trainingNeeds(confirm:FitConfirm[]):TrainingNeeds[] {
 const groups=new Map<number,TrainingNeeds>();
 for(const item of confirm){
  const group=groups.get(item.svtId)??{svtId:item.svtId,slot:item.slot,np:null,skills:null};
  if(item.field==='np')group.np=item.need;
  else{group.skills??=[null,null,null];group.skills[Number(item.field.slice(5))-1]=item.need;}
  groups.set(item.svtId,group);
 }
 return [...groups.values()];
}

/** Swap one roster position on an imported tree; actions keep their positions and are revalidated on install. */
export function substituteMember(data:Json,substitution:Substitution,catalog:Catalog):Json {
 const next=clone(data),key=substitution.slot<3?'onFieldSvts':'backupSvts';
 const member=next.team?.[key]?.[substitution.slot%3]??null;
 setMember(next,substitution.slot,replaceServant(member,substitution.svtId,catalog));
 return next;
}

export const FIT_LABEL:Record<FitStatus,string>={usable:'全部持有',replace:'需替换 1 人',unknown:'持有未知',excluded:'不符合条件'};
