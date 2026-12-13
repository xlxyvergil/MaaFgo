import type {Json,Servant} from './model';
import {isSupportMember} from './partyMembers';

/** Display facts for one coherent build; only standard Chaldea fields are saved. */
export interface ServantForm {
 key:string;label:string;limitCount:number;limitCounts:number[];rarity:number;cost:number;
 skillIds:number[];tdId:number;defaultForLimit?:boolean;
 supportName?:string;supportNameJp?:string;
 image?:string|null;portrait?:string|null;classIcon?:string|null;
}

function hasExplicitSkills(member:Json|null|undefined):boolean {
 return Array.isArray(member?.skillIds)&&member.skillIds.some(id=>id!=null&&id!==0);
}

export function selectedServantForm(servant:Servant|undefined,member:Json|null|undefined):ServantForm|undefined {
 const forms=servant?.forms;if(!forms?.length)return undefined;
 if(forms.some(form=>form.supportName)){
  if(member?.limitCount==null&&!hasExplicitSkills(member)){
   return isSupportMember(member)?undefined:forms.find(form=>form.key===servant?.defaultFormKey);
  }
  const ids=member?.skillIds??[];
  return forms.find(form=>(member?.limitCount==null||form.limitCounts.includes(member.limitCount))
    &&Array.isArray(ids)&&ids.length<=3&&ids.every((id,index)=>id==null||id===0||id===form.skillIds[index]));
 }
 // Chaldea's SvtSaveData defaults an omitted/null limitCount to ascension 4.
 const limit=member?.limitCount??4;
 const candidates=forms.filter(form=>form.limitCounts.includes(limit));
 if(!candidates.length)return undefined;
 const score=(form:ServantForm)=>{
  let matched=0;
  if(Array.isArray(member?.skillIds))for(let i=0;i<3;i++)if(member.skillIds[i]>0&&member.skillIds[i]===form.skillIds[i])matched++;
  const tdId=member?.tdId;if(tdId>0&&tdId===form.tdId)matched++;
  return matched;
 };
 return [...candidates].sort((a,b)=>score(b)-score(a)||Number(!!b.defaultForLimit)-Number(!!a.defaultForLimit))[0];
}

/** Never materializes defaults or edits an imported member while displaying it. */
export function projectServantForm(servant:Servant|undefined,member:Json|null|undefined):Servant|undefined {
 if(!servant?.forms?.length)return servant;
 const form=selectedServantForm(servant,member);
 if(!form&&servant.forms.some(item=>item.supportName)){
  const unrestricted=isSupportMember(member)&&member?.limitCount==null&&!hasExplicitSkills(member);
  return {...servant,formLabel:unrestricted?'助战不限形态':'形态待确认'};
 }
 if(!form)return {...servant,rarity:undefined,cost:null,skills:[],np:undefined,formLabel:'形态待确认'};
 return {...servant,name:form.supportName??servant.name,nameJp:form.supportNameJp??servant.nameJp,
  rarity:form.rarity,cost:form.cost,formLabel:form.label,
  image:form.image??servant.image,portrait:form.portrait??null,statusImage:form.image??servant.statusImage,
  classIcon:form.classIcon??servant.classIcon,
  skills:form.skillIds.map((id,index)=>{const skill=servant.skillVariants?.find(skill=>skill.id===id)??servant.skills?.find(skill=>skill.id===id);return {...skill,id,name:skill?.name??`技能 ${index+1}（资料待补充）`,target:skill?.target??'unknown'};}),
  np:servant.npVariants?.find(np=>np.id===form.tdId)??(servant.np?.id===form.tdId?servant.np:undefined)};
}

/** An explicit form choice updates the existing Chaldea configuration in place. */
export function setServantForm(member:Json,servant:Servant,key:string):void {
 const form=servant.forms?.find(item=>item.key===key);
 if(!form)throw new Error(`未找到${servant.name}的形态资料，无法应用到编队。请关闭选择窗口，重新打开“选择从者”后重试。`);
 member.limitCount=form.limitCount;member.skillIds=[...form.skillIds];member.tdId=form.tdId;
 delete member.transformVal;
}
