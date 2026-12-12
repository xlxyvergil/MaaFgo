import test from 'node:test';
import assert from 'node:assert/strict';
import {parseInline,parseReply} from './aiTeamFun';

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
