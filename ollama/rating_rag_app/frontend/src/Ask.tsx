import React, {useEffect, useRef, useState} from 'react';
import AnswerMarkdown from './AnswerMarkdown';
import './chat-format.css';

type Source={project:string;path:string;location?:string};
type Message={role:string;content:string;route?:string;model?:string;sources?:Source[];timing?:string};
type Conversation={id:string;title:string;updated_at:string};

async function request(path:string, init?:RequestInit){
  const response=await fetch('/api'+path,init);
  if(!response.ok){let message=await response.text();try{message=JSON.parse(message).detail||message}catch{}throw Error(message)}
  return response.json();
}

function AnswerContent({content,markdown}:{content:string;markdown:boolean}){
  const fence=/```([^\n`]*)\n?([\s\S]*?)(?:```|$)/g;
  const blocks:React.ReactNode[]=[];let cursor=0;let match:RegExpExecArray|null;let key=0;
  const prose=(text:string)=><div className="answer-prose" key={key++}>{markdown?<AnswerMarkdown content={text}/>:text}</div>;
  while((match=fence.exec(content))!==null){
    if(match.index>cursor)blocks.push(prose(content.slice(cursor,match.index)));
    const language=match[1].trim()||'code';const source=match[2].replace(/\n$/, '');
    blocks.push(<div className="answer-code" key={key++}><div className="answer-code-head"><span>{language}</span><button onClick={()=>navigator.clipboard?.writeText(source).catch(()=>{})}>Copy</button></div><pre><code>{source}</code></pre></div>);
    cursor=fence.lastIndex;
  }
  if(cursor<content.length)blocks.push(prose(content.slice(cursor)));
  return <div className="answer-content">{blocks}</div>;
}

export default function Ask({toast}:{toast:(message:string)=>void}){
  const [input,setInput]=useState('');
  const [messages,setMessages]=useState<Message[]>([]);
  const [conversations,setConversations]=useState<Conversation[]>([]);
  const [conversationId,setConversationId]=useState<string|null>(null);
  const [busy,setBusy]=useState(false);
  const end=useRef<HTMLDivElement>(null);

  const refreshConversations=async()=>{
    try{const data=await request('/conversations');setConversations(data.conversations)}
    catch(error:any){toast(error.message)}
  };
  const openConversation=async(id:string)=>{
    if(!id){setConversationId(null);setMessages([]);return}
    try{
      const data=await request('/conversations/'+encodeURIComponent(id));
      setConversationId(data.id);
      setMessages(data.messages.map((message:Message)=>({...message,timing:message.route?'saved':'',sources:message.sources||[]})));
    }catch(error:any){toast(error.message)}
  };
  useEffect(()=>{refreshConversations()},[]);
  useEffect(()=>{end.current?.scrollIntoView({behavior:'smooth'})},[messages]);

  const send=async(question=input)=>{
    if(!question.trim()||busy)return;
    const history=messages.map(({role,content})=>({role,content})).slice(-10);
    const next=[...messages,{role:'user',content:question},{role:'assistant',content:'',sources:[]}];
    setMessages(next);setInput('');setBusy(true);
    try{
      const response=await fetch('/api/ask',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({question,history,conversation_id:conversationId})});
      if(!response.ok){let message=await response.text();try{message=JSON.parse(message).detail||message}catch{}throw Error(message)}
      const reader=response.body!.getReader();const decoder=new TextDecoder();let buffer='';
      while(true){
        const {value,done}=await reader.read();if(done)break;buffer+=decoder.decode(value,{stream:true});
        const frames=buffer.split('\n\n');buffer=frames.pop()||'';
        for(const frame of frames){
          const line=frame.split('\n').find(item=>item.startsWith('data: '));if(!line)continue;
          const data=JSON.parse(line.slice(6));
          if(data.conversation_id)setConversationId(data.conversation_id);
          if(data.token)setMessages(old=>{const copy=[...old];copy[copy.length-1]={...copy[copy.length-1],content:copy[copy.length-1].content+data.token};return copy});
          if(data.done){
            setMessages(old=>{const copy=[...old];copy[copy.length-1]={...copy[copy.length-1],route:data.route,model:data.model,sources:data.sources,timing:`${data.first_token_seconds?data.first_token_seconds.toFixed(1)+'s':'—'} first token · ${data.total_seconds.toFixed(1)}s total`};return copy});
            await refreshConversations();
          }
          if(data.error)throw Error(data.error);
        }
      }
    }catch(error:any){toast(error.message);setMessages(old=>old.slice(0,-1))}
    finally{setBusy(false)}
  };

  const remove=async()=>{
    if(!conversationId)return;
    try{await request('/conversations/'+encodeURIComponent(conversationId),{method:'DELETE'});setConversationId(null);setMessages([]);await refreshConversations()}
    catch(error:any){toast(error.message)}
  };

  return <><div className="page-heading"><div><div className="eyebrow">GROUNDED ASSISTANT</div><h1>Ask rating</h1><p>Ask about rating XML, documentation, code, or how they work together.</p></div></div><div className="chat-shell"><div className="chat-head"><div className="assistant-mark">✳</div><div className="chat-title"><b>Rating assistant</b><small>Answers grounded in your indexed sources</small></div><select className="conversation-select" aria-label="Saved conversations" value={conversationId||''} onChange={event=>openConversation(event.target.value)}><option value="">New conversation</option>{conversations.map(item=><option key={item.id} value={item.id}>{item.title}</option>)}</select>{conversationId&&<button className="text-button delete-chat" onClick={remove}>Delete</button>}<span className="online-label"><i/> READY</span></div><div className="chat-body">{messages.length===0?<div className="welcome"><div className="welcome-mark">✳</div><h2>What would you like to understand?</h2><p>Ask a question across ratebooks, documents and code. Prefix with <code>/ratebook</code>, <code>/docs</code>, <code>/code</code> or <code>/all</code> to guide retrieval.</p><div className="suggestions">{['Explain how a rate factor affects the premium','What does this rate table define?','How does the rating code use the ratebook?'].map(s=><button onClick={()=>send(s)} key={s}>{s}<span>↗</span></button>)}</div></div>:messages.map((message,index)=><div className={'message '+message.role} key={index}><div className="message-avatar">{message.role==='user'?'A':'✳'}</div><div className="message-content"><div className="message-name">{message.role==='user'?'You':'Rating assistant'}</div><div className="message-text">{message.content?<AnswerContent content={message.content} markdown={message.role==='assistant'}/>:<span className="typing">Thinking<span>.</span><span>.</span><span>.</span></span>}</div>{message.role==='assistant'&&message.route&&<div className="answer-meta">{message.route} · {message.model} · {message.timing||'saved answer'}</div>}{message.role==='assistant'&&!!message.sources?.length&&<div className="citations"><b>Sources</b>{message.sources.map((source,index)=><span key={index}>{source.path?.split(/[\\/]/).pop()} {source.location&&`· ${source.location}`}</span>)}</div>}</div></div>)}<div ref={end}/></div><div className="composer"><textarea value={input} onChange={event=>setInput(event.target.value)} onKeyDown={event=>{if(event.key==='Enter'&&!event.shiftKey){event.preventDefault();send()}}} placeholder="Ask about a rate table, rating rule, or code path…" rows={2}/><div className="composer-foot"><span>Chats are saved locally · Enter to send · Shift + Enter for a new line</span><button className="send-button" disabled={!input.trim()||busy} onClick={()=>send()}>↑</button></div></div></div></>;
}
