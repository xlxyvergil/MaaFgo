import {memberLabel,showSupportBadge} from './model';
import type {Catalog,Json} from './model';

export function BattleMemberName({member,catalog}:{member:Json|null|undefined;catalog:Catalog}){
 return <>{showSupportBadge(member)&&<span className="battle-support-badge">助战</span>}{memberLabel(member,catalog)}</>;
}
