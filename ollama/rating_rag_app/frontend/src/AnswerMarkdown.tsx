import React from 'react';

function inline(text:string):React.ReactNode[]{
  const elements:React.ReactNode[]=[];
  const tokens=/(\x60[^\x60\n]+\x60|\*\*[^*\n]+\*\*|__[^_\n]+__)/g;
  let start=0;
  for(const match of text.matchAll(tokens)){
    const index=match.index!;
    elements.push(text.slice(start,index));
    const token=match[0];
    elements.push(token.startsWith('\x60')
      ? <code key={index}>{token.slice(1,-1)}</code>
      : <strong key={index}>{inline(token.slice(2,-2))}</strong>);
    start=index+token.length;
  }
  elements.push(text.slice(start));
  return elements;
}

const fence=/^\s*(?:\x60{3,}|~{3,})/;
const heading=/^\s*(#{1,6})\s+(.+)$/;
const item=/^\s*(?:([-+*])|(\d+)[.)])\s+(.+)$/;

// Render a limited Markdown vocabulary through React text nodes. Source HTML,
// inline event handlers, and URLs never become executable markup or links.
export default function AnswerMarkdown({content}:{content:string}){
  const lines=content.replace(/\r\n?/g,'\n').split('\n');
  const blocks:React.ReactNode[]=[];
  let index=0;
  while(index<lines.length){
    const start=index;
    const line=lines[index++];
    if(!line.trim())continue;
    if(fence.test(line)){
      const code:string[]=[];
      while(index<lines.length&&!fence.test(lines[index]))code.push(lines[index++]);
      if(index<lines.length)index++;
      blocks.push(<pre key={start}><code>{code.join('\n')}</code></pre>);
      continue;
    }
    const title=line.match(heading);
    if(title){
      blocks.push(React.createElement('h'+title[1].length,{key:start},inline(title[2])));
      continue;
    }
    const first=line.match(item);
    if(first){
      const ordered=!!first[2];
      const entries=[first[3]];
      while(index<lines.length){
        const next=lines[index].match(item);
        if(!next||!!next[2]!==ordered)break;
        entries.push(next[3]);
        index++;
      }
      const List=ordered?'ol':'ul';
      blocks.push(<List key={start} start={ordered?Number(first[2]):undefined}>
        {entries.map((entry,entryIndex)=><li key={entryIndex}>{inline(entry)}</li>)}
      </List>);
      continue;
    }
    const paragraph=[line];
    while(index<lines.length&&lines[index].trim()&&!fence.test(lines[index])
      &&!heading.test(lines[index])&&!item.test(lines[index]))paragraph.push(lines[index++]);
    blocks.push(<p key={start}>{inline(paragraph.join('\n'))}</p>);
  }
  return <>{blocks}</>;
}
