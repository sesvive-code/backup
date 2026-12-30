import {useSyncExternalStore} from 'react';
import {api} from './api';
const listeners=new Set<()=>void>();
let versions:Record<string,string>={};
export function useWorkspaceRevision(...keys:string[]){
 return useSyncExternalStore(callback=>{listeners.add(callback);return()=>listeners.delete(callback)},()=>keys.map(key=>versions[key]||'').join('|'));
}
export function notifyWorkspaceChanged(){
 window.dispatchEvent(new Event('workspace-data-changed'));
 try{localStorage.setItem('workspace-data-changed',String(Date.now()))}catch{/* Storage may be unavailable. Polling still works. */}
}
export function startWorkspaceSync(){
 let stopped=false,timer:ReturnType<typeof setTimeout>,pending=false,running=false;
 const control=new AbortController();
 async function poll(){
  if(stopped)return;
  if(running){pending=true;return}
  clearTimeout(timer);running=true;
  try{
   const result=await api<{versions:Record<string,string>}>('/workspace/state',{signal:control.signal});
   if(!stopped&&JSON.stringify(result.versions)!==JSON.stringify(versions)){
    versions=result.versions;listeners.forEach(callback=>callback());
   }
  }catch{/* Existing page requests surface actionable errors; keep retrying freshness. */}
  finally{running=false;if(!stopped){const delay=pending?0:document.hidden?15000:3000;pending=false;timer=setTimeout(poll,delay)}}
 }
 const refresh=()=>{void poll()};
 const storage=(event:StorageEvent)=>{if(event.key==='workspace-data-changed')refresh()};
 window.addEventListener('workspace-data-changed',refresh);window.addEventListener('focus',refresh);window.addEventListener('storage',storage);document.addEventListener('visibilitychange',refresh);
 void poll();
 return()=>{stopped=true;control.abort();clearTimeout(timer);window.removeEventListener('workspace-data-changed',refresh);window.removeEventListener('focus',refresh);window.removeEventListener('storage',storage);document.removeEventListener('visibilitychange',refresh)};
}
