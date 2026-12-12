import {actionRosterAt,actionSlotLayout} from './actionRoster';
import {appendNPEntry,appendSkillEntry,canChange,clone,members,newServantDefaults,replaceServant,servantFor,setMember,setMemberEquipRequirement,setMemberSupportType,turnsOf,writeTurns} from './model';
import type {Catalog,Entry,Json} from './model';
import {hasServantIdentity,isSupportMember} from './partyMembers';
import type {CommonTeamEquip,CommonTeamMember} from './commonTeamsModel';
import {clearEquipRequirement,equipForDisplay,setEquipCandidate,supportsEquipCandidates,updateEquipCandidate} from './equipRequirements';
import {markSpecialSkillChoicesRebuilt,reconcileSpecialSkillChoices} from './specialSkillChoices';
import {previewTurn} from './battlePreview';
import {extraTurnsOf} from './extraTurns';
import {partyCost,partyCostLimitWarning} from './partyCost';

/** Contract: AT-接口约定-AI组队.md, section R1b. The model names who, what and whom; slot arithmetic stays here. */
export type PlanAction=
 |{kind:'skill';actor:number;skill:number;target:number|null;enemy:number|null}
 |{kind:'master';skill:number;target:number|null}
 |{kind:'swap';out:number;in:number}
 |{kind:'np';actor:number};
export type PlanEquip={id:number;lv:number|null;limitBreak:boolean|null};
/** Member requirement fields are optional and null when this preview leaves them as they are. */
export type PlanMemberFields={lv?:number|null;tdLv?:number|null;limitCount?:number|null;skillLvs?:number[]|null;appendLvs?:number[]|null;grandSvt?:boolean|null;equips?:PlanEquip[]|null};
export type PlanTeamSlot={slot:number;svtId:number;support:boolean;equipId:number|null}&PlanMemberFields;
type EquipField='equip1'|'equip2'|'equip3';
type BondPatch={slot:number;svtId:number;added:boolean;member:Json|null;equips:Partial<Record<EquipField,Json|null>>};
type BondChange={slot:number;svtId:number;name:string;added:boolean;equips:{field:EquipField;from:string|null;to:string|null}[]};
type BondPreview={
 summary:{beforeBond:number;afterBond:number;beforeCost:number;afterCost:number;costLimit:number};
 changes:BondChange[];warnings:string[];patch:BondPatch[];
};
/** An open question on the preview card, with the slots (1–6) or the turn it concerns. */
export type PlanNote={text:string;slots:number[];turn:number|null};
type WorkshopReport={failed:string[];errors:string[];warnings:string[]};
export type Plan={workshop?:WorkshopReport;team:PlanTeamSlot[];mysticCodeId:number|null;turns:{turn:number;mode?:'append'|'replace';actions:PlanAction[]}[];unresolved:PlanNote[];bond?:BondPreview};
export type PlanSummary={team:({slot:number;svtId:number;support:boolean}|null)[];mysticCodeId:number|null;turns:number};
export type PlanResult={team:number;mysticCode:boolean;turns:{turn:number;written:number}[];failed:string[]};

// Apply the existing editor import budget from agent/chaldea/bbc_importer.py.
const MAX_IMPORTED_TURNS=1000;

const object=(value:unknown):value is Record<string,unknown>=>value!=null&&typeof value==='object'&&!Array.isArray(value);
const id=(value:unknown):value is number=>typeof value==='number'&&Number.isSafeInteger(value)&&value>0;
const within=(value:unknown,min:number,max:number):value is number=>typeof value==='number'&&Number.isInteger(value)&&value>=min&&value<=max;
const optional=(value:unknown,check:(value:unknown)=>boolean)=>value===null||check(value);
const invalid=()=>new Error('AI 组队服务返回的方案意图不完整，无法预览。请重试；若仍失败，请重新打开编辑器。');
const equipField=(key:unknown):key is EquipField=>key==='equip1'||key==='equip2'||key==='equip3';
const text=(value:unknown):value is string=>typeof value==='string';
const note=(value:unknown):value is PlanNote=>object(value)&&text(value.text)&&Array.isArray(value.slots)&&value.slots.every(slot=>within(slot,1,6))
 &&optional(value.turn,turn=>within(turn,1,Number.MAX_SAFE_INTEGER));

