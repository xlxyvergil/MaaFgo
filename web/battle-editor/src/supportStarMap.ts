import type {Json} from './model';

export const supportStarMapFields = [
 {key:'starMapLevel',label:'星图等级',help:'分值斜杠前'},
 {key:'grandStarMapLevel',label:'冠位星图等级',help:'分值斜杠后，须有冠位分值'},
] as const;

export type SupportStarMapField = typeof supportStarMapFields[number]['key'];
export type SupportStarMapLevels = Partial<Record<SupportStarMapField,number>>;

export function hasSupportStarMapRequirement(member:Json|null|undefined):boolean {
 return supportStarMapFields.some(({key})=>member?.[key]!=null);
}
