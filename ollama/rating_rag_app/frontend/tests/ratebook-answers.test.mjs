import assert from 'node:assert/strict';
import {after, test} from 'node:test';
import React from 'react';
import {renderToStaticMarkup} from 'react-dom/server';
import {createServer} from 'vite';

const server = await createServer({configFile:false, appType:'custom', optimizeDeps:{noDiscovery:true},
  server:{middlewareMode:true, watch:null, hmr:false}});
after(() => server.close());
const {default:Answers, updateTurn} = await server.ssrLoadModule('/src/RatebookAnswers.tsx');

test('Markdown is formatted and raw HTML stays inert', () => {
  const markdown = [
    '### Exported expression', '**Rate** and \x60costdata.Basis\x60', '',
    '- Table reference', '- Source evidence', '', '1. First step', '',
    '\x60\x60\x60gosu', 'costdata.Basis = 2', '\x60\x60\x60', '',
    '<img src=x onerror=alert(1)><script>alert(1)</script>',
    '[bad](javascript:alert(1))'
  ].join('\n');
  const html = renderToStaticMarkup(React.createElement(Answers, {turns:[
    {id:'1', question:'What is the calculation?', answer:{kind:'routine_evidence',answer:markdown,citations:[]}}
  ],phase:'',onRetry:()=>{}}));
  assert.match(html, /<h3>Exported expression<\/h3>/);
  assert.match(html, /<strong>Rate<\/strong> and <code>costdata.Basis<\/code>/);
  assert.match(html, /<ul><li>Table reference<\/li><li>Source evidence<\/li><\/ul>/);
  assert.match(html, /<ol start="1"><li>First step<\/li><\/ol>/);
  assert.match(html, /<pre><code>costdata.Basis = 2<\/code><\/pre>/);
  assert.match(html, /&lt;img/);
  assert.doesNotMatch(html, /<img|<script|href=/);
});

test('each submitted question remains above its own answer and evidence', () => {
  const first = {id:'1', question:'First question'};
  const second = {id:'2', question:'Follow-up question'};
  const firstAnswer = {kind:'routine_evidence',answer:'First explanation',citations:[{path:'one.xml',location:'Step 3'}]};
  const secondAnswer = {kind:'routine_evidence',answer:'Second explanation',citations:[{path:'two.xml',location:'Step 4'}]};
  let turns = updateTurn([first, second], '1', {answer:firstAnswer});
  const pending = renderToStaticMarkup(React.createElement(Answers, {turns,activeId:'2',phase:'Checking evidence',onRetry:()=>{}}));
  assert.match(pending, /Follow-up question.*Checking evidence/);
  turns = updateTurn(turns, '2', {answer:secondAnswer});
  const completed = renderToStaticMarkup(React.createElement(Answers, {turns,phase:'',onRetry:()=>{}}));
  assert.match(completed, /First question.*First explanation.*one\.xml.*Follow-up question.*Second explanation.*two\.xml/);
  assert.equal(turns[0].answer, firstAnswer);
});

