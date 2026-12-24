import type {Json} from './model';

export const supportStarMapFields = [
 {key:'starMapLevel',label:'星图等级',help:'普通星图分值'},
 {key:'grandStarMapLevel',label:'冠位星图等级',help:'斜杠后，需有冠位分值'},
] as const;

export type SupportStarMapField = typeof supportStarMapFields[number]['key'];
export type SupportStarMapLevels = Partial<Record<SupportStarMapField,number>> & {grandSvt?:boolean};

export function validStarMap(value:unknown):value is number {
 return typeof value==='number'&&Number.isInteger(value)&&value>=0&&value<=9999;
}

export function starMapFieldEnabled(member:Json,key:SupportStarMapField):boolean {
 return key!=='grandStarMapLevel'||member.grandSvt===true;
}

// 旧方案只保存了冠位分值时，仍保留槽位供玩家修正。
export function hasStoredStarMapLevel(member:Json|null|undefined):boolean {
 return supportStarMapFields.some(({key})=>member?.[key]!=null);
}

export function hasSupportStarMapRequirement(member:Json|null|undefined):boolean {
 return !!member&&supportStarMapFields.some(({key})=>starMapFieldEnabled(member,key)&&member[key]!=null);
}
