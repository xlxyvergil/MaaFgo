import {readFileSync} from 'node:fs';
import test from 'node:test';
import assert from 'node:assert/strict';
import {applyAiTeamEvent,beginTurn,chatRequestBody,chatThinking,choiceStatus,endTurn,pickChoice,EventStreamReader,INTERRUPTED_TURN,initialAiTeamState,readChatStream,loadThinkingLevel,mergeSteps,OPEN_STEP_LINES,readAiQuests,splitRunningSteps,readAiTeamStatus,readRankedPage,saveThinkingLevel,substituteMember,trainingNeeds} from './aiTeamModel';
import type {Catalog} from './model';

const team=(id:number,upvotes=0)=>({id,name:`队伍 ${id}`,author:'作者',createdAt:1762400000,upvotes,downvotes:0,turnCount:3,servants:[{svtId:2300900,support:true,equipId:0,grandSvt:false},{svtId:604200,support:false,equipId:9408060,grandSvt:false},{svtId:500800,support:false,equipId:0,grandSvt:false},null,null,null]});
const fit=(status='usable',extra={})=>({status,missing:[],confirm:[],cost:108,notes:[],...extra});
const page=(ids:number[],questKey='interlude:2800100:1')=>({questKey,total:ids.length,nextOffset:null,teams:ids.map(id=>({team:team(id),fit:fit()})),constraints:{require:[],exclude:[],costLimit:117}});
const frame=(event:string,data:unknown)=>`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`;

test('the AI team empty state and chat input use the BB copy',()=>{
 const source=readFileSync(new URL('./AiTeamPanel.tsx',import.meta.url),'utf8');
 assert.ok(source.includes('前辈，告诉 BB 主输出是谁，或者直接指定前排吧♪'));
 assert.ok(source.includes('局部修改会直接写入草稿，可以撤销。'));
 assert.ok(source.includes('多人换阵或补位时，先看预览再点「应用」。'));
 assert.ok(source.includes('MXU 设置 → AI 组队'));
 assert.ok(source.includes('关闭并重新打开「AI 组队」即可对话'));
 assert.ok(!source.includes('大模型战斗'));
 assert.ok(source.includes('placeholder="跟 BB 说说要打哪关，或者直接描述编队和回合"'));
});

test('MXU lists are copyable only after a complete reply and never become a formation preview',()=>{
 const plan={title:'强化从者',tasks:[{task:'强化从者',title:'摩根 → Lv.90',settings:['获得EXP 2倍及以上 · 关闭'],resources:[]}],
  notes:['核对目标等级'],guide:'在 MXU 中导入',text:'[MXU] MaaFgo · 强化从者\nMaaFgo://tab-sharing/v1/level/demo'};
 const parse=(data:unknown)=>new EventStreamReader().feed(frame('mxuTasks',data))[0];
 const state=beginTurn(initialAiTeamState(),'摩根升到90');
 const response=applyAiTeamEvent(state,parse(plan));
 assert.deepEqual(response.messages,state.messages);
 assert.equal(endTurn(response,'interrupted').taskDraft,undefined);
 const reply=applyAiTeamEvent(response,{event:'reply',data:{text:'请核对',recommend:[],substitutions:[]}});
 const done=applyAiTeamEvent(reply,{event:'done',data:{}});
 assert.deepEqual(done.messages.map(item=>item.role),['user','mxuTasks','assistant']);
 assert.deepEqual(done.messages[1],{role:'mxuTasks',plan});
 assert.deepEqual(applyAiTeamEvent({...reply,error:'失败'},{event:'done',data:{}}).messages,reply.messages);
 assert.throws(()=>parse({...plan,text:'模型直接返回的正文'}),/mxuTasks/);
 assert.throws(()=>parse({...plan,tasks:[]}),/mxuTasks/);
 assert.throws(()=>parse({...plan,tasks:[{task:'截图'}]}),/mxuTasks/);
});

