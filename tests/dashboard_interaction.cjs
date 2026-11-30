// Execute the actual dashboard controller in a minimal DOM harness.
// This covers state transitions, not browser rendering or native clipboard behavior.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function harness(){
 const source=fs.readFileSync(path.join(__dirname,'../automation/web/bootstrap.js'),'utf8');
 const markup=fs.readFileSync(path.join(__dirname,'../automation/web/index.html'),'utf8');
 const elements=new Map();
 const make=()=>({value:'',checked:false,hidden:false,disabled:false,files:[],dataset:{},textContent:'',style:{},
   classList:{toggle(){}},setAttribute(){},append(){},replaceChildren(){},querySelectorAll(){return [];},addEventListener(){},focus(){}});
 for(const m of markup.matchAll(/\bid="([^"]+)"/g))elements.set(m[1],make());
 elements.get('create').hidden=true;
 const buttons=['pause','resume','cancel','release'].map(control=>({...make(),dataset:{control}}));
 let confirmResult=false, requests=[];
 const sandbox={document:{getElementById:id=>elements.get(id),querySelectorAll:()=>buttons,createElement:make},
  location:{hash:'#token=test',pathname:'/'},history:{replaceState(){}},URLSearchParams,structuredClone,TextEncoder,
  window:{confirm:()=>confirmResult},fetch:(url)=>new Promise(resolve=>requests.push({url,resolve})),
  performance:{now:()=>0}};
 const hook=' fillProfile();updateManualFormat();controls();';
 assert.ok(source.includes(hook));
 const instrumented=source.replace(hook, " globalThis.ui={controls,renderState,loadReport,mayLeaveDraft,select,fillProfile,createIssue,chosenSuggestions,renderPatchSummary,renderPatchPage,patchBoundaries,invalidate,set(v){if('state' in v)state=v.state;if('profile' in v)profile=v.profile;if('selected' in v)selected=v.selected;if('connected' in v)connected=v.connected;if('draftEdited' in v)draftEdited=v.draftEdited;if('contextReview' in v)contextReview=v.contextReview;if('reviewed' in v)reviewed=v.reviewed;if('batchInfo' in v)batchInfo=v.batchInfo;if('stoppingJob' in v)stoppingJob=v.stoppingJob;}};return;");
 vm.runInNewContext(instrumented,sandbox);
 const id='a'.repeat(32);
 const state={session_id:id,state:'WAITING_FOR_PROVIDER',revision:1,iteration:2,last_accepted_commit:'b'.repeat(40),updated_at:new Date().toISOString(),consecutive_failures:0};
 const profile={digest:'x',profile:{execution:{max_iterations:10,provider_timeout_seconds:900}}};
 sandbox.ui.set({selected:id,state,profile,connected:true});
 elements.get('feedback-iteration').value='2';
 return {ui:sandbox.ui,elements,buttons,state,profile,id,requests,confirm(v){confirmResult=v;}};
}

test('paused and terminal sessions expose correct controls without throwing',()=>{
 const h=harness();
 h.ui.controls();
 assert.equal(h.elements.get('manual-workflow').hidden,false);
 h.ui.set({state:{...h.state,state:'PAUSED'}});
 h.ui.controls();
 assert.equal(h.elements.get('manual-workflow').hidden,true);
 assert.equal(h.buttons[1].textContent,'Resume');
 assert.equal(h.buttons[1].disabled,false);
 assert.equal(h.buttons[0].hidden,true);
 h.ui.set({state:{...h.state,state:'COMPLETED'}});
 h.ui.controls();
 assert.equal(h.elements.get('handoff-panel').hidden,false);
 assert.equal(h.buttons[3].disabled,false);
});

test('unsaved draft requires confirmation and reselecting current session is a no-op',async()=>{
 const h=harness();
 h.elements.get('create').hidden=false;h.ui.set({draftEdited:true});
 assert.equal(h.ui.mayLeaveDraft(),false);
 h.confirm(true);assert.equal(h.ui.mayLeaveDraft(),true);
 h.elements.get('create').hidden=true;
 await h.ui.select(h.id);
 assert.equal(h.requests.length,0);
});

test('late feedback cannot overwrite a different iteration selection',async()=>{
 const h=harness();
 const pending=h.ui.loadReport(h.id,2);
 assert.equal(h.requests.length,1);
 h.elements.get('feedback-iteration').value='1';
 h.elements.get('feedback-iteration').oninput();
 h.requests[0].resolve({ok:true,status:200,json:async()=>({session_id:h.id,iteration:2,verification_status:'pass'})});
 await pending;
 assert.equal(h.elements.get('copy-feedback').disabled,true);
 assert.match(h.elements.get('feedback-summary').textContent,/Select View report/);
 const current=h.ui.loadReport(h.id,1);
 h.requests[1].resolve({ok:true,status:200,json:async()=>({session_id:h.id,iteration:1,verification_status:'pass'})});
 await current;
 assert.equal(h.elements.get('copy-feedback').disabled,false);
 assert.match(h.elements.get('feedback-summary').textContent,/Iteration 1/);
});


