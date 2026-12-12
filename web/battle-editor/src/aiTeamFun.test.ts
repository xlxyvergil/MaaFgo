import test from 'node:test';
import assert from 'node:assert/strict';
import {layoutReply,parseInline,parseReply,revealReply} from './aiTeamFun';

test('each beat reveals exactly one complete grapheme',()=>{
 const text='前👩‍💻e\u0301辈';
 const first=revealReply(text,0);
 assert.equal(text.slice(0,first.offset),'前');
 const second=revealReply(text,first.offset);
 assert.equal(text.slice(0,second.offset),'前👩‍💻');
 assert.equal(text.slice(0,revealReply(text,second.offset).offset),'前👩‍💻e\u0301');
});

test('a full answer and individual deltas advance at the same pace, with pauses at punctuation',()=>{
 const beat=revealReply('摩',0);
 assert.deepEqual(revealReply('摩根'.repeat(300),0),beat);
 assert.ok(revealReply('，',0).delay>beat.delay);
 assert.ok(revealReply('。',0).delay>revealReply('，',0).delay);
 assert.equal(revealReply('\n',0).delay,revealReply('。',0).delay);
});

test('reply positions count visible glyphs and line breaks without Markdown markers',()=>{
 const {text,blocks}=layoutReply('### 推荐\n\n1. **摩根**开技能\n2. `水 C 呆`\n> 好！');
 assert.equal(text,'推荐\n摩根开技能\n水 C 呆\n好！');
 assert.deepEqual(blocks[1].rows[0].parts.map(p=>p.at),[3,5]);
 assert.equal(blocks[1].rows[1].start,text.indexOf('水'));
 assert.equal(blocks[2].rows[0].start,text.indexOf('好'));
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