test('MXU consumption warnings stay with the affected row and require both title and message',()=>{
 const warning={title:'圣晶石消耗提醒',message:'体力不足时会消耗圣晶石恢复体力。'};
 const task={task:'日常战斗',title:'日常战斗',settings:[],resources:[]};
 const parse=(value:unknown)=>new EventStreamReader().feed(frame('mxuTasks',{
  title:'任务编排',tasks:[task,{...task,warning:value}],notes:[],guide:'核对后导入',
  text:'[MXU] MaaFgo · 任务编排\nMaaFgo://tab-sharing/v1/queue/demo'
 }))[0];
 const state=applyAiTeamEvent(initialAiTeamState(),parse(warning));
 assert.deepEqual(state.taskDraft?.tasks.map(t=>t.warning),[undefined,warning]);
 assert.throws(()=>parse({title:warning.title}),/mxuTasks/);
 assert.throws(()=>parse('彩苹果'),/mxuTasks/);
});

test('the MXU import guide also works on its own without inventing a task list',()=>{
 const parse=(mxuGuide:unknown)=>new EventStreamReader().feed(frame('reply',{text:'看这里',recommend:[],substitutions:[],mxuGuide}))[0];
 const state=beginTurn(initialAiTeamState(),'清单贴在哪？');
 const guide='在 MXU 中导入';
 const answer=applyAiTeamEvent(state,parse(guide));
 assert.deepEqual(answer.messages.at(-1),{role:'assistant',text:'看这里',mxuGuide:guide});
 assert.equal(answer.taskDraft,undefined);
 assert.throws(()=>parse(true),/reply/);
});

test('status keeps scan state and hides an empty model problem',()=>{
 const scan={available:true,scanComplete:false,count:12,generatedAt:'2026-12-03T21:10:00+08:00'};
 const status=readAiTeamStatus({inventory:{servants:scan,equips:{...scan,count:3}},training:{count:2},model:{configured:true,model:'deepseek-flash',thinking:'disabled',problem:''}});
 assert.equal(status.inventory.servants.scanComplete,false);
 assert.equal(status.model.problem,null);
 assert.throws(()=>readAiTeamStatus({inventory:{servants:scan},training:{count:0},model:{}}));
});

test('the thinking level defaults to MXU status, is sent once chosen and survives a reload',()=>{
 const scan={available:true,scanComplete:true,count:1,generatedAt:null};
 const status=readAiTeamStatus({inventory:{servants:scan,equips:scan},training:{count:0},model:{configured:true,model:'m',thinking:'high',problem:null}});
 assert.throws(()=>readAiTeamStatus({inventory:{servants:scan,equips:scan},training:{count:0},model:{configured:true,model:'m',thinking:true,problem:null}}));
 const values=new Map<string,string>();
 const storage={getItem:(key:string)=>values.get(key)??null,setItem:(key:string,value:string)=>{values.set(key,value);}};
 assert.equal(loadThinkingLevel(storage),null);
 assert.equal(chatThinking(loadThinkingLevel(storage),status),'high');
 assert.deepEqual(chatRequestBody({message:'组队'},chatThinking(null,status)),{message:'组队',thinking:'high'});
 assert.deepEqual(chatRequestBody({message:'组队'},chatThinking(null,null)),{message:'组队'});
 assert.equal(saveThinkingLevel('max',storage),true);
 const reloaded=loadThinkingLevel(storage);
 assert.equal(reloaded,'max');
 assert.deepEqual(chatRequestBody({message:'组队'},chatThinking(reloaded,status)),{message:'组队',thinking:'max'});
 values.set('maafgo.aiTeam.thinking','medium');
 assert.equal(loadThinkingLevel(storage),null);
});

test('quests require a known kind, positive quest IDs and a phase',()=>{
 assert.deepEqual(readAiQuests({quests:[{key:'main:1',kind:'main',name:'冬木',detail:'',questIds:[93000001],phase:3}]})[0].phase,3);
 assert.throws(()=>readAiQuests({quests:[{key:'x',kind:'story',name:'a',questIds:[1],phase:1}]}));
 assert.throws(()=>readAiQuests({quests:[{key:'x',kind:'main',name:'a',questIds:[],phase:1}]}));
});

