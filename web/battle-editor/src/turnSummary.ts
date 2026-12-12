import {turnsOf} from './model';
import type {Catalog,Json,Turn} from './model';
import {extraTurnsOf,projectExtraTurn} from './extraTurns';

export function turnCountText(main:number,extra=0) {
 return extra ? `${main} 主回合 + ${extra} 额外回合` : `${main} 回合`;
}

interface SummaryRow {data:Json;turn:Turn;number:number;extra?:number}

/** Project each optional branch once, leaving the next main turn on the direct path. */
export function summaryRows(data:Json,catalog:Catalog):SummaryRow[] {
 const rows:SummaryRow[]=[];
 turnsOf(data,catalog).forEach((turn,index)=>{
  const number=index+1;
  rows.push({data,turn,number});
  const count=extraTurnsOf(turn).length;
  if(!count)return;
  const branch=projectExtraTurn(data,index,count-1,catalog);
  turnsOf(branch,catalog).slice(number).forEach((child,i)=>{
   rows.push({data:branch,turn:child,number,extra:i+1});
  });
 });
 return rows;
}