function readBond(value:unknown):BondPreview {
 if(!object(value)||!object(value.summary)||!Array.isArray(value.changes)||!Array.isArray(value.patch)
   ||!Array.isArray(value.warnings)||!value.warnings.every(text))throw invalid();
 const summary=value.summary;
 const fixedNumbers=['beforeBond','afterBond','beforeCost','afterCost','costLimit'] as const;
 if(fixedNumbers.some(key=>!within(summary[key],0,Number.MAX_SAFE_INTEGER)))throw invalid();
 const changes=value.changes.map(row=>{
  if(!object(row)||!within(row.slot,1,6)||!id(row.svtId)||!text(row.name)||typeof row.added!=='boolean'||!Array.isArray(row.equips))throw invalid();
  const equips=row.equips.map(item=>{
   if(!object(item)||!equipField(item.field)||!optional(item.from,text)||!optional(item.to,text))throw invalid();
   return {field:item.field,from:item.from as string|null,to:item.to as string|null};
  });
  return {slot:row.slot,svtId:row.svtId,name:row.name,added:row.added,equips};
 });
 const patch=value.patch.map(row=>{
  if(!object(row)||!within(row.slot,1,6)||!id(row.svtId)||typeof row.added!=='boolean'||!object(row.equips)
    ||(row.added? !object(row.member)||row.member.svtId!==row.svtId:row.member!==null)
    ||Object.entries(row.equips).some(([key,equip])=>!equipField(key)||!optional(equip,object)))throw invalid();
  return {slot:row.slot,svtId:row.svtId,added:row.added,member:row.member as Json|null,equips:row.equips};
 });
 return {summary:summary as BondPreview['summary'],changes,warnings:value.warnings,patch};
}

const integers=(value:unknown)=>Array.isArray(value)&&value.every(item=>within(item,0,Number.MAX_SAFE_INTEGER));
const integer=(value:unknown)=>within(value,0,Number.MAX_SAFE_INTEGER);
const absent=(value:unknown)=>value===undefined||value===null;

/** Types only: the service checks ranges against the member panel's, and the editor's helpers check the rest. */
function readMemberFields(item:Record<string,unknown>):PlanMemberFields {
 const {lv,tdLv,limitCount,skillLvs,appendLvs,grandSvt,equips}=item;
 if(!(absent(lv)||integer(lv))||!(absent(tdLv)||integer(tdLv))||!(absent(limitCount)||integer(limitCount))
   ||!(absent(skillLvs)||integers(skillLvs))||!(absent(appendLvs)||integers(appendLvs))||!(absent(grandSvt)||typeof grandSvt==='boolean')
   ||!(absent(equips)||Array.isArray(equips)&&equips.every(equip=>object(equip)&&id(equip.id)
     &&optional(equip.lv,integer)&&optional(equip.limitBreak,value=>typeof value==='boolean'))))throw invalid();
 const fields:PlanMemberFields={};
 if(!absent(lv))fields.lv=lv as number;
 if(!absent(tdLv))fields.tdLv=tdLv as number;
 if(!absent(limitCount))fields.limitCount=limitCount as number;
 if(!absent(skillLvs))fields.skillLvs=skillLvs as number[];
 if(!absent(appendLvs))fields.appendLvs=appendLvs as number[];
 if(!absent(grandSvt))fields.grandSvt=grandSvt as boolean;
 if(!absent(equips))fields.equips=(equips as Record<string,unknown>[]).map(equip=>({id:equip.id as number,lv:equip.lv as number|null,limitBreak:equip.limitBreak as boolean|null}));
 return fields;
}