test('ranked pages reuse the common-team reader and validate fit details',()=>{
 const result=readRankedPage({...page([1]),constraints:{require:[1],exclude:[],maxTurns:3,costLimit:90},teams:[{team:team(1),fit:fit('replace',{missing:[2],confirm:[{slot:1,svtId:604200,field:'np',need:2,declared:null},{slot:1,svtId:604200,field:'skill3',need:10,declared:null}],notes:['礼装满破状态未知']})}]});
 assert.equal(result.teams[0].team.servants[0]?.support,true);
 assert.deepEqual(result.teams[0].fit.missing,[2]);
 assert.deepEqual(result.teams[0].fit.confirm.map(item=>item.field),['np','skill3']);
 assert.deepEqual(result.constraints,{require:[1],exclude:[],maxTurns:3,costLimit:90});
 assert.throws(()=>readRankedPage({...page([1]),constraints:undefined}));
 assert.throws(()=>readRankedPage({...page([1]),teams:[{team:team(1),fit:fit('usable',{confirm:[{slot:1,svtId:604200,field:'skill',need:2,declared:null}]})}]}));
 assert.throws(()=>readRankedPage({...page([1]),teams:[{team:team(1),fit:fit('maybe')}]}));
 assert.throws(()=>readRankedPage({...page([1]),teams:[{team:team(1),fit:fit('usable',{missing:[6]})}]}));
});

test('training needs are grouped per servant and any skill need asks for all three skills',()=>{
 const needs=trainingNeeds([{slot:1,svtId:604200,field:'np',need:2,declared:null},{slot:1,svtId:604200,field:'skill3',need:10,declared:null},{slot:2,svtId:500800,field:'np',need:1,declared:null}]);
 assert.deepEqual(needs,[{svtId:604200,slot:1,np:2,skills:[null,null,10]},{svtId:500800,slot:2,np:1,skills:null}]);
});

test('event stream frames survive arbitrary chunk boundaries, CRLF and comments',()=>{
 const raw=(': keep-alive\r\n\r\n'+frame('conversation',{conversationId:'c1'})+frame('step',{text:'识别关卡'})).replace(/\n/g,'\r\n');
 const reader=new EventStreamReader(),events=[];
 for(const char of raw)events.push(...reader.feed(char));
 reader.finish();
 assert.deepEqual(events.map(item=>item.event),['conversation','step']);
});

test('multi-line data joins with newlines and malformed events are rejected',()=>{
 const reader=new EventStreamReader();
 const [item]=reader.feed('event: reply\ndata: {"text":"a\\nb",\ndata: "recommend":[1],"substitutions":[]}\n\n');
 assert.equal(item.event,'reply');
 assert.throws(()=>new EventStreamReader().feed('event: reply\ndata: {"text":1}\n\n'));
 assert.throws(()=>new EventStreamReader().feed('event: unknown\ndata: {}\n\n'));
});

test('a stream cut mid-event is reported instead of silently dropped',()=>{
 const reader=new EventStreamReader();
 reader.feed('event: step\ndata: {"text":"半');
 assert.throws(()=>reader.finish());
});

test('partial text stays in one bubble and final reply owns the metadata',()=>{
 const reader=new EventStreamReader();
 const input=frame('delta',{text:'前辈'})+frame('delta',{text:'，你好♪'});
 let state=beginTurn(initialAiTeamState(),'你好');
 for(const char of input)state=reader.feed(char).reduce(applyAiTeamEvent,state);
 assert.equal(state.partial,'前辈，你好♪');
 assert.equal(state.messages.length,1);
 assert.equal(state.running,true);
 const finish=frame('sent',{summary:'一轮'})+frame('reply',{text:'前辈，你好♪',recommend:[3],substitutions:[]})+frame('done',{});
 state=reader.feed(finish).reduce(applyAiTeamEvent,state);
 assert.equal(state.partial,'');
 assert.deepEqual(state.messages.at(-1),{role:'assistant',text:'前辈，你好♪',note:'本轮调用模型 1 次',sent:['一轮']});
 assert.equal(state.messages.length,2);
 assert.deepEqual(state.recommend,[3]);
 assert.throws(()=>reader.feed(frame('delta',{text:123})));
});

test('a tool preamble, error, stop or interrupted stream cannot contaminate the next reply',()=>{
 const state=applyAiTeamEvent(beginTurn(initialAiTeamState(),'组队'),{event:'delta',data:{text:'正在查找'}});
 for(const outcome of ['stopped','interrupted'] as const){
  const ended=endTurn(state,outcome);
  assert.equal(ended.partial,'');
  assert.equal(ended.running,false);
  assert.deepEqual(ended.messages.at(-1),{role:'assistant',text:'正在查找',note:outcome==='stopped'?'已停止':INTERRUPTED_TURN});
  assert.equal(beginTurn(ended,'继续').partial,'');
 }
 assert.equal(applyAiTeamEvent(state,{event:'step',data:{text:'查找职阶'}}).partial,'');
 assert.equal(applyAiTeamEvent(state,{event:'error',data:{code:'invalid_response',message:'失败'}}).partial,'');
});

