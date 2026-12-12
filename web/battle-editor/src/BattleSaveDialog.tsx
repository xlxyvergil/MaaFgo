import {Info,Save} from 'lucide-react';
import {Modal} from './EditorModal';
import {battleFileStem,canonicalBattleFileName,sameBattleFileName} from './battleFileName';
import type {BattleSource,PreparedBattleSave} from './battleSave';

export function BattleSaveDialog({name,source,pending,directory,busy,onName,onClose,onSave,onConfirm,onRename}:{
 name:string;source:BattleSource|null;pending:PreparedBattleSave|null;directory?:string;busy:boolean;
 onName:(value:string)=>void;onClose:()=>void;onSave:()=>void;onConfirm:()=>void;onRename:()=>void;
}) {
 const replacing=!!pending?.target;
 const stem=battleFileStem(name);
 let preview='',error='';
 if(stem.trim()){
  try{preview=canonicalBattleFileName(name);}catch(e){error=(e as Error).message;}
 }
 return <Modal key={replacing?'replace':'name'} title={replacing?'是否替换原文件？':source&&sameBattleFileName(source.name,name)?'保存正式方案':'另存为正式方案'} onClose={onClose} closeDisabled={busy}>
  <div className="modal-content">
   {replacing?<>
    <p>已存在方案 <strong>{pending!.target!.name}</strong>，是否用当前编辑内容替换？</p>
    <label className="field"><span>将替换的文件</span><div className="path-display">{pending!.target!.path}</div></label>
    <div className="hint"><Info size={15}/><span>替换前会备份旧文件；如果文件已被其他窗口修改，将阻止替换并保留当前编辑内容。</span></div>
    <div className="modal-bottom"><button className="button" disabled={busy} data-autofocus onClick={onClose}>取消</button><button className="button" disabled={busy} onClick={onRename}>另存新文件</button><button className="button primary" disabled={busy} onClick={onConfirm}><Save size={17}/>{busy?'正在保存…':'替换原文件'}</button></div>
   </>:<>
    <label className="field"><span>文件名</span><input autoFocus aria-label="文件名" disabled={busy} value={stem} onChange={event=>onName(battleFileStem(event.target.value))} placeholder="请输入文件名"/></label>
    {error&&<p role="alert" className="import-error">{error}</p>}
    <label className="field"><span>保存位置</span><div className="path-display">{directory}\{preview}</div></label>
    <div className="hint"><Info size={15}/><span>保存时会自动添加 .json 后缀。如果有同名文件，替换前会再次确认。</span></div>
    <div className="modal-bottom"><button className="button" disabled={busy} onClick={onClose}>取消</button><button className="button primary" disabled={busy||!preview} onClick={onSave}><Save size={17}/>{busy?'正在保存…':'确认保存'}</button></div>
   </>}
  </div>
 </Modal>;
}
