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
   classList:{toggle(){}},setAttribute(){},append(){},replaceChildren(){},addEventListener(){},focus(){}});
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
 const instrumented=source.replace(hook, " globalThis.ui={controls,renderState,loadReport,mayLeaveDraft,select,fillProfile,createIssue,set(v){if('state' in v)state=v.state;if('profile' in v)profile=v.profile;if('selected' in v)selected=v.selected;if('connected' in v)connected=v.connected;if('draftEdited' in v)draftEdited=v.draftEdited;}};return;");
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
