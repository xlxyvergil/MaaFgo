import {servantFor} from './model';
import type {Catalog,Json} from './model';
import {validPartyCostLimit} from './partyCost';

const isObject=(value:unknown):value is Json=>value!==null&&typeof value==='object'&&!Array.isArray(value);

export type BondRotationSettings={
 enabled:boolean;
 replaceMax:boolean;
 replaceNine:boolean;
 slots:number[];
 servantIds:number[];
 costLimit:number;
};

const validId=(id:unknown):id is number=>typeof id==='number'&&Number.isSafeInteger(id)&&id>0;
const allSlots:readonly number[]=[1,2,3,4,5,6];

// Only an absent field means every slot. A malformed import must never expand
// the set of servants the player authorized us to replace.
function slotsError(value:unknown):string {
 if(!Array.isArray(value)||!value.every(slot=>allSlots.includes(slot)))return '无法确定参与换人的号位。请在“满羁绊自动换人”中重新选择 1 至 6 号位并保存方案。';
 if(!value.length)return '请至少选择一个参与换人的号位。';
 if(new Set(value).size!==value.length)return '参与换人的号位有重复。请在“满羁绊自动换人”中重新选择号位并保存方案。';
 return '';
}

export function toggleRotationSlot(slots:readonly number[],slot:number):number[] {
 return allSlots.filter(number=>slots.includes(number)!==(number===slot));
}

// An empty pool keeps the draft settings without taking over task behaviour.
export function isBondRotationActive(value:unknown):boolean {
 return isObject(value)&&value.enabled===true&&Array.isArray(value.servantIds)&&value.servantIds.length>0;
}

// Loading or undoing a plan must not change the browser default for other plans.
export function rotationCostLimit(data:Json,fallback:number):number {
 const saved=data.maaBondRotation;
 return isBondRotationActive(saved)&&validPartyCostLimit(saved.costLimit)?saved.costLimit:fallback;
}

export function updateRotationCostLimit(data:Json,limit:number) {
 if(isBondRotationActive(data.maaBondRotation)&&validPartyCostLimit(limit))data.maaBondRotation.costLimit=limit;
}

/** Normalize only the dialog draft. Keep unlisted IDs visible for removal. */
export function readBondRotation(data:Json,catalog:Catalog,fallback:number):BondRotationSettings {
 const value=data.maaBondRotation;
 const ids:unknown[]=Array.isArray(value?.servantIds)?value.servantIds:[];
 const slots=isObject(value)&&Object.hasOwn(value,'slots')?value.slots:allSlots;
 return {
  // Opening the editor starts an enabled draft. Only Apply can change the plan.
  enabled:true,replaceMax:value?.replaceMax===true,replaceNine:value?.replaceNine===true,
  slots:slotsError(slots)?[]:[...slots],
  servantIds:[...new Set(ids.filter(validId).map(id=>servantFor(catalog,id)?.id??id))],
  costLimit:validPartyCostLimit(value?.costLimit)?value.costLimit:fallback,
 };
}

export function bondRotationError(value:unknown):string {
 if(value==null)return '';
 if(!isObject(value)||typeof value.enabled!=='boolean')return '无法读取“满羁绊自动换人”开关。请在编队编辑器中重新设置开关并保存方案。';
 if(!value.enabled)return '';
 const ids=value.servantIds;
 if(!Object.hasOwn(value,'servantIds')||(Array.isArray(ids)&&!ids.length))return '';
 if(!Array.isArray(ids)||!ids.every(validId))return '无法读取候选从者名单。请在“满羁绊自动换人”中重新选择候选从者并保存方案。';
 if(ids.length>1000)return '换人候选超过 1000 名。请在“满羁绊自动换人”中减少候选人数并保存方案。';
 if(typeof value.replaceMax!=='boolean'||typeof value.replaceNine!=='boolean')return '无法读取换人条件。请在“满羁绊自动换人”中重新勾选触发条件并保存方案。';
 if(!value.replaceMax&&!value.replaceNine)return '已开启自动换人，但没有触发条件。请至少勾选“满羁绊换人”或“羁绊9换人”中的一项。';
 const slotError=Object.hasOwn(value,'slots')?slotsError(value.slots):'';
 if(slotError)return slotError;
 if(!validPartyCostLimit(value.costLimit))return '无法确定换人后的 COST 是否超限。请在“队伍COST上限”中填写 1 到 300 的整数。';
 return '';
}

export function applyBondRotation(data:Json,settings:BondRotationSettings) {
 const error=bondRotationError(settings);
 if(error)throw new Error(error);
 const existing=data.maaBondRotation;
 if(existing===undefined&&!settings.enabled&&!settings.replaceMax&&!settings.replaceNine&&!settings.servantIds.length&&settings.slots.length===allSlots.length)return;
 data.maaBondRotation={...(isObject(existing)?existing:{}),...settings,slots:[...settings.slots],servantIds:[...settings.servantIds]};
}