function readAction(value:unknown,person:(value:unknown)=>value is number):PlanAction {
 if(!object(value))throw invalid();
 switch(value.kind){
  case 'skill':if(person(value.actor)&&within(value.skill,1,3)&&optional(value.target,person)&&optional(value.enemy,v=>within(v,1,3)))return {kind:'skill',actor:value.actor,skill:value.skill,target:value.target as number|null,enemy:value.enemy as number|null};break;
  case 'master':if(within(value.skill,1,3)&&optional(value.target,person))return {kind:'master',skill:value.skill,target:value.target as number|null};break;
  case 'swap':if(person(value.out)&&person(value.in))return {kind:'swap',out:value.out,in:value.in};break;
  case 'np':if(person(value.actor))return {kind:'np',actor:value.actor};break;
 }
 throw invalid();
}

export function readPlan(value:unknown):Plan {
 if(!object(value)||!Array.isArray(value.team)||!optional(value.mysticCodeId,id)||!Array.isArray(value.turns)||!Array.isArray(value.unresolved)||!value.unresolved.every(note))throw invalid();
 const check=value.workshop;
 if(check!==undefined&&(!object(check)||![check.failed,check.errors,check.warnings].every(
  list=>Array.isArray(list)&&list.every(message=>typeof message==='string'))))throw invalid();
 const team=value.team.map(item=>{
  if(!object(item)||!within(item.slot,1,6)||!id(item.svtId)||typeof item.support!=='boolean'||!optional(item.equipId,id))throw invalid();
  return {slot:item.slot,svtId:item.svtId,support:item.support,equipId:item.equipId as number|null,...readMemberFields(item)};
 });
 const turns=value.turns.map((item):Plan['turns'][number]=>{
  if(!object(item)||!within(item.turn,1,Number.MAX_SAFE_INTEGER)||!Array.isArray(item.actions))throw invalid();
  const mode=item.mode;
  if(mode!==undefined&&mode!=='append'&&mode!=='replace')throw invalid();
  // Captured AT2/AT3 SSE has no mode and uses catalogue identities.
  const person=mode===undefined?id:(value:unknown):value is number=>within(value,1,6);
  return {turn:item.turn,...(mode===undefined?{}:{mode}),actions:item.actions.map(action=>readAction(action,person))};
 });
 if(new Set(team.map(item=>item.slot)).size!==team.length||new Set(turns.map(item=>item.turn)).size!==turns.length)throw invalid();
 return {...(check===undefined?{}:{workshop:check as WorkshopReport}),
  team,mysticCodeId:value.mysticCodeId as number|null,turns,unresolved:value.unresolved.map(item=>({text:item.text,slots:[...item.slots],turn:item.turn})),
  ...(value.bond===undefined?{}:{bond:readBond(value.bond)})};
}

/** Identity only (who sits where, which mystic code, how many turns), sent with every chat turn. */
export function planSummary(data:Json):PlanSummary {
 return {team:members(data).map((member,index)=>hasServantIdentity(member)?{
  slot:index+1,svtId:member.svtId,support:isSupportMember(member),
 }:null),
  mysticCodeId:id(data.team?.mysticCode?.mysticCodeId)?data.team.mysticCode.mysticCodeId:null,turns:turnsOf(data).length};
}

/** Local HTTP only. The backend sends the identity summary and optimization result to the model. */
export function bondTeamSnapshot(data:Json):Json {
 return {onFieldSvts:data.team?.onFieldSvts??[],backupSvts:data.team?.backupSvts??[]};
}

const name=(catalog:Catalog,svtId:number)=>servantFor(catalog,svtId)?.name??`从者 #${svtId}`;
const canonical=(catalog:Catalog,svtId:number|undefined)=>svtId===undefined?undefined:servantFor(catalog,svtId)?.id??svtId;

function describe(action:PlanAction,catalog:Catalog,bySlot:boolean):string {
 const person=(identity:number)=>bySlot?`编队第 ${identity} 位`:name(catalog,identity);
 switch(action.kind){
  case 'skill':return `${person(action.actor)} ${action.skill} 技能`;
  case 'master':return `御主技能 ${action.skill}`;
  case 'swap':return `换人：${person(action.out)} → ${person(action.in)}`;
  case 'np':return `${person(action.actor)} 宝具`;
 }
}

