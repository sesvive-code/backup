export type Dataset = 'demo' | 'local';
export interface Book {book_id:string; synthetic:boolean; name:string; code:string; edition:number; status:string; effective:string; source_file:string; table_count:number; row_count:number; routine_count:number}
export interface Inventory {model:string; default_edition:number; books:Book[]; warnings:string[]}
export interface CatalogSummary {total_books:number;families:number;tables:number;rows:number;routines:number;statuses:{status:string;count:number}[];top_books:Book[];effective_from:string;effective_to:string}
export interface Catalog {dataset:Dataset;synthetic:boolean;total:number;page:number;page_size:number;pages:number;books:Book[];summary:CatalogSummary;default_book_id:string;default_edition:number;model:string;warnings:string[];generation:string}
export interface RateTable {code:string; name:string; source_edition:number; source_file:string; inherited:boolean; row_count:number; parameters:{name:string;kind:string}[]; rows:Record<string,string>[]}
export interface Routine {code:string; name:string; steps:string; tables:string[]; source_file:string}
export interface Explorer {book_id:string;book_name:string;edition:number;tables:RateTable[];routines:Routine[]}
export interface History {role:'user'|'assistant';content:string}
export interface Citation {id:string;project:string;path:string;location:string;kind:string;excerpt:string}
export interface RetrievalInfo {mode:'hybrid'|'lexical'|'unavailable'|'empty'|'not_needed'|'deterministic';status:'generated'|'general'|'extractive'|'evidence_only'|'abstained'|'deterministic';notices:string[];reason?:string;cached:boolean;latency_ms:number}
export interface Answer {citations?:Citation[];retrieval?:RetrievalInfo;answer:string; context:string; degraded:boolean; sources:{edition:number;status:string;file:string}[]; routines:{code:string;edition:number;name:string;status:string;file:string;steps:string;xml:string}[];rating_sources:{file:string;lines:number[];code:string}[];workbook_routines:{routine:string;edition:number;file:string;sheet:string;range:string;code:string}[]}
export interface AssessmentInput {dataset:Dataset;book_id:string;edition:number;scenario:string;source:string;target:string;team:number;days_per_week:number;contingency:number;assumptions:Record<string,number>;confirmed:string[]}
export interface Assessment {scope:{book_id:string;book_name:string;edition:number;source_file:string;tables:number;resolved_rows:number;inherited_tables:number;routines:number;routine_steps:number;unresolved_references:string[]};inputs:AssessmentInput; scenario_label:string;status:string;phases:{name:string;low_days:number;high_days:number;steps:string;exit_criteria:string}[];estimate:{low_days:number;high_days:number;low_weeks:number;high_weeks:number};open_questions:string[];limitations:string;formula:string}
export async function api<T>(path:string, options:RequestInit={}):Promise<T> {
 const response=await fetch('/api'+path, {...options,headers:{'Content-Type':'application/json',...options.headers}});
 let data;try {data=await response.json()}catch {throw new Error('The server returned an unreadable response. Check that the API is running.')}
 if(!response.ok) throw new Error(data.error || (typeof data.detail==='string'?data.detail:'The request could not be completed. Check your inputs and retry.'));
 return data as T;
}
export function scopeQuery(dataset:Dataset, book:Book) {return new URLSearchParams({dataset,book_id:book.book_id}).toString()}
export interface RoutineSummary {code:string;name:string;step_count:number;table_count:number;source_file:string}
export interface RoutineCatalog {book_id:string;book_name:string;edition:number;status:string;effective:string;source_file:string;routines:RoutineSummary[]}
export interface RoutineDetail {
 book_id:string;book_name:string;edition:number;status:string;effective:string;source_file:string;
 routine:{code:string;name:string;steps:string;xml:string;step_count:number;tables:string[];source_file:string};
 tables:{code:string;name:string;available:boolean;inherited:boolean;source_edition:number|null;source_file:string|null;row_count:number;parameters:{name:string;kind:string}[]}[];
 rating_sources:{file:string;lines:number[];code:string}[];
 workbook_routines:{routine:string;edition:number;file:string;sheet:string;range:string;code:string}[];
 source_notice:string;notices?:string[];
}