test('one turn folds into conversation, results, reply and send summary',()=>{
 const reader=new EventStreamReader();
 const events=reader.feed(frame('conversation',{conversationId:'c1'})+frame('step',{text:'识别关卡'})
  +frame('quests',{quests:[{key:'interlude:2800100:1',kind:'interlude',name:'幕间',detail:'',questIds:[1],phase:3}]})
  +frame('teams',page([1,2,3]))+frame('sent',{summary:'本轮需求'})+frame('sent',{summary:'关卡摘要、3 个候选方案'})
  +frame('reply',{text:'推荐 3',recommend:[3],substitutions:[{teamId:2,slot:2,svtId:505300}]})+frame('done',{}));
 const state=events.reduce(applyAiTeamEvent,beginTurn(initialAiTeamState(),'帮我配队'));
 assert.equal(state.conversationId,'c1');
 assert.equal(state.running,false);
 assert.equal(state.done,true);
 assert.equal(state.questChoice,true,'candidates stay clickable after the turn');
 assert.deepEqual(state.messages.map(item=>item.role),['user','assistant']);
 const reply=state.messages[1];
 assert.equal(reply.role,'assistant');
 assert.equal(reply.note,'本轮调用模型 2 次');
 assert.deepEqual(reply.sent,['本轮需求','关卡摘要、3 个候选方案']);
 assert.deepEqual(state.page?.teams.map(item=>item.team.id),[1,2,3],'the model highlights; it does not reorder the local ranking');
 assert.deepEqual(state.recommend,[3]);
});

test('plan appears before the plain reply in the same conversation and validates its schema',()=>{
 const result={team:[{slot:1,svtId:500800,support:false,equipId:null}],mysticCodeId:null,
  turns:[{turn:1,actions:[{kind:'np',actor:500800}]}],unresolved:[{text:'第二回合看情况',slots:[],turn:2}]};
 const reader=new EventStreamReader(),items=reader.feed(frame('sent',{summary:'本轮描述、方案摘要'})
  +frame('plan',result)+frame('reply',{text:'请补充第二回合。',recommend:[],substitutions:[]})+frame('done',{}));
 const state=items.reduce(applyAiTeamEvent,beginTurn(initialAiTeamState(),'前排梅林，T1 梅林宝具'));
 assert.deepEqual(state.messages.map(item=>item.role),['user','plan','assistant']);
 assert.deepEqual(state.messages[1],{role:'plan',plan:result});
 assert.equal(state.done,true);
 assert.throws(()=>reader.feed(frame('plan',{...result,team:[{...result.team[0],slot:7}]})),/方案意图/);
});

test('quest candidates are display only; a new teams page clears stale recommendations',()=>{
 const quests=readAiQuests({quests:[{key:'a',kind:'main',name:'A',detail:'',questIds:[1],phase:1}]});
 let state=applyAiTeamEvent(initialAiTeamState(),{event:'teams',data:readRankedPage(page([5],'a'))});
 state={...state,recommend:[5]};
 state=applyAiTeamEvent(state,{event:'quests',data:{quests}});
 assert.equal(state.questChoice,true);
 assert.deepEqual([state.page?.teams.length,state.recommend],[1,[5]],'listing candidates keeps the current page');
 assert.equal(beginTurn(state,'就打 A（key: a）').questChoice,false,'a sent message hides the buttons');
 state={...state,recommend:[9],substitutions:[{teamId:9,slot:1,svtId:1}]};
 state=applyAiTeamEvent(state,{event:'teams',data:readRankedPage(page([1]))});
 assert.deepEqual([state.recommend,state.substitutions],[[],[]]);
 state=beginTurn(applyAiTeamEvent(state,{event:'error',data:{code:'x',message:'失败'}}),'再试');
 assert.equal(state.error,'');
});