test('task readiness requires complete fields and explicit supported policy',()=>{
 const h=harness();
 h.elements.get('create').hidden=false;
 h.ui.fillProfile();
 assert.match(h.ui.createIssue(),/project name/);
 h.elements.get('project-name').value='Fixture';
 h.elements.get('project-root').value='C:/fixture';
 assert.match(h.ui.createIssue(),/Describe the task/);
 h.elements.get('task').value='Fix import';
 h.elements.get('argv').value='invalid';
 assert.match(h.ui.createIssue(),/valid JSON/);
 h.elements.get('argv').value='["python","-m","pytest"]';
 assert.match(h.ui.createIssue(),/trusted-project/);
 h.elements.get('policy').value='trusted_project';
 h.elements.get('policy').onchange();
 assert.equal(h.ui.createIssue(),'');
 assert.equal(h.elements.get('start').disabled,true);
 h.elements.get('start-approval').checked=true;
 h.ui.controls();
 assert.equal(h.elements.get('start').disabled,false);
 h.elements.get('task').value='Updated task';
 h.elements.get('task').oninput();
 assert.equal(h.elements.get('start-approval').checked,false);
 assert.equal(h.elements.get('start').disabled,true);
});


test('suggestions remain local until selected paths are explicitly applied',()=>{
 const h=harness();
 h.ui.set({contextReview:{id:h.id,revision:1,profile_digest:'x',base_commit:h.state.last_accepted_commit,max_files:16,max_bytes:65536,files:[{path:'src/a.py',bytes:20,reasons:[]},{path:'src/b.py',bytes:30,reasons:[]}]}});
 h.ui.controls();
 assert.equal(h.elements.get('use-suggestions').disabled,true);
 h.elements.get('select-suggestions').onclick();
 assert.equal(h.ui.chosenSuggestions().length,2);
 assert.match(h.elements.get('suggestion-budget').textContent,/50 \//);
 assert.equal(h.elements.get('include').value,'');
 h.elements.get('deselect-suggestions').onclick();
 assert.equal(h.ui.chosenSuggestions().length,0);
 assert.equal(h.elements.get('use-suggestions').disabled,true);
});

test('patch review exposes declared files and full diff and invalidation revokes approval',()=>{
 const h=harness();
 const envelope={decision:'CONTINUE',expected_files:['src/a.py'],summary:'Fix parser'};
 h.ui.set({reviewed:{envelope}});
 h.ui.renderPatchSummary(envelope,new Uint8Array(12),'diff --git a/src/a.py b/src/a.py');
 assert.match(h.elements.get('patch-summary').textContent,/1 declared files/);
 assert.equal(h.elements.get('patch-details').open,true);
 assert.match(h.elements.get('patch-preview').textContent,/diff --git/);
 h.elements.get('submit-approval').checked=true;
 h.ui.invalidate();
 assert.equal(h.elements.get('patch-details').hidden,true);
 assert.equal(h.elements.get('submit-approval').checked,false);
 assert.equal(h.elements.get('submit-approval').disabled,true);
});


test('large patch preview is paged without losing content or splitting surrogate pairs',()=>{
 const h=harness();
 const envelope={decision:'CONTINUE',expected_files:['src/a.py'],summary:'Large patch'};
 const diff='diff --git a/src/a.py b/src/a.py\n'+('x'.repeat(65535)+'😀\n').repeat(3);
 h.ui.renderPatchSummary(envelope,new Uint8Array(200000),diff);
 const expected=JSON.stringify(envelope,null,2)+'\n\n'+diff;
 const offsets=h.ui.patchBoundaries(expected);
 assert.ok(offsets.length>2);
 const chunks=[];
 for(let i=0;i<offsets.length-1;i++){
  h.ui.renderPatchPage(i);
  const chunk=h.elements.get('patch-preview').textContent;
  assert.ok(chunk.length<=65536);
  assert.ok(!/[\uD800-\uDBFF]$/.test(chunk));
  chunks.push(chunk);
 }
 assert.equal(chunks.join(''),expected);
 assert.equal(h.elements.get('patch-next').disabled,true);
 h.ui.invalidate();
 assert.equal(h.elements.get('patch-pagination').hidden,true);
});

test('task validation work is not required for hidden creation form',()=>{
 const h=harness();
 h.elements.get('create').hidden=true;
 h.elements.get('argv').value='invalid';
 h.ui.controls();
 assert.equal(h.elements.get('start').disabled,true);
 assert.equal(h.elements.get('manual-workflow').hidden,false);
});


test('pending stop request cannot be re-enabled by a control refresh',()=>{
 const h=harness();
 const job={job_id:'job-1',session_id:h.id,stop_requested:false,finished_iterations:0,max_calls:3};
 h.ui.set({batchInfo:{enabled:true,active:job},stoppingJob:'job-1'});
 h.ui.controls();
 assert.equal(h.elements.get('global-stop').disabled,true);
 assert.equal(h.elements.get('batch-stop').disabled,true);
 assert.equal(h.elements.get('global-stop').textContent,'Requesting stop…');
 h.ui.set({stoppingJob:null});
 h.ui.controls();
 assert.equal(h.elements.get('global-stop').disabled,false);
 h.ui.set({batchInfo:{enabled:true,active:{...job,stop_requested:true}}});
 h.ui.controls();
 assert.equal(h.elements.get('global-stop').disabled,true);
});

test('disconnected workspace shows reconnect guidance and disables execution',()=>{
 const h=harness();
 h.ui.set({connected:false});
 h.ui.controls();
 assert.match(h.elements.get('next-action').textContent,/Reconnect/);
 assert.equal(h.elements.get('generate').disabled,true);
 assert.equal(h.elements.get('submit').disabled,true);
});
