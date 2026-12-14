import type {Json} from './model';

/** Match the Agent's Chaldea V2 inline source (gzip + unpadded base64url). */
export async function encodeOfflinePlan(data:Json):Promise<string> {
 if(!data.team||typeof data.team!=='object'||Array.isArray(data.team)){
  throw new Error('当前方案没有编队，无法生成离线编队文本。请先在编辑器中设置队伍，再点“复制离线方案”。');
 }
 if(typeof CompressionStream==='undefined'){
  throw new Error('当前浏览器不支持压缩方案。请用新版 Chrome 或 Edge 打开编辑器，再点“复制离线方案”。');
 }
 try{
  const stream=new Blob([JSON.stringify(data)]).stream().pipeThrough(new CompressionStream('gzip'));
  const bytes=new Uint8Array(await new Response(stream).arrayBuffer());
  // Keep the argument list bounded even for large imported plans.
  let binary='';
  for(let i=0;i<bytes.length;i+=8192)binary+=String.fromCharCode(...bytes.subarray(i,i+8192));
  return 'data=G'+btoa(binary).replaceAll('+','-').replaceAll('/','_').replace(/=+$/,'');
 }catch{
  throw new Error('离线方案生成失败，未复制到剪贴板。请点击“下载保真 JSON”保留当前方案，再重新打开编辑器导入并重试。');
 }
}
