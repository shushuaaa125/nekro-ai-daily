// Use the NA session on this origin only. No cookies, URL tokens or new storage.
const panelRoot = location.pathname.replace(/\/(panel|observe)\/?$/, '');
const panelImages = new Map();
const panelMain = document.querySelector('main, .wrap');
const panelGate = document.createElement('p');
panelGate.setAttribute('role','status');
panelGate.style.cssText='padding:24px;text-align:center;font:16px/1.8 system-ui';
panelMain.before(panelGate);
panelMain.hidden=true;
panelGate.textContent='正在验证 NA 管理员身份…';
function panelToken(){
  try {
    const token=JSON.parse(localStorage.getItem('auth-storage') || '{}')?.state?.token;
    return typeof token==='string' ? token.trim() : '';
  } catch {return '';}
}
function clearPanelImages(){
  for(const [img,url] of panelImages){URL.revokeObjectURL(url);img.removeAttribute('src');}
  panelImages.clear();
}
let panelBlocked=false;
function denyPanel(status){
  panelBlocked=true;
  clearPanelImages();
  panelMain.hidden=true;
  panelMain.style.display='none';
  panelGate.hidden=false;
  panelGate.textContent=status===403?'当前账号没有管理权限。请使用 NA 管理员账号登录后刷新。':'请先在同一浏览器、同一站点登录 NA 管理面板，再刷新此页。';
  throw new Error(panelGate.textContent);
}
window.addEventListener('storage',e=>{if(e.key==='auth-storage'||e.key===null)location.reload();});
window.addEventListener('pagehide',clearPanelImages);
window.addEventListener('pageshow',e=>{if(e.persisted)location.reload();});
async function panelFetch(path,options={}){
  const u=new URL(path,location.href);
  if(u.origin!==location.origin || !u.pathname.startsWith(panelRoot+'/api/') || u.searchParams.has('token'))throw Error('无效的插件请求地址');
  const token=panelToken();
  if(!token||panelBlocked)return denyPanel(401);
  const headers=new Headers(options.headers);
  headers.set('Authorization','Bearer '+token);
  const res=await fetch(u,{...options,headers,cache:'no-store',credentials:'omit',redirect:'error',mode:'same-origin',referrerPolicy:'no-referrer'});
  if(token!==panelToken())return denyPanel(401);
  if(res.status===401||res.status===403){
    if(res.status===403&&u.pathname===panelRoot+'/api/observe/approve')throw Error('冻结基线需要 NA 超级用户权限。');
    return denyPanel(res.status);
  }
  if(res.ok&&!panelBlocked){panelGate.hidden=true;panelMain.hidden=false;}
  if(!res.ok&&!panelGate.hidden)panelGate.textContent='读取失败，请刷新重试。';
  return res;
}
async function panelImage(img,path){
  const previous=panelImages.get(img);
  if(previous)URL.revokeObjectURL(previous);
  panelImages.delete(img);img.removeAttribute('src');img.style.display='none';
  const ticket=Symbol();img.panelTicket=ticket;
  const res=await panelFetch(path);
  if(!res.ok||res.headers.get('content-type')?.split(';')[0]!=='image/png')throw Error('预览图片不可用');
  const blob=await res.blob();
  if(panelBlocked||img.panelTicket!==ticket)return;
  const url=URL.createObjectURL(blob);panelImages.set(img,url);img.src=url;img.style.display='block';
}
