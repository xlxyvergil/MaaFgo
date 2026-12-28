let token='';
let projectId:string|undefined;
let projectFromUrlRead=false;
const projectPattern=/^[a-f0-9]{64}$/;
export class ApiError extends Error {code:string;details:any;status:number;constructor(status:number,body:any){super(body?.error?.message||`服务请求失败 (${status})`);this.status=status;this.code=body?.error?.code;this.details=body?.error?.details;}}
function sessionHeaders():Record<string,string> {return {...(projectId?{'X-Editor-Project':projectId}:{}),...(token?{'X-Editor-Token':token}:{})};}
function projectMismatch(actualProject:unknown):ApiError {
 return new ApiError(409,{error:{code:'project_mismatch',message:'当前端口已切换到另一份 MaaFGO，旧页面不会连接或保存到新目录。当前内容仍保留，可下载 JSON 备份后从启动工具重新打开。',details:{expectedProject:projectId,actualProject}}});
}
function bindProjectFromUrl():void {
 if(projectFromUrlRead)return;
 const values=typeof window==='undefined'?[]:new URLSearchParams(window.location.search).getAll('project');
 if(values.length>1||(values.length===1&&!projectPattern.test(values[0])))throw new ApiError(400,{error:{code:'invalid_project',message:'编辑器地址中的安装目录标识无效，请从启动工具重新打开。'}});
 projectId=values[0];projectFromUrlRead=true;
}
export async function api<T=any>(path:string,method='GET',data?:any,signal?:AbortSignal):Promise<T> {
 const res=await fetch(`/api${path}`,{method,headers:{...sessionHeaders(),...(data===undefined?{}:{'Content-Type':'application/json'})},body:data===undefined?undefined:JSON.stringify(data),signal,credentials:'same-origin',redirect:'error'});
 const body=await res.json();if(!res.ok)throw new ApiError(res.status,body);return body;
}
async function deleteLibraryFile(target:{name:string}|{id:string},expectedHash:string){
 const draft='id' in target,kind=draft?'草稿':'方案';
 const unconfirmed=`暂时无法确认删除结果。请点击“刷新”，核对${kind}是否还在。`;
 let result:{name?:string;id?:string;libraryWarning?:string};
 try{result=await api(draft?'/library/delete-draft':'/library/delete','POST',{...target,expectedHash});}
 catch(cause){
  if(!(cause instanceof ApiError))throw new Error(unconfirmed);
  if(cause.code==='not_found')throw new Error(`当前运行的编辑器服务不支持删除${kind}。请保存草稿，点击“停止服务”后重新启动编辑器再试。`);
  throw cause;
 }
 if(draft?result?.id!==target.id:result?.name!==target.name)throw new Error(unconfirmed);
 return result;
}
export const apiDeleteBattle=(name:string,expectedHash:string)=>deleteLibraryFile({name},expectedHash);
export const apiDeleteDraft=(id:string,expectedHash:string)=>deleteLibraryFile({id},expectedHash);
export async function session(){
 token='';bindProjectFromUrl();
 const res=await fetch('/health',{cache:'no-store',credentials:'same-origin',redirect:'error'});
 let health:any;try{health=await res.json();}catch{throw new ApiError(502,{error:{code:'invalid_health',message:'本地服务没有返回有效的编队编辑器身份。'}});}
 if(!res.ok)throw new ApiError(res.status,health);
 if(health?.service!=='maafgo-battle-editor'||health?.protocolVersion!==1||typeof health?.projectId!=='string'||!projectPattern.test(health.projectId))throw new ApiError(409,{error:{code:'invalid_health',message:'当前端口不是兼容的 MaaFGO 编队编辑器，请从启动工具重新打开。'}});
 if(projectId&&projectId!==health.projectId)throw projectMismatch(health.projectId);
 projectId??=health.projectId;
 const result=await api('/session');
 if(result==null||typeof result!=='object'||Array.isArray(result))throw new ApiError(502,{error:{code:'invalid_session',message:'编辑器会话响应无效，请重新连接。'}});
 if(result.projectId!=null&&result.projectId!==projectId)throw projectMismatch(result.projectId);
 if(typeof result.token!=='string'||!result.token)throw new ApiError(502,{error:{code:'invalid_session',message:'编辑器会话响应无效，请重新连接。'}});
 token=result.token;return result;
}