/** Where a servant stands just before this turn's attack: the editor's own roster replay handles swaps and retirements. */
function positions(data:Json,turnIndex:number,catalog:Catalog,bySlot:boolean) {
 const turn=turnsOf(data,catalog)[turnIndex],attack=turn?.entries.find(entry=>entry.raw?.type==='attack');
 const roster=actionRosterAt(data,attack?.index??(Array.isArray(data.actions)?data.actions.length:0));
 const initialSlots=actionSlotLayout(data).partySlots;
 const find=(reference:number,from:number,to:number)=>{
  const target=bySlot?reference-1:canonical(catalog,reference);
  const matches=roster.slice(from,to).flatMap((actor,slot)=>
   !actor.retired&&hasServantIdentity(actor.member)&&(bySlot?initialSlots[actor.initialSlot]:canonical(catalog,actor.member?.svtId))===target?[slot]:[]);
  if(matches.length>1)throw new Error(`${name(catalog,reference)}在这一排有多个位置，请先确认。`);
  return matches[0]??null;
 };
 return {front:(svtId:number)=>find(svtId,0,3),back:(svtId:number)=>find(svtId,3,6)};
}

function compileAction(data:Json,turnIndex:number,action:PlanAction,catalog:Catalog,bySlot:boolean):void {
 const at=positions(data,turnIndex,catalog,bySlot);
 const person=(reference:number)=>bySlot?`编队第 ${reference} 位的从者`:name(catalog,reference);
 const front=(reference:number)=>{const slot=at.front(reference);if(slot===null)throw new Error(`${person(reference)}这时不在前排`);return slot;};
 if(action.kind==='np'){appendNPEntry(data,turnIndex,front(action.actor),catalog);return;}
 if(action.kind==='swap'){
  if(!canChange(data))throw new Error('当前御主礼装不能换人');
  const back=at.back(action.in);if(back===null)throw new Error(`${person(action.in)}这时不在后排`);
  appendSkillEntry(data,turnIndex,{raw:{type:'skill',svt:null,skill:2},replacement:[front(action.out),back],paired:true,index:0},catalog);
  return;
 }
 if(action.kind==='master'&&action.skill===3&&canChange(data))throw new Error('这件御主礼装的 3 技能是换人，请说明谁换谁');
 const options:Json={};
 if(action.target!==null)options.playerTarget=front(action.target);
 if(action.kind==='skill'&&action.enemy!==null)options.enemyTarget=action.enemy-1;
 const raw:Json={type:'skill',svt:action.kind==='skill'?front(action.actor):null,skill:action.skill-1};
 if(Object.keys(options).length)raw.options=options;
 appendSkillEntry(data,turnIndex,{raw,index:0} as Entry,catalog);
}

function applyBond(data:Json,patch:BondPatch[],catalog:Catalog,failed:string[]):void {
 for(const edit of patch){
  const index=edit.slot-1,member=members(data)[index];
  const current=canonical(catalog,member?.svtId);
  if(edit.added?hasServantIdentity(member)||['friend','npc','fixed'].includes(member?.supportType):current!==canonical(catalog,edit.svtId)){
   failed.push(`第 ${edit.slot} 位从者或助战要求已变更，请重新规划羁绊。`);
   continue;
  }
  if(edit.added){
   setMember(data,index,clone(edit.member));
   continue;
  }
  for(const [key,equip] of Object.entries(edit.equips)){
   if(key==='equip1'){delete member.ceId;delete member.ceLimitBreak;delete member.ceLv;}
   if(equip===null)delete member[key];
   else member[key]=clone(equip);
  }
 }
}

/**
 * Writes the plan into `data` in place: named team slots, mystic code, and turn edits in order.
 * Actions that the editor rejects are reported, not guessed around.
 */
