import test from 'node:test';
import assert from 'node:assert/strict';
import {parseInline,parseReply,revealReply} from './aiTeamFun';

test('progressive text reveals whole graphemes and carries the fractional frame budget',()=>{
 const text='前👩‍💻e\u0301辈';
 const first=revealReply(text,0,0,1);
 assert.equal(text.slice(0,first.offset),'前');
 const waiting=revealReply(text,first.offset,20,0);
 assert.equal(waiting.offset,first.offset);
 const second=revealReply(text,waiting.offset,20,waiting.credit);
 assert.equal(text.slice(0,second.offset),'前👩‍💻');
 assert.equal(text.slice(0,revealReply(text,second.offset,0,1).offset),'前👩‍💻e\u0301');
 assert.equal(revealReply(text,0,1000,0).offset,text.length);
});

test('a batched long answer advances faster but still has intermediate frames',()=>{
 const long='摩根'.repeat(300);
 const progress=revealReply(long,0,100,0);
 assert.ok(progress.offset>revealReply('短一些的回答',0,100,0).offset);
 assert.ok(progress.offset<long.length);
});

test('replies keep paragraphs, lists, headings, quotes, bold and code without HTML',()=>{
 const blocks=parseReply('嗯哼～\n\n**推荐第一支**：全持有。\n- 第 1 位 `摩根`\n- 第 2 位水 C 呆\n1. 先开技能\n2. 再放宝具\n### 小结\n> 只是预览\n<b>不是标签</b>');
 assert.deepEqual(blocks.map(block=>block.kind),['paragraph','paragraph','list','list','heading','quote','paragraph']);
 const lists=blocks.filter(block=>block.kind==='list');
 assert.deepEqual(lists.map(block=>block.kind==='list'&&block.ordered),[false,true]);
 assert.deepEqual(parseInline('**推荐**：`第 4 位`'),[{kind:'strong',text:'推荐'},{kind:'text',text:'：'},{kind:'code',text:'第 4 位'}]);
 const last=blocks.at(-1);
 assert.ok(last?.kind==='paragraph');
 assert.deepEqual(last.lines,[[{kind:'text',text:'<b>不是标签</b>'}]],'markup from the model stays literal text');
});

test('consecutive lines stay in one paragraph and blank lines split paragraphs',()=>{
 const blocks=parseReply('第一行\n第二行\n\n\n第三段');
 assert.equal(blocks.length,2);
 assert.ok(blocks[0].kind==='paragraph'&&blocks[0].lines.length===2);
});

test('an unmatched marker is kept as text',()=>{
 assert.deepEqual(parseInline('5 ** 2 和 `未闭合'),[{kind:'text',text:'5 ** 2 和 `未闭合'}]);
});
