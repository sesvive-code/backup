import {Fragment} from 'react';

function inline(text) {
  return text.split(/(\x60[^\x60]+\x60|\*\*[^*]+\*\*)/g).map((part,index)=>{
    if(part.length>2&&part.charCodeAt(0)===96&&part.charCodeAt(part.length-1)===96)
      return <code key={index}>{part.slice(1,-1)}</code>;
    if(part.startsWith('**')&&part.endsWith('**'))return <strong key={index}>{part.slice(2,-2)}</strong>;
    return <Fragment key={index}>{part}</Fragment>;
  });
}

export function ChatText({text}) {
  const blocks=[];
  let list=null, paragraph=[], code=null;
  function flush() {
    if(list)blocks.push(list);
    if(paragraph.length)blocks.push({kind:'paragraph',text:paragraph.join('\n')});
    list=null;paragraph=[];
  }
  for(const line of text.split(/\r?\n/)){
    if(/^\s*(?:\x60{3,}|~{3,})/.test(line)){
      if(code){blocks.push({kind:'code',text:code.join('\n')});code=null;}
      else{flush();code=[];}
    }else if(code){
      code.push(line);
    }else if(!line.trim()){
      flush();
    }else if(/^#{1,6}\s+/.test(line)){
      flush();
      blocks.push({kind:'heading',text:line.replace(/^#+\s+/,'')});
    }else if(/^(?:\s*[-*+]\s+|\s*\d+[.)]\s+)/.test(line)){
      const kind=/^\s*\d/.test(line)?'ol':'ul';
      if(list?.kind!==kind){flush();list={kind,items:[]};}
      list.items.push(line.replace(/^\s*(?:[-*+]|\d+[.)])\s+/,''));
    }else{
      if(list)flush();
      paragraph.push(line);
    }
  }
  if(code)blocks.push({kind:'code',text:code.join('\n')});
  flush();
  return <div className="chat-message-body">{blocks.map((block,index)=>{
    if(block.kind==='code')return <pre key={index}><code>{block.text}</code></pre>;
    if(block.kind==='heading')return <h4 key={index}>{inline(block.text)}</h4>;
    if(block.items){
      const List=block.kind;
      return <List key={index}>{block.items.map((item,i)=><li key={i}>{inline(item)}</li>)}</List>;
    }
    return <p className="prose" key={index}>{inline(block.text)}</p>;
  })}</div>;
}

export async function streamReply(body, signal, onProgress, onEvidence) {
  const response=await fetch('/api/chat/stream',{
    method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body),signal,
  });
  if(!response.ok){
    const error=await response.json().catch(()=>null);
    throw Error(typeof error?.detail==='string'?error.detail:'The assistant could not start your reply.');
  }
  const reader=response.body.getReader(), decoder=new TextDecoder();
  let pending='';
  try{
    for(;;){
      const {value,done}=await reader.read();
      if(done)break;
      pending+=decoder.decode(value,{stream:true});
      const records=pending.split('\n');
      pending=records.pop();
      for(const line of records){
        if(!line)continue;
        const event=JSON.parse(line);
        if(event.type==='progress')onProgress(event.message);
        if(event.type==='evidence')onEvidence?.(event.sources);
        if(event.type==='result')return event.data;
        if(event.type==='error')throw Error(event.message);
      }
    }
    throw Error('The assistant connection closed before a reply arrived.');
  }finally{
    await reader.cancel().catch(()=>{});
    reader.releaseLock();
  }
}
