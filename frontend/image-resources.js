'use strict';
const REPORT_IMAGE_TYPES=new Set(['image/png','image/jpeg','image/webp','image/gif']);
const reportImageCache=new Map();
let reportImageDatabase;
function imageResourceDatabase(){
 if(!reportImageDatabase)reportImageDatabase=new Promise((resolve,reject)=>{
  const request=indexedDB.open('eaas-report-image-resources-v1',1);
  request.onupgradeneeded=()=>request.result.createObjectStore('images',{keyPath:'id'});
  request.onsuccess=()=>resolve(request.result);
  request.onerror=()=>{reportImageDatabase=null;reject(new Error('图片资源库不可用'));};
  request.onblocked=()=>{reportImageDatabase=null;reject(new Error('图片资源库被其他窗口占用，请关闭后重试'));};
 });
 return reportImageDatabase;
}
async function imageResourceRequest(mode,operation){
 const db=await imageResourceDatabase();
 return new Promise((resolve,reject)=>{
  const transaction=db.transaction('images',mode),request=operation(transaction.objectStore('images'));
  transaction.oncomplete=()=>resolve(request.result);
  transaction.onerror=()=>reject(new Error('图片资源读写失败，可能存储空间不足'));
  transaction.onabort=()=>reject(new Error('图片资源操作已取消'));
 });
}
// Only this adapter owns storage; rendering and component JSON use resource IDs.
const reportImageResources={
 async list(){const rows=await imageResourceRequest('readonly',store=>store.getAll());return rows.map(({blob,...metadata})=>metadata).sort((a,b)=>b.createdAt.localeCompare(a.createdAt));},
 async get(id){return imageResourceRequest('readonly',store=>store.get(id));},
 async upload(file){
  if(!REPORT_IMAGE_TYPES.has(file.type))throw new Error('仅支持 PNG、JPEG、WebP、GIF 图片');
  if(!file.size||file.size>10*1024*1024)throw new Error('图片大小须大于 0 且不超过 10MB');
  let bitmap;
  try{bitmap=await createImageBitmap(file);}catch{throw new Error('无法读取图片内容，请检查文件是否损坏');}
  const width=bitmap.width,height=bitmap.height;bitmap.close();
  if(width>8192||height>8192||width*height>16000000)throw new Error('图片宽高不能超过 8192px，像素总数不能超过 1600 万');
  const resource={id:'report-image-'+crypto.randomUUID(),name:file.name.slice(0,200),type:file.type,size:file.size,width,height,createdAt:new Date().toISOString(),blob:file};
  await imageResourceRequest('readwrite',store=>store.put(resource));
  const {blob,...metadata}=resource;return metadata;
 }
};
function resolveReportImage(id){
 if(!reportImageCache.has(id))reportImageCache.set(id,reportImageResources.get(id).then(resource=>{
  if(!resource||!(resource.blob instanceof Blob)||!REPORT_IMAGE_TYPES.has(resource.type))throw new Error('图片资源不存在或不可用');
  return {url:URL.createObjectURL(resource.blob),width:resource.width,height:resource.height};
 }).catch(error=>{reportImageCache.delete(id);throw error;}));
 return reportImageCache.get(id);
}
function imageLoadFailed(frame,message){
 frame.dataset.imageState='error';frame.setAttribute('aria-busy','false');
 const img=frame.querySelector('img');if(img){img.hidden=true;img.removeAttribute('src');}
 const placeholder=frame.querySelector('.image-placeholder');if(placeholder){placeholder.hidden=false;placeholder.querySelector('.image-load-status').textContent=message;}
}
function hydrateReportImages(root=document){
 const frames=[...(root.matches?.('.report-image[data-image-resource]')?[root]:[]),...root.querySelectorAll('.report-image[data-image-resource]')];
 for(const frame of frames){
  if(frame.dataset.imageBound)continue;frame.dataset.imageBound='true';
  const img=frame.querySelector('img');
  resolveReportImage(frame.dataset.imageResource).then(resource=>{
   if(!frame.isConnected)return;
   img.onload=()=>{if(!frame.isConnected)return;frame.dataset.imageState='ready';frame.setAttribute('aria-busy','false');frame.querySelector('.image-placeholder').hidden=true;img.hidden=false;};
   img.onerror=()=>imageLoadFailed(frame,'图片加载失败');img.src=resource.url;
  }).catch(()=>{if(frame.isConnected)imageLoadFailed(frame,'图片资源不可用');});
 }
}
new MutationObserver(records=>{for(const record of records)for(const node of record.addedNodes)if(node.nodeType===1)hydrateReportImages(node);}).observe(document.body,{childList:true,subtree:true});
window.addEventListener('pagehide',event=>{if(event.persisted)return;for(const resource of reportImageCache.values())resource.then(asset=>URL.revokeObjectURL(asset.url)).catch(()=>{});reportImageCache.clear();});
