import {useRef,useState} from 'react';
import {Check,ListOrdered,Users} from 'lucide-react';
import {Modal} from './EditorModal';
import {ServantBrowser} from './ServantBrowser';
import {bondRotationError,readBondRotation,toggleRotationSlot} from './bondRotationModel';
import type {BondRotationSettings} from './bondRotationModel';
import {RotationQueue} from './RotationQueue';
import {isSupportMember,memberLabel,members} from './model';
import type {Catalog,Json} from './model';

type Props={
 data:Json;
 catalog:Catalog;
 defaultSupportSlot?:number|null;
 onApply:(settings:BondRotationSettings)=>void;
 onClose:()=>void;
};

export function BondRotation({data,catalog,defaultSupportSlot,onApply,onClose}:Props) {
 const [draft,setDraft]=useState(()=>readBondRotation(data,catalog));
 const [showQueue,setShowQueue]=useState(false);
 const [previousIds,setPreviousIds]=useState<number[]|null>(null);
 const confirmation=useRef<HTMLDialogElement>(null);
 const patch=(change:Partial<BondRotationSettings>)=>setDraft(previous=>({...previous,...change}));
 const changeIds=(servantIds:number[])=>{
  setPreviousIds(draft.servantIds);
  patch({servantIds});
 };
 const error=bondRotationError(draft);
 const apply=()=>{
  if(!draft.enabled)confirmation.current?.showModal();
  else onApply(draft);
 };
 const options=<section className="rotation-settings" aria-label="自动换人设置">
  <div className="rotation-toggle-row">
   <button type="button" role="switch" aria-checked={draft.enabled} data-autofocus
    aria-describedby="rotation-scope" onClick={()=>patch({enabled:!draft.enabled})}>
    <span aria-hidden="true"/>启用自动换人
   </button>
   <p id="rotation-scope">仅适用于原生自动战斗连续刷同一关。同一号位按「喂梦火 → 换人 → 停止」依次判断，只选第一项符合条件的操作。若有号位触发停止，整队本轮不喂梦火、不换人。</p>
  </div>
  <div className="rotation-conditions" role="group" aria-label="触发条件">
   <strong>触发条件</strong>
   <label className="check-field"><input type="checkbox" checked={draft.replaceMax} onChange={e=>patch({replaceMax:e.target.checked})}/>满羁绊换人</label>
   <label className="check-field"><input type="checkbox" checked={draft.replaceNine} onChange={e=>patch({replaceNine:e.target.checked})}/>羁绊9换人</label>
   <span>满足任一项即可</span>
  </div>
  <div className="rotation-slots" role="group" aria-label="参与换人的号位" aria-describedby="rotation-slots-help">
   <strong>换人号位</strong>
   <div>
    {members(data).map((member,index)=>{
     const slot=index+1,selected=draft.slots.includes(slot);
     const role=isSupportMember(member)?'助战':index===defaultSupportSlot?'默认助战':'';
     const title=role?role+'始终跳过':memberLabel(member,catalog);
     return <button type="button" key={slot} aria-pressed={selected} title={title}
      onClick={()=>patch({slots:toggleRotationSlot(draft.slots,slot)})}>
      <Check size={13} strokeWidth={3} aria-hidden="true"/>{slot}号位{role&&<small>{role}</small>}
     </button>;
    })}
   </div>
   <span id="rotation-slots-help">助战始终跳过。未选中的号位不换人，仍按任务设置喂梦火或停止。</span>
  </div>
  <details>
   <summary>适用任务与换人规则</summary>
   <p>支持芥学姐连续代打、直接战斗、日常战斗、迦勒底之门、冠位戴冠战、大活动和小活动。其他任务会提示并忽略本设置。</p>
   <p>首场沿用原队伍。结算触发后，下一场只替换符合条件的自有从者，保留主礼装。手动编队也会自动换人，请核对回合中依赖原从者的操作。</p>
   <p>在 MXU 任务里单独设置“满羁绊自动喂梦火”“羁绊满时停止”和“任意羁绊9时停止”。某个号位可以喂梦火或换人时，其他号位仍可触发停止。</p>
   <p>未选择候选从者时不换人。已选候选时会跳过已达标和重复的人选，若无人可换，任务会停在编队页并提示原因。</p>
  </details>
  <div className="rotation-candidates">
   <strong><Users size={16} aria-hidden="true"/>候选从者</strong>
   <span>按勾选顺序换入，批量加入时按当前排序。可在“换入顺序”中调整。</span>
  </div>
 </section>;
 return <Modal title="满羁绊自动换人" wide onClose={onClose}>
  <div className="rotation-nav" role="group" aria-label="切换换人设置">
   <button type="button" aria-pressed={!showQueue} onClick={()=>setShowQueue(false)}><Users size={16}/>设置与选人</button>
   <button type="button" aria-pressed={showQueue} onClick={()=>setShowQueue(true)}><ListOrdered size={17}/>换入顺序 ({draft.servantIds.length})</button>
  </div>
  <div className="rotation-workspace" data-queue={showQueue}>
   <ServantBrowser mode="rotation" catalog={catalog} settings={options} servantIds={draft.servantIds} onChange={changeIds}/>
   <RotationQueue catalog={catalog} ids={draft.servantIds} onChange={changeIds}
    onUndo={previousIds?()=>{patch({servantIds:previousIds});setPreviousIds(null);}:undefined}/>
  </div>
  <div className="modal-bottom bond-modal-footer rotation-footer">
   <span>已选 <b>{draft.servantIds.length}</b> 名</span>
   <p id="rotation-hint" role="status" className="bond-disabled-reason">{error||
    (!draft.enabled?'自动换人已关闭，应用后仅保留配置。':
     !draft.servantIds.length?'未选择候选从者，本方案不换人。喂梦火和羁绊停止设置仍然有效。':
     '换人以游戏内的 COST 上限为准。应用后请点击“保存方案”。')}</p>
   <div className="bond-footer-actions">
    <button className="button" type="button" onClick={onClose}>取消</button>
    <button className="button primary" type="button" disabled={!!error} aria-describedby="rotation-hint" onClick={apply}><Check size={16}/>应用设置</button>
   </div>
  </div>
  <dialog ref={confirmation} className="rotation-confirm" aria-labelledby="rotation-confirm-title" aria-describedby="rotation-confirm-note"
   onKeyDown={e=>{if(e.key==='Escape'||e.key==='Tab')e.stopPropagation();}}>
   <h3 id="rotation-confirm-title">尚未启用自动换人</h3>
   <p id="rotation-confirm-note">应用后只会将配置保存到当前草稿，任务不会自动换人。若要启用，请返回设置并打开「启用自动换人」。</p>
   <div>
    <button className="button" type="button" onClick={()=>confirmation.current?.close()}>返回设置</button>
    <button className="button primary" type="button" onClick={()=>{confirmation.current?.close();onApply(draft);}}>仅保存配置</button>
   </div>
  </dialog>
 </Modal>;
}