function writeMemberFields(member:Json,item:PlanTeamSlot,catalog:Catalog,failed:string[]):void {
 for(const key of ['lv','tdLv','limitCount','skillLvs','appendLvs'] as const)if(item[key]!=null)member[key]=clone(item[key]);
 // As the member panel's 冠位从者 checkbox: only the flag changes; equipment stays as it is.
 if(item.grandSvt!=null)member.grandSvt=item.grandSvt;
 if(item.equips==null)return;
 // The editor's own candidate edits: legacy fields, which members take alternatives, no repeated candidate.
 clearEquipRequirement(member,'equip1');
 let position=0;
 for(const equip of item.equips){
  try{
   if(position>0&&!supportsEquipCandidates(member,'equip1'))throw new Error('自有从者只记录首选礼装，这个候选未写入。');
   setEquipCandidate(member,'equip1',position,equip.id);
   const changes:Json={...(equip.lv!==null?{lv:equip.lv}:{}),...(equip.limitBreak!==null?{limitBreak:equip.limitBreak}:{})};
   if(Object.keys(changes).length)updateEquipCandidate(member,'equip1',position,changes);
   position++;
  }catch(cause){failed.push(`编队第 ${item.slot} 位礼装 ${catalog.equips.find(row=>row.id===equip.id)?.name??`#${equip.id}`}：${(cause as Error).message}`);}
 }
}

export function compilePlan(data:Json,plan:Plan,catalog:Catalog):PlanResult {
 const result:PlanResult={team:0,mysticCode:false,turns:[],failed:[]};
 const fills=new Map((plan.bond?.patch??[]).filter(edit=>edit.added).map(edit=>[edit.slot,edit]));
 for(const item of plan.team){
  const index=item.slot-1,workshop=members(data)[index]??null;
  try{
   // Requirements on a slot bond planning filled start from that fill, which then is not added again.
   const fill=fills.get(item.slot);
   const old=fill&&!hasServantIdentity(workshop)&&canonical(catalog,fill.svtId)===canonical(catalog,item.svtId)?fill.member:workshop;
   if(old!==workshop)fills.delete(item.slot);
   // The same servant keeps everything this preview does not name.
   const same=canonical(catalog,old?.svtId)===canonical(catalog,item.svtId);
   const member=same?clone(old):replaceServant(old,item.svtId,catalog,newServantDefaults());
   if(!same||item.support!==isSupportMember(old))setMemberSupportType(member,item.support?'friend':'none');
   writeMemberFields(member,item,catalog,result.failed);
   setMember(data,index,member);
   if(item.equips==null&&item.equipId!==null)setMemberEquipRequirement(data,index,'equip1',item.equipId);
   result.team++;
  }catch(cause){result.failed.push(`编队第 ${item.slot} 位 ${name(catalog,item.svtId)}：${(cause as Error).message}`);}
 }
 if(plan.mysticCodeId!==null){
  data.team??={};
  data.team.mysticCode={...data.team.mysticCode,mysticCodeId:plan.mysticCodeId};
  result.mysticCode=true;
 }
 if(plan.bond)applyBond(data,plan.bond.patch.filter(edit=>!edit.added||fills.has(edit.slot)),catalog,result.failed);
 for(const {turn,mode,actions} of [...plan.turns].sort((a,b)=>a.turn-b.turn)){
  if(turn>MAX_IMPORTED_TURNS){
   result.failed.push(`第 ${turn} 回合超出了工坊导入上限（${MAX_IMPORTED_TURNS} 回合）。`);
   continue;
  }
  const beforeActions=data.actions,beforeDelegate=clone(data.delegate);
  const turns=clone(turnsOf(data,catalog)),fresh=()=>({entries:[{raw:{type:'attack',attacks:[]},index:0}]});
  while(turns.length<turn)turns.push(fresh());
  if(mode!=='append'){
   const extras=extraTurnsOf(turns[turn-1]);
   turns[turn-1]=fresh();
   if(extras.length)turns[turn-1].entries[0].raw.maaExtraTurns=extras;
  }
  writeTurns(data,turns,catalog);
  let written=0,attacking=false;
  for(const action of actions){
   try{
    if(attacking&&action.kind!=='np')throw new Error('同一回合进入宝具出卡后无法再使用技能或换人。');
    compileAction(data,turn-1,action,catalog,mode!==undefined);
    written++;
    attacking=action.kind==='np';
   }
   catch(cause){result.failed.push(`第 ${turn} 回合 ${describe(action,catalog,mode!==undefined)}：${(cause as Error).message}`);}
  }
  if(!written&&actions.length){
   data.actions=beforeActions;
   if(beforeDelegate===undefined)delete data.delegate;
   else data.delegate=beforeDelegate;
   markSpecialSkillChoicesRebuilt(data);
  }
  result.turns.push({turn,written});
 }
 return result;
}

export function previewPlan(data:Json,plan:Plan,catalog:Catalog):PlanResult&{changed:boolean;draft:Json} {
 const draft=clone(data);
 const result=compilePlan(draft,plan,catalog);
 return {...result,changed:JSON.stringify(draft)!==JSON.stringify(data),draft};
}

export type PlanOutcome='confirm'|'applied'|'updated'|'unchanged'|'incomplete'|'stale';

/** Compare the compiled party, including bond fills. A model may repeat every
 * existing slot while changing only one CE. Only a multi-slot lineup needs approval. */
export function planTarget(before:Json,after:Json,catalog:Catalog){
 const previous=members(before),current=members(after);
 const changed=current.flatMap((member,index)=>JSON.stringify(member??null)===JSON.stringify(previous[index]??null)?[]:[index]);
 const lineup=changed.filter(index=>{
  const a=previous[index],b=current[index];
  return canonical(catalog,a?.svtId)!==canonical(catalog,b?.svtId)||isSupportMember(a)!==isSupportMember(b);
 });
 return {slot:lineup[0]??changed[0]??null,confirm:lineup.length>1};
}

// Match Apply, including the editor's special-choice reconciliation, on a private clone.
// The draft is for the loopback validator only. The model receives diagnostics.
export function workshopCheck(data:Json,plan:Plan,catalog:Catalog,costLimit:number) {
 const {draft,failed}=previewPlan(data,plan,catalog);
 reconcileSpecialSkillChoices(data,draft,catalog);
 const turns=turnsOf(draft,catalog);
 const warnings:string[]=[];
 if(turns.length){
  // previewTurn replays all preceding turns, accumulating each warning once.
  for(const issue of previewTurn(draft,catalog,turns.length-1).warnings){
   const turn=turns.findIndex(t=>t.entries.some(entry=>entry.index===issue.actionIndex));
   warnings.push((turn<0?'':'第 '+(turn+1)+' 回合，')+'第 '+(issue.actionIndex+1)+' 个动作：'+issue.message);
  }
 }
 const cost=partyCostLimitWarning(partyCost(draft,catalog),costLimit);
 if(cost)warnings.push(cost.message);
 return {data:draft,failed,warnings};
}

/** A preview slot as the shared roster card draws it; `mark` flags a bond fill or an open question.
 * `changed` is false for a slot the plan leaves alone, which shows the workshop member as it stands. */
export type PlanRosterSlot={member:CommonTeamMember|null;changed:boolean;mark?:{tone:'missing'|'substitute';label:string}};

function displayEquip(member:Json,key:'equip1'|'equip2'|'equip3'):CommonTeamEquip|null {
 const equip=equipForDisplay(member,key);
 return equip&&id(equip.id)?{id:equip.id,lv:typeof equip.lv==='number'?equip.lv:null,limitBreak:typeof equip.limitBreak==='boolean'?equip.limitBreak:null}:null;
}

function rosterMember(member:Json|null):CommonTeamMember|null {
 if(!member)return null;
 const equips:CommonTeamMember['equips']=[displayEquip(member,'equip1'),displayEquip(member,'equip2'),displayEquip(member,'equip3')];
 return {svtId:id(member.svtId)?member.svtId:0,support:isSupportMember(member),equipId:equips[0]?.id??0,grandSvt:member.grandSvt===true,equips,bondEffect:'any'};
}

/** Six slots of `draft`, the workshop as applying the plan leaves it (previewPlan), compared with `data`, the workshop now. */
export function previewRoster(data:Json,plan:Plan,draft:Json):PlanRosterSlot[] {
 const before=members(data),after=members(draft);
 const filled=new Set((plan.bond?.patch??[]).filter(edit=>edit.added).map(edit=>edit.slot));
 const open=new Set(plan.unresolved.flatMap(item=>item.slots));
 return Array.from({length:6},(_,index)=>{
  const member=after[index]??null,changed=JSON.stringify(member)!==JSON.stringify(before[index]??null);
  const mark=open.has(index+1)?{tone:'missing' as const,label:'待确认'}:changed&&filled.has(index+1)?{tone:'substitute' as const,label:'补位'}:undefined;
  return {member:rosterMember(member),changed,...(mark?{mark}:{})};
 });
}

/** One line per turn, e.g. T1：摩根 S1 · 水C呆 S1/S2/S3→自己 · 御主 S1→2号位 · 宝具 2、3. */
/** party: the members of previewPlan's draft, which name the initial slots the actions use. */
export function planTurnLines(plan:Plan,catalog:Catalog,party:(Json|null)[]=[]):{turn:number;text:string;issue:boolean}[] {
 return [...plan.turns].sort((a,b)=>a.turn-b.turn).map(({turn,mode,actions})=>{
  const bySlot=mode!==undefined;
  const who=(reference:number)=>{
   const svtId=bySlot?party[reference-1]?.svtId:reference;
   return svtId?name(catalog,svtId):`${reference}号位`;
  };
  const whom=(target:number|null,actor:number|null)=>target===null?'':target===actor?'→自己':bySlot?`→${target}号位`:`→${name(catalog,target)}`;
  const parts:{key:string;head:string;items:string[]}[]=[];
  // Consecutive actions of one actor share a part; each skill keeps its own target, e.g. 摩根 S1/S2→2号位/S3.
  const push=(key:string,head:string,item:string)=>{
   const last=parts[parts.length-1];
   if(last&&last.key===key)last.items.push(item);else parts.push({key,head,items:[item]});
  };
  for(const action of actions){
   if(action.kind==='skill')push(`s${action.actor}`,`${who(action.actor)} `,`S${action.skill}${whom(action.target,action.actor)}`);
   else if(action.kind==='master')push('m','御主 ',`S${action.skill}${whom(action.target,null)}`);
   else if(action.kind==='np')push('np','宝具 ',bySlot?String(action.actor):who(action.actor));
   else push(`w${parts.length}`,'换人 ',`${who(action.out)}↔${who(action.in)}`);
  }
  const text=parts.map(part=>`${part.head}${part.items.join(part.key==='np'?'、':'/')}`).join(' · ');
  const issue=plan.unresolved.some(item=>item.turn===turn);
  return {turn,issue,text:`T${turn}${mode==='append'?'（追加）':''}：${text||'无动作'}`};
 });
}

/** What a preview sets on each member beyond who sits there, e.g. 1 号位 摩根：冠位 ✓，技能 10/10/10，礼装 黑杯（满破）或 午后茶会. */
export function planMemberLines(plan:Plan,catalog:Catalog):string[] {
 const equipName=(identity:number)=>catalog.equips.find(equip=>equip.id===identity)?.name??`礼装 #${identity}`;
 return [...plan.team].sort((a,b)=>a.slot-b.slot).flatMap(row=>{
  const parts:string[]=[];
  if(row.grandSvt!=null)parts.push(`冠位 ${row.grandSvt?'✓':'✗'}`);
  if(row.lv!=null)parts.push(`等级 ${row.lv}`);
  if(row.tdLv!=null)parts.push(`宝具 ${row.tdLv}`);
  if(row.limitCount!=null)parts.push(`灵基 ${row.limitCount}`);
  if(row.skillLvs!=null)parts.push(`技能 ${row.skillLvs.join('/')}`);
  if(row.appendLvs!=null)parts.push(`追加 ${row.appendLvs.join('/')}`);
  if(row.equips!=null)parts.push(row.equips.length?`礼装 ${row.equips.map(equip=>`${equipName(equip.id)}${equip.lv!==null?` Lv.${equip.lv}`:''}${equip.limitBreak===true?'（满破）':equip.limitBreak===false?'（不要求满破）':''}`).join(' 或 ')}`:'礼装 清空');
  return parts.length?[`${row.slot} 号位 ${name(catalog,row.svtId)}：${parts.join('，')}`]:[];
 });
}