/** Upload only to the authenticated loopback editor; no base64 JSON expansion. */
export async function apiImage(blob:Blob,mime:string,signal?:AbortSignal):Promise<any> {
 const res=await fetch('/api/import-image',{method:'POST',headers:{'Content-Type':mime,...sessionHeaders()},body:blob,signal,credentials:'same-origin'});
 const body=await res.json();if(!res.ok)throw new ApiError(res.status,body);return body;
}

type InventoryRegion='CN'|'JP'|null;
export interface BondInventoryStatus {
 available:boolean;
 count:number;
 catalogComplete?:boolean;
 generatedAt?:string|null;
 capturedAt?:string|null;
 source?:'capture'|'scan';
 region?:InventoryRegion;
 bondKnown?:number;
}
export interface BondInventorySettings {
 inventory:{servants:BondInventoryStatus;equips:BondInventoryStatus};
}
export type BondInventoryImportResult=BondInventorySettings&{
 imported:{region:InventoryRegion;servants:number;equips:number;bondKnown:number;unmatchedCardCount?:number;backupCreated?:boolean};
};

/** Preserve the original bytes, including gzip, and send only to the bound editor session. */
export async function apiBondInventory(file:Blob,signal?:AbortSignal):Promise<BondInventoryImportResult> {
 if(!file.size)throw new Error('抓包文件为空，无法导入。请重新导出登录响应正文后重试。');
 if(file.size>64*1024*1024)throw new Error('抓包文件超过 64 MiB，无法导入。请只导出单次登录的 toplogin 响应正文后重试。');
 let heartbeat:{bondInventoryImport?:boolean}|null;
 try{heartbeat=await api('/heartbeat','POST',{},signal);}
 catch(cause){
  if(cause instanceof ApiError&&cause.code==='project_mismatch')throw cause;
  if(cause instanceof Error&&cause.name==='AbortError')throw cause;
  throw new Error('无法连接当前编队编辑器，抓包尚未导入。请关闭弹窗并点击“重新连接”，再选择文件。');
 }
 if(heartbeat?.bondInventoryImport!==true)throw new Error('当前运行的编队编辑器服务不支持抓包导入，文件尚未上传。请关闭弹窗并保存草稿，重新运行“打开编队编辑器.cmd”后再导入。');
 const unconfirmed='暂时无法确认抓包导入结果。请重新打开“自动羁绊最大化”核对库存，再决定是否重新导入。';
 let res:Response,body:unknown;
 try{
  res=await fetch('/api/bond/import-inventory',{method:'POST',headers:{'Content-Type':'application/json',...sessionHeaders()},body:file,signal,credentials:'same-origin',redirect:'error'});
  body=await res.json();
 }catch(cause){
  if(cause instanceof Error&&cause.name==='AbortError')throw cause;
  throw new Error(unconfirmed);
 }
 if(!res.ok)throw new ApiError(res.status,body);
 const result=body as BondInventoryImportResult|null;
 if(!result?.inventory?.servants?.available||!result.inventory.equips?.available||!result.imported||
  ![result.imported.servants,result.imported.equips,result.imported.bondKnown].every(count=>Number.isSafeInteger(count)&&count>=0))throw new Error(unconfirmed);
 return result;
}

export type SupportCEInstallResult={installed:number;name:string;version:string};

