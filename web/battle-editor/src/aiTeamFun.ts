// Pure helpers for the AI team sidebar's FGO touches: BB's waiting lines,
// and the small Markdown subset model replies use.

/** BB's own figure in the bundled catalogue (Moon Cancer, collection No. 220). */
export const BB_SERVANT_ID=2300200;

const graphemes=new Intl.Segmenter('zh',{granularity:'grapheme'});

/** One character per two 60 Hz frames for short bursts. A long buffered answer
 * speeds up in proportion to its backlog instead of queuing seconds per line. */
export function revealReply(text:string,offset:number,elapsedMs:number,credit:number) {
 credit+=elapsedMs/1000*Math.max(30,(text.length-offset)*2);
 if(credit>=1){
  for(const {segment} of graphemes.segment(text.slice(offset))){
   offset+=segment.length;
   if(--credit<1)break;
  }
 }
 return {offset,credit};
}

/** Fou's story figure from the game's resources, served by the Atlas Academy mirror at runtime (not bundled). */
export const FOU_FIGURE='https://static.atlasacademy.io/JP/CharaFigure/98002000/98002000_merged.png';

/** Shown while the model is working. Each line still says that work is in progress. */
export const WAITING_LINES=[
 '芙芙正在全力奔跑…',
 'BB 正在翻阅灵基资料…',
 '正在向迦勒底档案馆调阅作战记录…',
 '嗯哼～前辈稍等，BB 马上就好♪',
 '正在演算最优解，魔力消耗中…',
 '芙、芙芙！（翻译：快好了）',
];

export type Inline={kind:'text'|'strong'|'code';text:string};
export type Block={kind:'paragraph';lines:Inline[][]}|{kind:'list';ordered:boolean;items:Inline[][]}|{kind:'heading';text:Inline[]}|{kind:'quote';lines:Inline[][]};

/** **bold** and `code` only; everything else stays literal text. */
export function parseInline(text:string):Inline[] {
 const parts:Inline[]=[];
 const pattern=/\*\*([^*\n]+?)\*\*|`([^`\n]+?)`/g;
 let last=0;
 for(const match of text.matchAll(pattern)){
  if(match.index>last)parts.push({kind:'text',text:text.slice(last,match.index)});
  parts.push(match[1]!==undefined?{kind:'strong',text:match[1]}:{kind:'code',text:match[2]});
  last=match.index+match[0].length;
 }
 if(last<text.length)parts.push({kind:'text',text:text.slice(last)});
 return parts;
}

const LIST=/^\s*(?:([-*•])|(\d+)[.、)])\s+(.*)$/;
const HEADING=/^\s*#{1,6}\s+(.*)$/;
const QUOTE=/^\s*>\s?(.*)$/;

/** The small Markdown subset model replies use: paragraphs, lists, headings, quotes, bold and code. */
export function parseReply(text:string):Block[] {
 const blocks:Block[]=[];
 for(const line of text.replace(/\r\n?/g,'\n').split('\n')){
  const previous=blocks.at(-1);
  if(!line.trim()){if(previous&&previous.kind!=='heading')blocks.push({kind:'paragraph',lines:[]});continue;}
  const heading=HEADING.exec(line),list=LIST.exec(line),quote=QUOTE.exec(line);
  if(heading){blocks.push({kind:'heading',text:parseInline(heading[1])});continue;}
  if(list){
   const ordered=list[2]!==undefined;
   if(previous?.kind==='list'&&previous.ordered===ordered)previous.items.push(parseInline(list[3]));
   else blocks.push({kind:'list',ordered,items:[parseInline(list[3])]});
   continue;
  }
  if(quote){
   if(previous?.kind==='quote')previous.lines.push(parseInline(quote[1]));
   else blocks.push({kind:'quote',lines:[parseInline(quote[1])]});
   continue;
  }
  if(previous?.kind==='paragraph')previous.lines.push(parseInline(line));
  else blocks.push({kind:'paragraph',lines:[parseInline(line)]});
 }
 return blocks.filter(block=>block.kind!=='paragraph'||block.lines.length>0);
}