test('substitution replaces only the chosen roster position and drops old form IDs',()=>{
 const catalog:Catalog={servants:[{id:504500,name:'阿尔托莉雅·卡斯特'},{id:505300,name:'梣'}],equips:[],mysticCodes:[]};
 const data={team:{onFieldSvts:[{svtId:2300900,supportType:'friend'},{svtId:604200},{svtId:504500,skillIds:[1,2,3],tdId:9,lv:90,equip1:{id:9408060}}],backupSvts:[null,null,null]},actions:[{type:'skill',svt:2,skill:1}]};
 const next=substituteMember(data,{teamId:1,slot:2,svtId:505300},catalog);
 assert.equal(next.team.onFieldSvts[2].svtId,505300);
 assert.equal(next.team.onFieldSvts[2].skillIds,undefined);
 assert.equal(next.team.onFieldSvts[2].lv,90);
 assert.deepEqual(next.actions,data.actions);
 assert.equal(data.team.onFieldSvts[2].svtId,504500);
});

test('a real DeepSeek turn captured from the service folds into teams, highlights and the send summary',()=>{
 // Captured by Codex (AT1b, sentence 5). `constraints` was added to the teams frame when the contract gained it.
 const wire=readFileSync(new URL('../../../tests/fixtures/ai_team/chat-live.sse',import.meta.url),'utf-8');
 const reader=new EventStreamReader(),events=[];
 for(let index=0;index<wire.length;index+=997)events.push(...reader.feed(wire.slice(index,index+997)));
 reader.finish();
 const state=events.reduce(applyAiTeamEvent,beginTurn(initialAiTeamState(),'冬木主线的宅邸残迹，给我推荐队伍。'));
 assert.equal(state.error,'');
 assert.equal(state.done,true);
 assert.equal(state.page?.teams.length,10);
 assert.deepEqual(state.recommend,[29915,20226,11128,41707]);
 assert.ok(state.recommend.every(id=>state.page?.teams.some(item=>item.team.id===id)));
 assert.ok(state.page?.teams.some(item=>item.fit.confirm.some(need=>need.field==='skill2')));
 const reply=state.messages.at(-1);
 assert.equal(reply?.role,'assistant');
 assert.equal(reply.note,'本轮调用模型 2 次');
 assert.deepEqual(reply.sent,['本轮需求、已确定限制、1 个关卡候选、0 名相关从者','关卡摘要、10 个候选方案、0 名替补']);
});

test('real conversational tool loops render plain replies, recommendation steps and a plan independently',()=>{
 const replay=(fixture:string)=>{
  const wire=readFileSync(new URL('../../../tests/fixtures/ai_team/'+fixture+'.sse',import.meta.url),'utf-8');
  const reader=new EventStreamReader(),items=[];
  for(let index=0;index<wire.length;index+=241)items.push(...reader.feed(wire.slice(index,index+241)));
  reader.finish();
  const state=items.reduce(applyAiTeamEvent,beginTurn(initialAiTeamState(),'工坊对话回放'));
  assert.equal(state.error,'');
  assert.equal(state.done,true);
  return {state,items};
 };
 const plain=replay('harness-plain');
 assert.equal(plain.state.page,null);
 assert.deepEqual(plain.state.recommend,[]);
 assert.equal(plain.items.some(item=>['teams','plan','step'].includes(item.event)),false);
 assert.deepEqual(plain.state.messages.map(item=>item.role),['user','assistant']);
 const found=replay('harness-find');
 assert.deepEqual(found.state.recommend,[101]);
 assert.ok(found.state.steps.length>=3);
 assert.ok(found.state.sent.length>2);
 const written=replay('harness-write');
 const preview=written.state.messages.find(item=>item.role==='plan');
 assert.ok(preview);
 assert.deepEqual(preview.plan.turns.map(turn=>turn.actions.length),[2,2]);
 assert.deepEqual(written.items.slice(-4).map(item=>item.event),['plan','sent','reply','done']);
});

test('consecutive steps of one action share a line and list their details once',()=>{
 const lines=mergeSteps(['搜索关卡：狂冠位','搜索从者：水CD','搜索从者：水C呆','搜索从者：水CD','查看从者：摩根 技能','写方案预览','写方案预览','搜索从者：摩根']);
 assert.deepEqual(lines,[
  {text:'搜索关卡：狂冠位',count:1},
  {text:'搜索从者 ×3：水CD、水C呆',count:3},
  {text:'查看从者：摩根 技能',count:1},
  {text:'写方案预览 ×2',count:2},
  {text:'搜索从者：摩根',count:1},
 ]);
 assert.deepEqual(mergeSteps([]),[]);
});

