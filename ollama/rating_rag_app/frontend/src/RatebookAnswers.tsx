import React from 'react';
import AnswerMarkdown from './AnswerMarkdown';

type Citation={project?:string;path?:string;location?:string;kind?:string;excerpt?:string};
export type Answer={kind:string;answer:string;citations:Citation[];note?:string;timings?:Record<string,number>};
export type Turn={id:string;question:string;answer?:Answer;error?:string};

export function updateTurn(turns:Turn[],id:string,change:Partial<Pick<Turn,'answer'|'error'>>){
  return turns.map(turn=>turn.id===id?{...turn,...change}:turn);
}

const timingLabels:Record<string,string>={
  catalog_seconds:'Catalog check',retrieval_seconds:'Source evidence',ollama_seconds:'Ollama',
  model_load_seconds:'Model load',prompt_eval_seconds:'Prompt evaluation',
  generation_seconds:'Token generation',total_seconds:'Total'
};
const seconds=(value:number)=>value<0.01?'< 0.01 s':value.toFixed(2)+' s';

export default function RatebookAnswers({turns,activeId,phase,onRetry}:{
  turns:Turn[];activeId?:string;phase:string;onRetry:(question:string)=>void
}){
  return <>{turns.map(turn=>{
    const {answer}=turn;
    const active=turn.id===activeId;
    return <article className="ri-answer" key={turn.id}>
      <h3 className="ri-answer-kind">Question</h3>
      <p className="ri-submitted-question">{turn.question}</p>
      {active&&<p className="ri-answer-state" role="status">{phase}</p>}
      {!active&&!answer&&<div className="ri-alert" role="status">
        <span>{turn.error||'Request interrupted.'}</span>
        <button className="text-button" disabled={!!activeId} onClick={()=>onRetry(turn.question)}>Retry</button>
      </div>}
      {answer&&<>
        <h3 className="ri-answer-kind">{({
          ai_explanation:'AI explanation',routine_evidence:'Exported routine evidence',
          deterministic_source_summary:'Exported source summary',retrieved_evidence:'Retrieved evidence',
          abstention:'Insufficient evidence'
        } as Record<string,string>)[answer.kind]||'Explanation'}</h3>
        <div className="ri-answer-text"><AnswerMarkdown content={answer.answer}/></div>
        {answer.note&&<p className="ri-muted">{answer.note}</p>}
        {!!answer.citations.length&&<div className="ri-citations">
          <b>Cited source evidence</b>
          {answer.citations.map((cite,index)=><details key={index}>
            <summary>{cite.path} · {cite.location}</summary><small>{cite.project}</small><p>{cite.excerpt}</p>
          </details>)}
        </div>}
        {answer.timings&&<details className="ri-steps">
          <summary>Response timing · {seconds(answer.timings.total_seconds)}</summary>
          <dl className="ri-timings">{Object.entries(timingLabels).filter(([key])=>answer.timings?.[key]!==undefined)
            .map(([key,label])=><div key={key}><dt>{label}</dt><dd>{seconds(answer.timings![key])}</dd></div>)}
          </dl>
          {!('ollama_seconds' in answer.timings)&&<p>Answered directly from the export.</p>}
        </details>}
      </>}
    </article>;
  })}</>;
}
