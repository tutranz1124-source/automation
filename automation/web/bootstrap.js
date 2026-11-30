'use strict';
(() => {
 const $ = id => document.getElementById(id);
 const token = new URLSearchParams(location.hash.slice(1)).get('token');
 history.replaceState(null, '', location.pathname);
 const defaults = {
  schema_version:1, project:{name:'',root:'',allowed_paths:['src/','tests/']},
  workspace:{strategy:'git_worktree',require_clean_origin:true,auto_push:false,auto_merge:false},
  execution:{max_iterations:10,max_consecutive_failures:3,max_system_retries:3,provider_timeout_seconds:900,command_timeout_seconds:300,max_patch_bytes:1048576,max_log_bytes:262144,auto_rollback:true},
  verification:{mode:'blocked',commands:[{name:'test',argv:['python','-m','pytest','-p','no:cacheprovider'],required:true}]},
  security:{require_network_denial:true,redact_secrets:true,protected_paths:['.git','.env','.env.*','*.pem','*.key']},provider:{type:'manual_bridge'}
 };
 let batchInfo={enabled:false,active:null}, batchReview=null, mode="manual", stoppingJob=null;
 const sessionNames=new Map();
 let recentProfiles=[], contextReview=null, handoffReview=null, ideReview=null;
 const selectedSuggestions=new Set();
 let draftEdited=false, projectEdited=false, recentTicket=0, recentLoading=false, feedbackLoadedIteration=null, feedbackPendingIteration=null;
 let listKey="", feedbackTicket=0, lastPoll=0, profileJsonDirty=false, inspectedRevision=null, loadingProfile=null, profileLoadFailed=false, initialSelection=true, authExpired=false;
 let draft=structuredClone(defaults), selected=null, state=null, profile=null, reviewed=null, busy=false, generation=0, refreshing=false, connected=false;
 const terminal=new Set(['COMPLETED','FAILED','CANCELLED']);
 const active=new Set(['INITIALIZED','COLLECTING_CONTEXT','VALIDATING_PATCH','CHECKPOINT_CREATED','APPLYING','VERIFYING','ACCEPTING','ROLLING_BACK','REPORTING']);
 const idOk=id=>typeof id==='string'&&/^[0-9a-f]{32}$/.test(id);
 const lines=value=>value.split(/\r?\n/).map(x=>x.trim()).filter(Boolean);
 const message=text=>{$('message').textContent=text;};
 const pretty=value=>JSON.stringify(value,null,2);
 const setText=(id,value)=>{const el=$(id);const text=String(value);if(el.textContent!==text)el.textContent=text;};
 async function api(path,body,rawJson=false){
  if(!token||authExpired)throw Error('Open the private URL printed in the terminal.');
  const opts={headers:{Authorization:'Bearer '+token},cache:'no-store',credentials:'omit'};
  if(body!==undefined){opts.method='POST';opts.headers['Content-Type']='application/json';opts.body=rawJson?body:JSON.stringify(body);}
  const response=await fetch('/api'+path,opts);
  if(response.status===401){authExpired=true;connected=false;$('connection').textContent='Token expired; reopen launch URL';invalidate();invalidateBatch();inspectedRevision=null;$('recovery-approval').checked=false;$('start-approval').checked=false;$('prompt-output').value='';clearSuggestions();clearHandoff();clearIde();$('storage-output').textContent='No inventory loaded.';$('diagnostic-output').textContent='No diagnostics loaded.';$('manual-note').value='';$('batch-note').value='';feedbackTicket++;feedbackPendingIteration=null;resetFeedback();$('frozen-profile').textContent='';controls();}
  if(!response.ok){const data=await response.json().catch(()=>({}));throw Error(typeof data.detail==='string'?data.detail:'Request failed ('+response.status+')');}
  const value=await response.json();
  if(authExpired)throw Error('Token expired; reopen launch URL.');
  return value;
 }
 function controls(){
  const ready=connected&&!busy&&!batchInfo.active, waiting=state?.state==='WAITING_FOR_PROVIDER', paused=state?.state==='PAUSED';
  const currentBatch=batchInfo.active?.session_id===selected&&!!selected;
  $('workflow-settings').hidden=!(waiting&&profile);
  $('manual-workflow').hidden=!(waiting&&profile&&mode==='manual'&&!currentBatch);
  $('codex-workflow').hidden=!(currentBatch||(waiting&&profile&&mode==='codex'));
  $('feedback-panel').hidden=!(state&&state.iteration>0);
  setText('next-action',nextAction(waiting,paused,currentBatch));
  setText('context-count','· '+lines($('include').value).length+' selected');
  $('retry-session').hidden=!profileLoadFailed||!selected;
  $('retry-session').disabled=!connected||busy||loadingProfile!==null;
  updateWaitingHint();
  if(!$('create').hidden){
   const issue=createIssue();
   $('start').disabled=!ready||!!issue||!$('start-approval').checked;
   $('start-approval').disabled=!ready||!!issue;
   setText('start-hint',issue||(!$('start-approval').checked?'Confirm execution permission to continue.':'Ready to review the complete profile and start baseline verification.'));
   updateScopeSummary();
  }else{$('start').disabled=true;$('start-approval').disabled=true;}
  $('recent-profile').disabled=!ready||!recentProfiles.length;
  $('load-recent-profile').disabled=!ready||!recentProfiles.some(p=>p.session_id===$('recent-profile').value);
  $('refresh-recent-profiles').disabled=!ready||recentLoading;
  $('profile-edit-status').textContent=profileJsonDirty?'Unapplied JSON edits — Apply profile or explicitly discard them before starting.':'No unapplied JSON edits. Review visible fields and execution policy.';
  $('new-session').disabled=!ready;
  $('scan-storage').disabled=!ready;
  $('reuse-profile').disabled=!ready||!profile;
  $('mode-manual').disabled=!ready;
  $('mode-codex').disabled=!connected||busy||!!batchInfo.active||!batchInfo.enabled;
  $('global-stop').hidden=!batchInfo.active;
  const stopPending=!!batchInfo.active&&stoppingJob===batchInfo.active.job_id;
  $('global-stop').disabled=!connected||!batchInfo.active||batchInfo.active.stop_requested||stopPending;
  setText('global-stop',stopPending?'Requesting stop…':batchInfo.active?.stop_requested?'Stop requested':'Stop active batch');
  $('suggest-context').disabled=!ready||!waiting||!profile||waitExpired();
  updateSuggestionControls($('suggest-context').disabled);
  $('generate').disabled=!ready||!waiting||!profile||waitExpired()||mode!=='manual';
  $('preview-patch').disabled=!ready||!waiting||!profile||waitExpired()||mode!=='manual'||!$('envelope').files.length;
  $('clear-response').disabled=!ready||!waiting||!profile||mode!=='manual';
  $('submit-approval').disabled=!ready||!waiting||!profile||waitExpired()||mode!=='manual'||!reviewed;
  $('submit').disabled=$('submit-approval').disabled||!$('submit-approval').checked;
  $('feedback-iteration').disabled=!ready||!state||state.iteration<1;
  $('load-feedback').disabled=$('feedback-iteration').disabled;
  $('load-diagnostics').disabled=$('load-feedback').disabled;
  $('manual-note').disabled=!ready||!waiting||!profile;
  $('compact-prompt').disabled=$('manual-note').disabled;
  $('inspect').disabled=!ready||!state;
  const ideReady=ready&&!!profile&&!!state&&(terminal.has(state.state)||waiting||state.state==='PAUSED');
  $('inspect-ide').disabled=!ideReady;
  $('copy-worktree').disabled=!ideReady||!ideReview?.worktree_path;
  $('copy-origin').disabled=!ideReady||!ideReview?.origin_path;
  const exportable=!!state&&terminal.has(state.state)&&!!profile;
  $('handoff-panel').hidden=!exportable;
  $('preview-handoff').disabled=!ready||!exportable;
  $('download-handoff').disabled=!ready||!exportable||!handoffReview||!handoffReview.bytes;
  const recoverable=state?.state==='RECOVERY_REQUIRED';
  const inspected=recoverable&&inspectedRevision===state.revision;
  $('recovery-controls').hidden=!recoverable;
  $('recovery-approval').disabled=!ready||!inspected;
  $('reconcile').disabled=!ready||!inspected||!$('recovery-approval').checked;
  $('provider-attempts').disabled=!ready||!state;
  const enabled=ready&&waiting&&!!profile&&!waitExpired()&&batchInfo.enabled&&mode==='codex';
  $('batch-preview').disabled=!enabled;
  $('batch-run').disabled=!enabled||!batchReview||!$('batch-provider-approval').checked||!$('batch-trusted-approval').checked;
  $('batch-stop').disabled=!connected||!batchInfo.active||batchInfo.active.session_id!==selected||batchInfo.active.stop_requested||stopPending;
  setText('batch-stop',stopPending?'Requesting stop…':batchInfo.active?.stop_requested?'Stop requested':'Stop batch');
  for(const id of ['batch-calls','batch-note','batch-provider-approval','batch-trusted-approval'])$(id).disabled=!enabled;
  const job=batchInfo.active;
  $('batch-status').textContent=job?(job.session_id===selected?(job.stop_requested?'Stop requested':'Running')+' · '+job.finished_iterations+'/'+job.max_calls:'Another session is running'):batchInfo.enabled?'Available · experimental':'Disabled at server launch';
  document.querySelectorAll('[data-control]').forEach(btn=>{
   const action=btn.dataset.control;
   const available=!!state&&(action==='pause'?waiting:action==='resume'?(waiting||paused||active.has(state.state)):action==='cancel'?(waiting||paused):terminal.has(state.state));
   btn.hidden=!available;btn.disabled=!ready||!available;
   if(action==='resume')btn.textContent=paused?'Resume':waiting?'Check waiting state':'Check interrupted state';
  });
  for(const id of ['envelope','patch','include','manual-format'])$(id).disabled=!ready||!waiting||!profile;
  for(const id of ['project-name','project-root','task','scope','argv','policy','profile-json','apply-profile','sync-profile','profile-file','close-create'])$(id).disabled=!ready;
  $('patch').disabled=$('patch').disabled||$('manual-format').value==='bundle';
  $('copy-prompt').disabled=!ready||!waiting||waitExpired()||!$('prompt-output').value;
  updatePromptSize('prompt-output','prompt-size');updatePromptSize('batch-prompt','batch-prompt-size');
  $('copy-feedback').disabled=!ready||feedbackLoadedIteration===null||feedbackLoadedIteration!==Number($('feedback-iteration').value);
 }
 function nextAction(waiting,paused,currentBatch){
  if(authExpired)return 'Reopen the private launch URL';
  if(!connected)return 'Reconnect or refresh the local server';
  if(!state||!profile)return 'Load session details';
  if(currentBatch)return 'Automation running — monitor or stop the batch';
  if(state.state==='RECOVERY_REQUIRED')return 'Inspect recovery details';
  if(terminal.has(state.state))return 'Review and export accepted changes';
  if(paused)return 'Resume when ready';
  if(!waiting)return 'Wait for operation or check interrupted state';
  if(waitExpired())return 'Check expired waiting window';
  if(mode==='codex')return batchReview?'Review and authorize the batch':'Review the first Codex prompt';
  if(reviewed)return 'Review approval, then apply and verify';
  if($('envelope').files.length)return 'Review the imported response';
  if($('prompt-output').value)return 'Copy prompt or import response';
  return 'Select context if needed, then generate prompt';
 }
 function displayFeedback(value){
  feedbackLoadedIteration=value.iteration;
  $('feedback-output').textContent=pretty(value);
  const status=s=>String(s||'unknown').replaceAll('_',' ');
  $('feedback-summary').textContent='Iteration '+value.iteration+' · Apply: '+status(value.apply_status)+' · Verification: '+status(value.verification_status)+' · Rollback: '+status(value.rollback_status)+' · Next: '+status(value.next_action);
 }
 function resetFeedback(text='No report selected.'){
  feedbackLoadedIteration=null;
  $('feedback-output').textContent=text;$('feedback-summary').textContent=text;
 }
 const sizeCache=new Map();
 function updatePromptSize(input,output){
  const text=$(input).value;if(sizeCache.get(input)===text)return;
  sizeCache.set(input,text);
  if(!text){$(output).textContent='';return;}
  const bytes=new TextEncoder().encode(text).length;
  $(output).textContent=bytes.toLocaleString()+' UTF-8 bytes · '+text.length.toLocaleString()+' UTF-16 code units. Actual tokens depend on the provider tokenizer.';
 }
 function clearIde(){ideReview=null;$('ide-output').textContent='No verified folder loaded.';controls();}
 function clearHandoff(){handoffReview=null;$('handoff-output').textContent='No export reviewed.';controls();}
 function chosenSuggestions(){return contextReview?contextReview.files.filter(f=>selectedSuggestions.has(f.path)):[];}
 function updateSuggestionControls(disabled){
  const chosen=chosenSuggestions(),total=chosen.reduce((n,f)=>n+f.bytes,0);
  const count=contextReview?.files.length||0;
  $('use-suggestions').disabled=disabled||!chosen.length||chosen.length>contextReview.max_files||total>contextReview.max_bytes;
  $('select-suggestions').disabled=disabled||!count||chosen.length===count;
  $('deselect-suggestions').disabled=disabled||!chosen.length;
  $('suggestion-budget').textContent=contextReview?chosen.length+' / '+contextReview.max_files+' files · '+total.toLocaleString()+' / '+contextReview.max_bytes.toLocaleString()+' source bytes':'';
  for(const input of $('suggestion-list').querySelectorAll('input[type=checkbox]')){input.disabled=disabled;input.checked=selectedSuggestions.has(input.value);}
 }
 function renderSuggestions(){
  const list=$('suggestion-list');list.replaceChildren();
  for(const file of contextReview.files){
   const label=document.createElement('label');label.className='suggestion-row';
   const input=document.createElement('input');input.type='checkbox';input.value=file.path;input.checked=selectedSuggestions.has(file.path);
   const body=document.createElement('span');const name=document.createElement('strong');name.textContent=file.path;
   const reason=document.createElement('small');reason.textContent=file.bytes.toLocaleString()+' bytes · '+file.reasons.join('; ');body.append(name,reason);label.append(input,body);list.append(label);
   input.onchange=()=>{if(input.disabled||!contextReview)return;if(input.checked)selectedSuggestions.add(file.path);else selectedSuggestions.delete(file.path);controls();};
  }
  if(!contextReview.files.length)list.textContent='No matching files. Enter source paths manually.';
  controls();
 }
 function clearSuggestions(){contextReview=null;selectedSuggestions.clear();$('context-suggestions').hidden=true;$('suggestion-list').replaceChildren();$('suggestion-budget').textContent='';$('context-hint').textContent='Suggestions use committed file metadata only. Review before adding files to a prompt.';controls();}
 const PATCH_PAGE_UNITS=65536;
 let patchView=null;
 function clearPatchPages(){patchView=null;$('patch-pagination').hidden=true;$('patch-page').textContent='';$('patch-prev').disabled=true;$('patch-next').disabled=true;}
 function patchBoundaries(text){
  const offsets=[0];let start=0;
  while(start<text.length){
   let end=Math.min(text.length,start+PATCH_PAGE_UNITS);
   if(end<text.length){
    // Prefer a nearby line break; retain exact content even for very long lines.
    const newline=text.lastIndexOf('\n',end-1);
    if(newline>=start+PATCH_PAGE_UNITS/2)end=newline+1;
    else if(text.charCodeAt(end-1)>=0xD800&&text.charCodeAt(end-1)<=0xDBFF&&text.charCodeAt(end)>=0xDC00&&text.charCodeAt(end)<=0xDFFF)end--;
   }
   offsets.push(end);start=end;
  }
  return offsets;
 }
 function renderPatchPage(index){
  if(!patchView||!Number.isInteger(index)||index<0||index>=patchView.offsets.length-1)return;
  patchView.index=index;const {text,offsets}=patchView;
  $('patch-preview').textContent=text.slice(offsets[index],offsets[index+1]);$('patch-preview').scrollTop=0;
  const pages=offsets.length-1;$('patch-pagination').hidden=pages<=1;
  setText('patch-page','Page '+(index+1)+' of '+pages+' · Full text available across pages');
  $('patch-prev').disabled=index===0;$('patch-next').disabled=index===pages-1;
 }
 function invalidate(){reviewed=null;clearPatchPages();$('submit-approval').checked=false;$('patch-preview').textContent='No response reviewed.';$('patch-summary').textContent='No response reviewed.';$('patch-details').open=false;$('patch-details').hidden=true;$('patch-files').replaceChildren();$('patch-files').hidden=true;controls();}
 function renderPatchSummary(envelope,bytes,preview){
  const size=bytes?.length||0;
  $('patch-summary').textContent=envelope.decision+' · '+envelope.expected_files.length+' declared files · '+size.toLocaleString()+' patch bytes. '+envelope.summary+' '+(bytes?'Final validation and verification occur when applied.':'No patch: local verification only.');
  const files=$('patch-files');files.replaceChildren();files.hidden=!envelope.expected_files.length;
  if(envelope.expected_files.length){const label=document.createElement('strong');label.textContent='Declared changed files';files.append(label);const list=document.createElement('ul');for(const path of envelope.expected_files){const row=document.createElement('li');row.textContent=path;list.append(row);}files.append(list);}
  const text=pretty(envelope)+'\n\n'+(preview||'No patch: run local verification only.');
  patchView={text,offsets:patchBoundaries(text),index:0};renderPatchPage(0);$('patch-details').hidden=false;$('patch-details').open=true;
 }
 function invalidateBatch(){
  batchReview=null;$('batch-prompt').value='';$('batch-provider-approval').checked=false;$('batch-trusted-approval').checked=false;controls();
 }
 function showMode(next){
  mode=next;
  // Visibility is derived in controls() from the mode and session state.
  $('mode-manual').setAttribute('aria-pressed',String(mode==='manual'));$('mode-codex').setAttribute('aria-pressed',String(mode==='codex'));
  $('mode-hint').textContent=mode==='manual'?'Prepare a prompt and import a reviewed response manually.':'Review the first prompt and approve a bounded Codex batch.';
  invalidate();invalidateBatch();$('prompt-output').value='';controls();
 }
 function clearContext(){
  feedbackTicket++;feedbackPendingIteration=null;clearIde();$('ide-panel').open=false;clearHandoff();$('manual-note').value='';$('diagnostic-output').textContent='No diagnostics loaded.';$('diagnostic-details').open=false;clearSuggestions();inspectedRevision=null;$('recovery-approval').checked=false;showMode('manual');
  $('batch-note').value='';$('batch-calls').value='1';invalidateBatch();
  invalidate();$('manual-format').value='separate';updateManualFormat();$('include').value='';$('prompt-output').value='';
  resetFeedback();$('feedback-raw').open=false;$('context-settings').open=false;$('prompt-options').open=false;$('events').replaceChildren();$('inspect-note').textContent='';$('attempt-output').textContent='No attempts loaded.';
 }
 function createIssue(){
  if(profileJsonDirty)return 'Apply or discard the pending profile JSON edits.';
  if(!$('project-name').value.trim())return 'Enter a project name.';
  if(!$('project-root').value.trim())return 'Enter the local repository path.';
  if(!$('task').value.trim())return 'Describe the task and expected result.';
  const scope=lines($('scope').value);
  if(!scope.length||scope.length>256||scope.some(p=>p.length>1024))return 'Enter 1–256 allowed paths, each within 1024 characters.';
  try{const argv=JSON.parse($('argv').value);if(!Array.isArray(argv)||!argv.length||argv.length>128||argv.some(x=>typeof x!=='string'||!x.length||x.length>4096||x.includes('\0'))||!argv[0].trim())throw Error();}
  catch(e){return 'Enter a valid JSON array of command arguments in Scope and verification.';}
  if($('policy').value!=='trusted_project'||draft.security.require_network_denial!==false)return 'Choose trusted-project execution explicitly. No sandbox is available.';
  return '';
 }
 function updateScopeSummary(){
  const count=lines($('scope').value).length, commands=draft.verification.commands;
  setText('scope-summary',count+' allowed paths · '+commands.length+' verification commands · '+draft.execution.max_iterations+' max iterations');
  if(!$('all-commands').open||!$('scope-settings').open)return;
  let first;try{first=JSON.parse($('argv').value);}catch(e){first=null;}
  const preview=commands.map((command,index)=>({name:command.name,required:command.required,argv:index===0?first:command.argv}));
  setText('command-summary',pretty(preview));
 }
 function fillProfile(){
  $('project-name').value=draft.project.name;$('project-root').value=draft.project.root;
  $('scope').value=draft.project.allowed_paths.join('\n');$('argv').value=JSON.stringify(draft.verification.commands[0].argv);
  $('policy').value=draft.verification.mode;$('profile-json').value=pretty(draft);profileJsonDirty=false;$('start-approval').checked=false;controls();
 }
 function collect(){
  const value=structuredClone(draft);
  value.project.name=$('project-name').value.trim();value.project.root=$('project-root').value.trim();value.project.allowed_paths=lines($('scope').value);
  value.verification.commands[0].argv=JSON.parse($('argv').value);
  if(!value.project.name||!value.project.root||!value.project.allowed_paths.length||!Array.isArray(value.verification.commands[0].argv)||!value.verification.commands[0].argv.length||value.verification.commands[0].argv.some(x=>typeof x!=='string'))throw Error('Complete project, scope and command fields.');
  return value;
 }
 async function applyProfile(raw){
  // Validate the original bytes before changing the existing form or draft.
  const result=await api('/profile/validate',raw,true);
  draft=structuredClone(result.profile);fillProfile();draftEdited=true;projectEdited=true;
 }
 function mayLeaveDraft(){
  return $('create').hidden||!draftEdited||window.confirm('Discard this unsaved task and project settings?');
 }
 function showCreate(source=null){
  if(busy||!connected||batchInfo.active||!mayLeaveDraft())return;
  draft=structuredClone(source||defaults);
  // Reuse settings, never the previous task or authorization.
  draft.verification.mode='blocked';draft.security.require_network_denial=true;
  generation++;selected=null;state=null;profile=null;loadingProfile=null;profileLoadFailed=false;clearContext();fillProfile();$('task').value='';draftEdited=false;projectEdited=!!source;
  $('create-hint').textContent=source?'Profile copied from this session. Review scope and commands, then explicitly select execution policy.':'Use a disposable, clean Git repository for initial testing.';
  recentProfiles=[];recentLoading=false;recentTicket++;renderRecentProfiles();
  $('scope-settings').open=!source;$('advanced-profile').open=false;
  $('create').hidden=false;$('detail').hidden=true;$('empty').hidden=true;renderList(lastRows);controls();$('task').focus();
  loadRecentProfiles();
 }
 function renderRecentProfiles(){
  const select=$('recent-profile'),previous=select.value;select.replaceChildren();
  const first=document.createElement('option');first.value='';first.textContent='Choose a previous project';select.append(first);
  for(const entry of recentProfiles){
   const option=document.createElement('option');option.value=entry.session_id;option.textContent=entry.name+' — '+entry.root;select.append(option);
  }
  select.value=recentProfiles.some(p=>p.session_id===previous)?previous:'';
  controls();
 }
 async function loadRecentProfiles(){
  if(recentLoading||$('create').hidden)return;
  const g=generation,ticket=++recentTicket;recentLoading=true;controls();
  try{
   const rows=await api('/profiles/recent');
   if(g!==generation||ticket!==recentTicket||$('create').hidden)return;
   recentProfiles=rows.filter(p=>idOk(p.session_id));renderRecentProfiles();
   $('recent-profile-hint').textContent=recentProfiles.length?'Latest settings from up to 20 projects in the last 100 sessions. Task text is not copied.':'No previous projects yet. Enter settings below.';
  }catch(e){if(g===generation&&ticket===recentTicket&&!$('create').hidden)$('recent-profile-hint').textContent='Recent projects unavailable. You can enter settings manually or refresh.';}
  finally{if(ticket===recentTicket){recentLoading=false;controls();}}
 }
 let lastRows=[];
 function renderList(rows){
  lastRows=rows;const parent=$('sessions'),query=$('session-search').value.trim().toLowerCase();
  const visible=rows.filter(row=>[sessionNames.get(row.session_id)||'',row.session_id,row.state].some(v=>v.toLowerCase().includes(query)));
  const key=JSON.stringify([selected,busy,connected,authExpired,query,visible.map(r=>[r.session_id,r.state,r.iteration,sessionNames.get(r.session_id)])]);
  if(key===listKey)return;listKey=key;
  const focused=document.activeElement?.dataset?.sessionId,scroll=parent.scrollTop;
  let restore=null;parent.replaceChildren();
  for(const row of visible){if(!idOk(row.session_id))continue;const button=document.createElement('button');button.type='button';button.dataset.sessionId=row.session_id;button.classList.toggle('selected',row.session_id===selected);button.setAttribute('aria-current',row.session_id===selected?'true':'false');button.disabled=busy||!connected||authExpired;
   if(row.session_id===focused&&!button.disabled)restore=button;
   button.textContent=sessionNames.get(row.session_id)||'Session '+row.session_id.slice(0,8);const small=document.createElement('small');small.textContent=row.session_id.slice(0,8)+' · '+row.state.replaceAll('_',' ')+' · '+row.iteration;button.append(small);button.onclick=()=>select(row.session_id);parent.append(button);}
  if(!visible.length){const p=document.createElement('p');p.className='muted';p.textContent=rows.length?'No matching sessions.':'No sessions yet.';parent.append(p);}
  if(restore)restore.focus({preventScroll:true});
  parent.scrollTop=scroll;
 }
 function waitRemaining(){
  if(state?.state!=='WAITING_FOR_PROVIDER'||!profile)return null;
  const deadline=Date.parse(state.updated_at)+profile.profile.execution.provider_timeout_seconds*1000;
  return Number.isFinite(deadline)?Math.max(0,Math.ceil((deadline-Date.now())/1000)):null;
 }
 function waitExpired(){return waitRemaining()===0;}
 function updateWaitingHint(){
  const remaining=waitRemaining();
  $('waiting-hint').hidden=remaining===null&&state?.state!=='PAUSED';
  setText('waiting-hint',state?.state==='PAUSED'?'Paused: resume when you are ready.':remaining===null?'':remaining===0?'Provider waiting window elapsed. Refresh or use Resume to let the engine determine the session outcome.':`Provider waiting window: ${Math.floor(remaining/60)}m ${remaining%60}s. Pause before leaving this task; closing the tab does not pause it.`);
 }
 function renderState(value){
  const prior=state;state=value;if(prior&&(prior.revision!==value.revision)){clearIde();clearHandoff();$('manual-note').value='';$('batch-note').value='';$('diagnostic-output').textContent='No diagnostics loaded.';clearSuggestions();inspectedRevision=null;$('recovery-approval').checked=false;invalidate();invalidateBatch();$('prompt-output').value='';}
  $('state').textContent=value.state.replaceAll('_',' ');$('state').dataset.tone=['FAILED','RECOVERY_REQUIRED','CANCELLED'].includes(value.state)?'warn':'normal';
  $('iteration').textContent=value.iteration+(profile?' / '+profile.profile.execution.max_iterations:'');$('failures').textContent=value.consecutive_failures;
  $('checkpoint').textContent=value.last_accepted_commit.slice(0,9);$('checkpoint').title=value.last_accepted_commit;
  $('progress').max=profile?.profile.execution.max_iterations||Math.max(1,value.iteration);$('progress').value=value.iteration;
  $('state-help').textContent=value.stop_reason|| (active.has(value.state)?'Operation may be running. Closing this tab does not cancel it.':value.state==='WAITING_FOR_PROVIDER'?'Ready for the next provider response.':value.state==='PAUSED'?'Resume to reopen the provider waiting window.':value.state==='RECOVERY_REQUIRED'?'Inspect locally; do not reset or remove locks blindly.':'Review the accepted checkpoint before release.');
  const newIteration=!prior||prior.iteration!==value.iteration;
  $('feedback-iteration').max=Math.max(1,value.iteration);
  if(newIteration){feedbackTicket++;feedbackPendingIteration=null;resetFeedback();$('feedback-iteration').value=Math.max(1,value.iteration);if(prior)clearResponse();}
  if(value.state==='RECOVERY_REQUIRED')$('activity-details').open=true;
  if(newIteration||prior.state!==value.state){if(value.iteration>0&&feedbackLoadedIteration===null&&feedbackPendingIteration===null&&Number($('feedback-iteration').value)===value.iteration&&(terminal.has(value.state)||value.state==='WAITING_FOR_PROVIDER'||value.state==='PAUSED'))loadLatest(value);}
  controls();
 }
 async function loadReport(id,i){
  const ticket=++feedbackTicket;feedbackPendingIteration=i;resetFeedback('Loading report…');controls();
  const current=()=>ticket===feedbackTicket&&selected===id&&Number($('feedback-iteration').value)===i&&!authExpired;
  try{
   const result=await api('/sessions/'+id+'/feedback/'+i);
   if(current()){
    if(result.session_id!==id||result.iteration!==i)throw Error('Report identity mismatch.');
    displayFeedback(result);
   }
  }catch(e){if(current())resetFeedback('Report unavailable. Select View report to retry.');}
  finally{if(ticket===feedbackTicket)feedbackPendingIteration=null;controls();}
 }
 async function loadLatest(value){return loadReport(value.session_id,value.iteration);}
 async function select(id){
  if(busy||!idOk(id)||!connected||authExpired)return;
  if(id===selected&&profile&&!profileLoadFailed)return;
  if(!mayLeaveDraft())return;
  draftEdited=false;profileLoadFailed=false;
  const g=++generation;loadingProfile=g;selected=id;state=null;profile=null;clearContext();$('create').hidden=true;$('empty').hidden=true;$('detail').hidden=false;$('session-title').textContent='Session '+id.slice(0,8);$('session-task').textContent='Loading…';$('frozen-profile').textContent='';$('state').textContent='Loading';$('state').dataset.tone='normal';for(const field of ['iteration','failures','checkpoint'])$(field).textContent='—';$('checkpoint').title='';$('progress').max=1;$('progress').value=0;$('state-help').textContent='Loading session state…';renderList(lastRows);controls();
  try{const [s,p]=await Promise.all([api('/sessions/'+id),api('/sessions/'+id+'/profile')]);if(g!==generation)return;profile=p;sessionNames.set(id,p.profile.project.name);renderList(lastRows);$('session-title').textContent=p.profile.project.name;$('session-task').textContent=p.task||'';$('frozen-profile').textContent=pretty(p.profile);renderState(state&&state.revision>s.revision?state:s);}
  catch(e){if(g===generation){profileLoadFailed=true;$('session-task').textContent='Session profile could not be loaded.';message(e.message);}}
  finally{if(loadingProfile===g)loadingProfile=null;controls();}
 }
 async function refresh(force=true){
  const fast=busy||!!batchInfo.active||active.has(state?.state);
  const interval=document.hidden?15000:fast?2000:6000;
  if(authExpired||refreshing||(!force&&performance.now()-lastPoll<interval))return;
  refreshing=true;lastPoll=performance.now();const g=generation;
  try{const [rows,info]=await Promise.all([api('/sessions'),api('/automation')]);if(authExpired)return;batchInfo=info;connected=true;$('connection').textContent='Local · connected';renderList(rows);
   if(initialSelection){initialSelection=false;if(g===generation&&!selected&&$('create').hidden){const candidate=rows.find(row=>row.session_id===info.active?.session_id)||rows.find(row=>!terminal.has(row.state))||rows[0];if(candidate&&idOk(candidate.session_id))await select(candidate.session_id);}}
   if(selected&&g===generation){const id=selected;const value=rows.find(row=>row.session_id===id)||await api('/sessions/'+id);if(g===generation&&selected===id&&(!state||value.revision>state.revision))renderState(value);}
  }catch(e){$('connection').textContent=authExpired?'Token expired; reopen launch URL':'Connection unavailable';connected=false;message(e.message);}finally{refreshing=false;renderList(lastRows);controls();}
 }
 async function action(fn){
  if(busy||!connected||batchInfo.active)return;busy=true;controls();renderList(lastRows);message('Working locally…');
  try{const outcome=await fn();message(typeof outcome==='string'?outcome:'Operation finished. Review current session state.');}
  catch(e){message(e.message+' — inspect the session before retrying.');}
  finally{busy=false;controls();renderList(lastRows);await refresh();}
 }
 function clearResponse(){ $('envelope').value='';$('patch').value='';invalidate(); }
 function updateManualFormat(){
  const bundle=$('manual-format').value==='bundle';
  $('separate-patch').hidden=bundle;$('response-label').textContent=bundle?'Response bundle JSON':'Response envelope JSON';
  $('response-hint').textContent=bundle?'Select one JSON file containing envelope and patch.':'Select the JSON envelope and matching patch file.';
  clearResponse();$('prompt-output').value='';controls();
 }
 $('scan-storage').onclick=()=>action(async()=>{
  $('storage-output').textContent='Scanning local runtime…';
  try{
   const result=await api('/storage');
   const size=bytes=>bytes===null?'Unavailable':bytes.toLocaleString()+' bytes';
   const rows=Object.entries(result.categories).map(([name,value])=>name+': '+size(value.bytes)+' · '+value.files+' files');
   $('storage-output').textContent=[result.complete?'Inventory complete':'Partial inventory — limits or skipped entries',...rows,'Total logical size: '+size(result.total_bytes),'Volume free: '+size(result.volume_free_bytes),'Entries inspected: '+result.entries_inspected,'Skipped entries: '+result.skipped_entries,result.measurement,result.cleanup_policy].join('\n');
   return 'Storage inventory ready. No files removed.';
  }catch(e){$('storage-output').textContent='No inventory loaded.';throw e;}
 });
 $('new-session').onclick=()=>showCreate();$('reuse-profile').onclick=()=>{if(profile)showCreate(profile.profile);};
 $('recent-profile').onchange=controls;
 $('refresh-recent-profiles').onclick=loadRecentProfiles;
 $('load-recent-profile').onclick=()=>action(async()=>{
  const entry=recentProfiles.find(p=>p.session_id===$('recent-profile').value);
  if(!entry)throw Error('Choose a recent project first.');
  if(projectEdited&&!window.confirm('Replace the current profile settings? Your task text will be preserved. Execution must be approved again.'))return 'Profile unchanged.';
  const result=await api('/profiles/recent/'+entry.session_id);
  if(result.source_digest!==entry.digest)throw Error('Saved settings changed; refresh recent projects.');
  const safe=structuredClone(result.profile);
  safe.verification.mode='blocked';safe.security.require_network_denial=true;
  draft=safe;fillProfile();draftEdited=true;projectEdited=true;$('scope-settings').open=false;
  return 'Project settings loaded. Review commands and scope, then select execution policy.';
 });
 $('session-search').oninput=()=>renderList(lastRows);
 $('mode-manual').onclick=()=>showMode('manual');$('mode-codex').onclick=()=>{if(batchInfo.enabled)showMode('codex');};$('close-create').onclick=()=>{if(!mayLeaveDraft())return;generation++;draftEdited=false;$('create').hidden=true;$('empty').hidden=false;};
 $('refresh').onclick=()=>refresh();
 $('retry-session').onclick=()=>{if(selected&&!busy)select(selected);};
 $('start-approval').onchange=controls;$('submit-approval').onchange=controls;
 $('policy').onchange=()=>{draftEdited=true;projectEdited=true;const mode=$('policy').value;draft.verification.mode=mode;draft.security.require_network_denial=mode!=='trusted_project';
  if(!profileJsonDirty){try{draft=collect();}catch(e){/* Keep incomplete visible fields; do not require a full form here. */}$('profile-json').value=pretty(draft);}
  $('start-approval').checked=false;controls();};
 for(const id of ['project-name','project-root','scope','argv','task'])$(id).oninput=()=>{draftEdited=true;if(id!=='task')projectEdited=true;$('start-approval').checked=false;controls();};
 $('profile-json').oninput=()=>{draftEdited=true;projectEdited=true;profileJsonDirty=true;$('start-approval').checked=false;controls();};
 $('sync-profile').onclick=()=>{try{if(profileJsonDirty&&!window.confirm('Discard unapplied JSON edits and use the visible fields?'))return;draft=collect();$('profile-json').value=pretty(draft);profileJsonDirty=false;$('start-approval').checked=false;controls();}catch(e){message(e.message);}};
 $('apply-profile').onclick=()=>action(async()=>{await applyProfile($('profile-json').value);});
 $('profile-file').onchange=()=>action(async()=>{try{const file=$('profile-file').files[0];if(!file||file.size>131072)throw Error('Select a JSON profile within 128 KiB.');if(profileJsonDirty&&!window.confirm('Replace unapplied JSON edits with the imported profile?'))return;await applyProfile(await file.arrayBuffer());}finally{$('profile-file').value='';}});
 $('start').onclick=()=>action(async()=>{
  const issue=createIssue();if(issue)throw Error(issue);
  const p=collect(),task=$('task').value.trim();if(!task||!$('start-approval').checked)throw Error('Task and approval required.');
  if(p.verification.mode!=='trusted_project'||p.security.require_network_denial!==false)throw Error('Choose a supported trusted-project policy explicitly.');
  if(!window.confirm('Authorize execution with your OS permissions? No sandbox.\n\n'+pretty(p)))throw Error('Start cancelled.');
  const s=await api('/sessions',{profile:p,task,approve_trusted:true});$('create').hidden=true;busy=false;await select(s.session_id);busy=true;
  return s.state==='FAILED'?'Baseline verification failed. Inspect the session before starting another task.':s.state==='WAITING_FOR_PROVIDER'?'Baseline passed. Prepare the first prompt.':'Session created. Review its state before continuing.';
 });
 $('suggest-context').onclick=()=>action(async()=>{
  clearSuggestions();const id=selected,revision=state.revision;
  const result=await api('/sessions/'+id+'/context/suggest',{});
  if(id!==selected||revision!==state.revision||result.revision!==revision||result.profile_digest!==profile.digest||result.base_commit!==state.last_accepted_commit)throw Error('Session changed; suggest again.');
  contextReview={...result,id};
  selectedSuggestions.clear();for(const file of result.files)selectedSuggestions.add(file.path);
  renderSuggestions();
  $('context-suggestions').hidden=false;
  $('context-hint').textContent=result.files.length+' files · '+result.total_bytes+' / '+result.max_bytes+' source bytes. Filename-based suggestions; text validity is checked during prompt generation.';
  return 'Review suggested paths before using them.';
 });
 $('select-suggestions').onclick=()=>{if($('select-suggestions').disabled||!contextReview)return;for(const file of contextReview.files)selectedSuggestions.add(file.path);controls();};
 $('deselect-suggestions').onclick=()=>{if($('deselect-suggestions').disabled)return;selectedSuggestions.clear();controls();};
 $('use-suggestions').onclick=()=>{
  const r=contextReview;if($('use-suggestions').disabled||!r||!state||r.id!==selected||r.revision!==state.revision||r.profile_digest!==profile?.digest||r.base_commit!==state.last_accepted_commit)return;
  const chosen=chosenSuggestions();if(!chosen.length||chosen.length>r.max_files||chosen.reduce((n,f)=>n+f.bytes,0)>r.max_bytes)return;
  if($('include').value.trim()&&!window.confirm('Replace the current source selection with these suggestions?'))return;
  $('include').value=chosen.map(f=>f.path).join('\n');$('include').dispatchEvent(new Event('input'));message('Suggested files selected locally. Generate and review the prompt before sharing.');
 };
 $('generate').onclick=()=>action(async()=>{$('prompt-output').value='';controls();const id=selected,revision=state.revision;const response=await api('/sessions/'+id+'/prompt',{include:lines($('include').value),bundle:$('manual-format').value==='bundle',diagnostic_note:$('manual-note').value,compact:$('compact-prompt').checked});if(id!==selected||revision!==state.revision||response.revision!==revision||response.profile_digest!==profile.digest)throw Error('Session changed; generate again.');$('prompt-output').value=response.prompt;return 'Prompt ready. Review and copy it, then import the response.';});
 for(const id of ['include','manual-note','compact-prompt'])$(id).addEventListener('input',()=>{$('prompt-output').value='';controls();});
 async function copy(text){if(authExpired)throw Error('Reopen the private launch URL.');if(!text||text==='No report selected.')throw Error('Generate or load content first.');await navigator.clipboard.writeText(text);message('Copied locally. Review before sharing.');}
 $('copy-prompt').onclick=()=>{if(!$('copy-prompt').disabled)copy($('prompt-output').value).catch(e=>message(e.message));};
 $('copy-feedback').onclick=()=>{if(!$('copy-feedback').disabled)copy($('feedback-output').textContent).catch(e=>message(e.message));};
 $('all-commands').ontoggle=()=>{if(!$('create').hidden)updateScopeSummary();};
 $('scope-settings').ontoggle=()=>{if(!$('create').hidden)updateScopeSummary();};
 function turnPatchPage(delta){
  const id=delta<0?'patch-prev':'patch-next';if(!patchView||$(id).disabled)return;
  renderPatchPage(patchView.index+delta);
  if($(id).disabled)$('patch-preview').focus({preventScroll:true});
 }
 $('patch-prev').onclick=()=>turnPatchPage(-1);
 $('patch-next').onclick=()=>turnPatchPage(1);
 $('manual-format').onchange=updateManualFormat;$('clear-response').onclick=clearResponse;
 $('envelope').onchange=invalidate;$('patch').onchange=invalidate;
 $('preview-patch').onclick=()=>action(async()=>{
  invalidate();const revision=state.revision,session=selected,bundle=$('manual-format').value==='bundle';
  const jsonFile=$('envelope').files[0],file=$('patch').files[0];
  if(!jsonFile||jsonFile.size>(bundle?24*1024*1024:256*1024))throw Error('Select a JSON response within the size limit.');
  const result=await api('/sessions/'+session+'/response/preview?bundle='+bundle,await jsonFile.arrayBuffer(),true);
  const envelope=result.envelope;
  let bytes=null,preview='';
  if(bundle){
   if(file)throw Error('Clear the separate patch file when using a bundle.');
   if(result.patch!==null){preview=result.patch;bytes=new TextEncoder().encode(preview);}
  }else if(envelope.artifact_type==='none'){
   if(file)throw Error('Clear the patch file for a no-patch DONE response.');
  }else{
   if(!file||file.name!==envelope.artifact_reference||!file.size||file.size>profile.profile.execution.max_patch_bytes)throw Error('Select the matching nonempty patch within the profile size limit.');
   bytes=new Uint8Array(await file.arrayBuffer());preview=new TextDecoder('utf-8',{fatal:true,ignoreBOM:true}).decode(bytes);
  }
  if(bytes&&(bytes.length>profile.profile.execution.max_patch_bytes||!preview.startsWith('diff --git ')||preview.includes('\r')||preview.includes('\0')||!preview.endsWith('\n')))throw Error('Patch must be a Git-style UTF-8 LF diff within the size limit.');
  if(selected!==session||state.revision!==revision||result.revision!==revision||result.profile_digest!==profile.digest||state.state!=='WAITING_FOR_PROVIDER')throw Error('Session changed during review; review again.');
  reviewed={envelope,bytes,session,digest:profile.digest,revision};
  renderPatchSummary(envelope,bytes,preview);return 'Response loaded. Review the full diff and authorize verification before applying.';
 });
 function base64(bytes){if(bytes===null)return null;let value='';for(let i=0;i<bytes.length;i+=8192)value+=String.fromCharCode(...bytes.subarray(i,i+8192));return btoa(value);}
 function submissionMessage(result){
  const r=result.feedback,s=result.state.state;
  if(r.rollback_status==='pass')return 'Verification did not pass. Candidate rolled back to the accepted checkpoint. Review feedback.';
  if(r.apply_status==='fail')return 'Patch rejected. Review feedback and correct the response before continuing.';
  if(r.verification_status==='blocked'||s==='RECOVERY_REQUIRED')return 'Verification blocked or recovery required. Inspect the current session.';
  if(r.verification_status==='pass')return s==='COMPLETED'?'Verification passed. Task completed. Review the accepted checkpoint.':'Verification passed. Review the checkpoint and next action.';
  return 'Response processed. Review feedback and session state.';
 }
 $('submit').onclick=()=>action(async()=>{
  if(!reviewed||reviewed.session!==selected||reviewed.revision!==state.revision||reviewed.digest!==profile.digest||!$('submit-approval').checked)throw Error('Review the current response and approval again.');
  const r=reviewed;invalidate();const result=await api('/sessions/'+selected+'/submit',{envelope:r.envelope,patch_base64:base64(r.bytes),approve_trusted:true,approved_profile_digest:r.digest,expected_revision:r.revision});if(!state||result.state.revision>=state.revision){renderState(result.state);feedbackTicket++;feedbackPendingIteration=null;$('feedback-iteration').value=result.feedback.iteration;displayFeedback(result.feedback);}$('envelope').value='';$('patch').value='';return submissionMessage(result);
 });
 $('feedback-iteration').oninput=()=>{feedbackTicket++;feedbackPendingIteration=null;resetFeedback('Select View report to load this iteration.');$('diagnostic-output').textContent='No diagnostics loaded.';controls();};
 $('load-diagnostics').onclick=()=>action(async()=>{
  const i=Number($('feedback-iteration').value),id=selected,revision=state.revision;
  if(!Number.isInteger(i)||i<1||i>state.iteration)throw Error('Invalid iteration.');
  $('diagnostic-output').textContent='Loading local diagnostics…';
  try{
   const result=await api('/sessions/'+id+'/diagnostics/'+i);
   if(id!==selected||revision!==state.revision||result.revision!==revision||result.iteration!==i||Number($('feedback-iteration').value)!==i)throw Error('Session or iteration changed; inspect again.');
   $('diagnostic-output').textContent=pretty(result);
   return 'Local diagnostics loaded. Review privately; write only safe details into the diagnostic note.';
  }catch(e){$('diagnostic-output').textContent='No diagnostics loaded.';throw e;}
 });
 $('inspect-ide').onclick=()=>action(async()=>{
  clearIde();const id=selected,revision=state.revision;
  const result=await api('/sessions/'+id+'/workspace-location');
  if(id!==selected||revision!==state.revision||result.session_id!==id||result.revision!==revision||result.profile_digest!==profile.digest||result.accepted_commit!==state.last_accepted_commit)throw Error('Session changed; inspect workspace again.');
  ideReview=result;$('ide-output').textContent=pretty(result);
  return result.released?'Managed worktree released. Use original folder for manual patch handoff.':'Folder verified. Copy its path into your IDE Open Folder dialog.';
 });
 async function copyIde(field){
  const r=ideReview;
  if(!r||!state||r.session_id!==selected||r.revision!==state.revision||r.accepted_commit!==state.last_accepted_commit||authExpired||busy||!connected||batchInfo.active||!r[field])return;
  // Recheck release and ownership before copying a path that may be stale.
  const fresh=await api('/sessions/'+r.session_id+'/workspace-location');
  if(ideReview!==r||!state||r.session_id!==selected||state.revision!==r.revision||fresh.revision!==r.revision||fresh.profile_digest!==r.profile_digest||fresh.accepted_commit!==r.accepted_commit||fresh[field]!==r[field]||authExpired||busy||!connected||batchInfo.active){clearIde();throw Error('Workspace changed; inspect again.');}
  await copy(fresh[field]);
 }
 $('copy-worktree').onclick=()=>copyIde('worktree_path').catch(e=>message(e.message));
 $('copy-origin').onclick=()=>copyIde('origin_path').catch(e=>message(e.message));
 $('preview-handoff').onclick=()=>action(async()=>{
  clearHandoff();const id=selected,revision=state.revision;
  const result=await api('/sessions/'+id+'/handoff');
  if(id!==selected||revision!==state.revision||result.session_id!==id||result.revision!==revision||result.profile_digest!==profile.digest||result.base_commit!==state.original_commit||result.accepted_commit!==state.last_accepted_commit)throw Error('Session changed; review export again.');
  const {patch,...summary}=result;
  const bytes=new TextEncoder().encode(patch);
  if(bytes.length!==summary.bytes)throw Error('Export byte count mismatch.');
  const hash=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',bytes)),b=>b.toString(16).padStart(2,'0')).join('');
  if(hash!==summary.sha256||id!==selected||revision!==state.revision||authExpired)throw Error('Export integrity or session changed; review again.');
  handoffReview={...summary,payload:bytes};
  $('handoff-output').textContent=pretty(summary);
  return bytes.length?'Accepted net patch ready to download. Review the patch before applying.':'No net changes to export.';
 });
 $('download-handoff').onclick=()=>{
  const r=handoffReview;
  if(authExpired||busy||!connected||batchInfo.active||!r||!state||r.session_id!==selected||r.revision!==state.revision||r.accepted_commit!==state.last_accepted_commit||!r.bytes)return;
  const url=URL.createObjectURL(new Blob([r.payload],{type:'application/octet-stream'}));
  const a=document.createElement('a');a.href=url;a.download='accepted-'+r.session_id.slice(0,8)+'-'+r.accepted_commit.slice(0,12)+'.patch';
  document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);
  message('Patch download requested. Review the file and verify destination base before applying.');
 };
 $('load-feedback').onclick=()=>action(async()=>{const i=Number($('feedback-iteration').value);if(!Number.isInteger(i)||i<1||i>state.iteration)throw Error('Invalid iteration.');await loadReport(selected,i);return feedbackLoadedIteration===i?'Report loaded.':'Report unavailable or selection changed.';});
 for(const id of ['include','batch-note','batch-calls'])$(id).addEventListener('input',invalidateBatch);
 $('batch-provider-approval').onchange=controls;$('batch-trusted-approval').onchange=controls;
 $('batch-preview').onclick=()=>action(async()=>{
  invalidateBatch();
  const id=selected,revision=state.revision,include=lines($('include').value),diagnostic_note=$('batch-note').value,max_calls=Number($('batch-calls').value);
  if(!Number.isInteger(max_calls)||max_calls<1||max_calls>10)throw Error('Choose 1–10 calls.');
  const result=await api('/sessions/'+id+'/automation/preview',{include,diagnostic_note});
  if(id!==selected||revision!==state.revision||result.revision!==revision||result.profile_digest!==profile.digest)throw Error('Session changed; review again.');
  batchReview={id,include,diagnostic_note,max_calls,expected_revision:revision,approved_profile_digest:result.profile_digest,reviewed_prompt_digest:result.prompt_digest};
  $('batch-prompt').value=result.prompt;
 });
 $('batch-run').onclick=()=>action(async()=>{
  const r=batchReview;
  if(!r||r.id!==selected||r.expected_revision!==state.revision||r.approved_profile_digest!==profile.digest||!$('batch-provider-approval').checked||!$('batch-trusted-approval').checked)throw Error('Review and authorize the current batch.');
  if(!window.confirm('Start up to '+r.max_calls+' Codex calls? Selected source may be sent to Codex and verified code runs locally with your permissions.'))throw Error('Batch cancelled locally.');
  const {id,...body}=r;
  invalidateBatch();
  const result=await api('/sessions/'+id+'/automation/run',{...body,approve_provider:true,approve_trusted:true});
  if(id===selected&&(!state||result.state.revision>=state.revision))renderState(result.state);
 });
 async function stopActive(){
  const job=batchInfo.active;
  if(!connected||authExpired||!job||job.stop_requested||stoppingJob===job.job_id)return;
  stoppingJob=job.job_id;controls();
  try{
   await api('/sessions/'+job.session_id+'/automation/stop',{job_id:job.job_id});
   if(batchInfo.active?.job_id===job.job_id)batchInfo.active={...batchInfo.active,stop_requested:true};
   message('Stop requested. Current safe operation may finish.');
  }catch(e){message(e.message);}
  finally{try{await refresh();}finally{if(stoppingJob===job.job_id)stoppingJob=null;controls();}}
 }
 $('batch-stop').onclick=stopActive;$('global-stop').onclick=stopActive;
 $('provider-attempts').onclick=()=>action(async()=>{$('attempt-output').textContent=pretty(await api('/sessions/'+selected+'/provider-attempts'));});
 $('inspect').onclick=()=>action(async()=>{inspectedRevision=null;$('recovery-approval').checked=false;const id=selected;const result=await api('/sessions/'+id+'/inspect');if(id!==selected||result.state.revision!==state.revision)throw Error('Session changed; inspect again.');inspectedRevision=result.state.revision;$('inspect-note').textContent=result.recovery_note+'\nBranch: '+result.expected_branch+'\nWorktree: '+result.expected_worktree;const parent=$('events');parent.replaceChildren();for(const event of [...result.events].reverse()){const node=document.createElement('div');node.className='event';node.textContent=event.new_state+' · '+event.outcome;const small=document.createElement('small');small.textContent=event.created_at+' · revision '+event.revision;node.append(small);parent.append(node);}});
 $('recovery-approval').onchange=controls;
 $('reconcile').onclick=()=>action(async()=>{
  if(state?.state!=='RECOVERY_REQUIRED'||inspectedRevision!==state.revision||!$('recovery-approval').checked)throw Error('Inspect current recovery state and confirm stopped processes first.');
  const revision=inspectedRevision;inspectedRevision=null;$('recovery-approval').checked=false;
  const result=await api('/sessions/'+selected+'/control/reconcile',{confirm:true,expected_revision:revision});
  if(!state||result.revision>=state.revision)renderState(result);
  $('inspect-note').textContent='Reconciliation returned '+result.state+'. Inspect the current state before proceeding.';
 });
 document.querySelectorAll('[data-control]').forEach(btn=>btn.onclick=()=>action(async()=>{const name=btn.dataset.control;if(['release','cancel'].includes(name)&&!window.confirm(name==='release'?'Remove only the clean managed worktree? Checkpoint branch is retained.':'Cancel this waiting or paused session?'))throw Error('Cancelled locally.');const result=await api('/sessions/'+selected+'/control/'+name,name==='release'?{confirm:true}:{});if(name!=='release')renderState(result);else {clearIde();$('inspect-note').textContent='Released worktree; retained '+result.retained_branch;}invalidate();}));
 fillProfile();updateManualFormat();controls();
 if(!token){$('connection').textContent='Open the private terminal launch URL';message('No local access token.');return;}
 let previousExpiry=waitExpired();
 refresh();setInterval(()=>{updateWaitingHint();const expired=waitExpired();if(expired!==previousExpiry){previousExpiry=expired;controls();}refresh(false);},2000);
 document.addEventListener('visibilitychange',()=>{if(!document.hidden)refresh();});
})();