test('a running turn keeps the newest lines open and counts the folded steps',()=>{
 const lines=mergeSteps(['搜索关卡：狂冠位','搜索从者：A','搜索从者：B','查看关卡：Ⅶ','搜索分享队：Ⅶ','写方案预览','羁绊优化：Ⅶ']);
 const {folded,open,foldedSteps}=splitRunningSteps(lines);
 assert.equal(open.length,OPEN_STEP_LINES);
 assert.deepEqual(open.map(line=>line.text),['搜索分享队：Ⅶ','写方案预览','羁绊优化：Ⅶ']);
 assert.deepEqual(folded.map(line=>line.text),['搜索关卡：狂冠位','搜索从者 ×2：A、B','查看关卡：Ⅶ']);
 assert.equal(foldedSteps,4);
 assert.deepEqual(splitRunningSteps(lines.slice(0,2)),{folded:[],open:lines.slice(0,2),foldedSteps:0});
});

const streamOf=(...chunks:(string|Error)[])=>new ReadableStream<Uint8Array>({start(controller){
 for(const chunk of chunks){if(chunk instanceof Error){controller.error(chunk);return;}controller.enqueue(new TextEncoder().encode(chunk));}
 controller.close();
}});

test('a stream that ends without done, or breaks, leaves the panel unlocked with one interrupted line',async()=>{
 const running=beginTurn(initialAiTeamState(),'组队');
 let state=running;
 const finished=await readChatStream(streamOf(frame('step',{text:'搜索从者：摩根'})),items=>{state=items.reduce(applyAiTeamEvent,state);});
 assert.equal(finished,false);
 state=endTurn(state,'interrupted');
 assert.equal(state.running,false);
 assert.deepEqual(state.messages.at(-1),{role:'assistant',text:INTERRUPTED_TURN});
 await assert.rejects(readChatStream(streamOf(frame('step',{text:'甲'}),new Error('reset')),()=>{}));
 assert.equal(await readChatStream(streamOf(frame('done',{})),()=>{}),true);
 // A frame cut off by the end of the stream is an error, which also ends the turn.
 await assert.rejects(readChatStream(streamOf('event: done\ndata: {'),()=>{}));
 assert.deepEqual(endTurn(running,'stopped').steps,['已停止']);
 assert.equal(endTurn(running,'done').messages.length,running.messages.length);
});

test('a choice card is picked once as an ordinary message and expires when the user writes instead',()=>{
 let state=applyAiTeamEvent(beginTurn(initialAiTeamState(),'删哪里'),{event:'choice',data:{question:'删哪里？',options:[{label:'两处都删',detail:'预览和工坊都改'},{label:'只删预览',detail:'工坊不动'}],recommended:1}});
 state=applyAiTeamEvent(state,{event:'done',data:{}});
 const index=state.messages.length-1;
 assert.equal(choiceStatus(state.messages,index),'open');
 const pick=pickChoice(state,index,0)!;
 assert.equal(pick.message,'选择：A. 两处都删');
 assert.equal(choiceStatus(pick.state.messages,index),'picked');
 assert.equal(pickChoice(pick.state,index,1),null);
 // Typing an answer instead leaves the card expired.
 const typed=beginTurn(state,'都不删');
 assert.equal(choiceStatus(typed.messages,index),'expired');
 assert.equal(pickChoice(typed,index,0),null);
 // One option is not a choice: the reader refuses it like any drifted event.
 assert.throws(()=>new EventStreamReader().feed(frame('choice',{question:'q',options:[{label:'a',detail:''}],recommended:null})));
});

test('in-progress checks stay out of the transcript and only the final plan is actionable',async()=>{
 const plan={team:[],turns:[],mysticCodeId:null,unresolved:[]};
 const workshop={failed:[],errors:[],warnings:['首回合不放宝具']};
 let state=initialAiTeamState();
 const order:string[]=[];
 const stream=streamOf(frame('check',{id:'draft-1',plan}),frame('plan',{...plan,workshop}),frame('done',{}));
 assert.equal(await readChatStream(stream,async items=>{
  for(const item of items){
   if(item.event==='check')await Promise.resolve();
   order.push(item.event);
   state=applyAiTeamEvent(state,item);
  }
 }),true);
 assert.deepEqual(order,['check','plan','done']);
 assert.deepEqual(state.messages,[{role:'plan',plan:{...plan,workshop}}]);
});