function supportCERequestError(cause:unknown,uploadStarted:boolean):unknown {
 if(cause instanceof ApiError){
  const message=cause.code==='invalid_token'
   ?'编辑器会话已失效，礼装扩展尚未安装。请返回编辑器点击“重新连接”，再重新选择扩展包 ZIP。当前编队和编辑内容会保留。'
   :cause.code==='service_stopping'
    ?'本地编辑服务正在停止，礼装扩展尚未安装。请从 MaaFGO 重新打开编辑器，再重新选择扩展包 ZIP。当前编队和编辑内容会保留。'
    :undefined;
  return message?new ApiError(cause.status,{error:{code:cause.code,message,details:cause.details}}):cause;
 }
 if(cause instanceof Error&&cause.name==='AbortError')return cause;
 const message=uploadStarted
  ?'礼装扩展上传连接已中断，暂时无法确认安装结果。请返回编辑器点击“重新连接”，先检查礼装列表；如未安装，再重新选择扩展包 ZIP。当前编队和编辑内容会保留。'
  :'无法连接或确认本地编辑服务，礼装扩展尚未上传。请确认 MaaFGO 仍在运行，返回编辑器点击“重新连接”后重试。当前编队和编辑内容会保留。';
 return new ApiError(0,{error:{code:'support_ce_connection',message}});
}

/** The local service chooses the installation directory; uploads contain no filesystem path. */
export async function apiSupportCE(blob:Blob,signal?:AbortSignal):Promise<SupportCEInstallResult> {
 if(!blob.size||blob.size>64*1024*1024)throw new ApiError(413,{error:{code:'support_ce_size',message:'礼装扩展包为空或超过 64 MiB，无法安装。请选择完整且不超过 64 MiB 的礼装扩展 ZIP 后重试。'}});
 // Check the existing session with a small request before sending a large ZIP.
 // Never silently renew its token or retry an upload with an unknown outcome.
 try{await api('/heartbeat','POST',{},signal);}catch(cause){throw supportCERequestError(cause,false);}
 let res:Response;
 try{res=await fetch('/api/support-ce/install',{method:'POST',headers:{'Content-Type':'application/zip',...sessionHeaders()},body:blob,signal,credentials:'same-origin'});}
 catch(cause){throw supportCERequestError(cause,true);}
 let body:any;
 try{body=await res.json();}catch{throw new Error('礼装扩展安装结果无法读取。请重新打开编队编辑器后检查礼装列表；如未安装，请再次点击“安装礼装扩展”。');}
 if(!res.ok)throw supportCERequestError(new ApiError(res.status,body),true);
 if(!body||!Number.isSafeInteger(body.installed)||body.installed<0||typeof body.name!=='string'||typeof body.version!=='string')throw new Error('礼装扩展安装结果无法确认。请重新打开编队编辑器后检查礼装列表；如未安装，请再次点击“安装礼装扩展”。');
 return body;
}

/** Card artwork uses the same authenticated session as JSON, without putting its token in a URL. */
export async function apiPNG(path:string,signal?:AbortSignal,priority:RequestPriority='auto'):Promise<{blob:Blob;portraitSource:string|null}> {
 if(!/^\/api\/(?!\/)/.test(path)||path.includes('\\'))throw new Error('卡图地址必须来自本地服务。');
 const res=await fetch(path,{method:'GET',headers:sessionHeaders(),signal,priority,credentials:'same-origin'});
 if(!res.ok){let body:any;try{body=await res.json();}catch{}throw new ApiError(res.status,body);}
 if(res.headers.get('Content-Type')?.split(';')[0].trim().toLowerCase()!=='image/png')throw new Error('卡图服务返回了无法识别的图片格式。');
 const blob=await res.blob();if(!blob.size)throw new Error('卡图服务返回了空图片。');
 return {blob,portraitSource:res.headers.get('X-Editor-Card-Portrait-Source')??res.headers.get('X-Editor-NP-Portrait-Source')};
}

/** POST JSON and hand back the open event stream; the caller reads and aborts it. */
export async function apiEventStream(path:string,data:any,signal?:AbortSignal):Promise<ReadableStream<Uint8Array>> {
 const res=await fetch(`/api${path}`,{method:'POST',headers:{...sessionHeaders(),'Content-Type':'application/json',Accept:'text/event-stream'},body:JSON.stringify(data),signal,credentials:'same-origin'});
 if(!res.ok){let body:any;try{body=await res.json();}catch{}throw new ApiError(res.status,body);}
 if(res.headers.get('Content-Type')?.split(';')[0].trim().toLowerCase()!=='text/event-stream'||!res.body)throw new Error('AI 组队服务没有返回对话流，请重新打开编辑器后重试。');
 return res.body;
}
