'use strict';

function syncCoolingDown(retryAt) {
  return Date.parse(retryAt || '') > Date.now();
}

function syncWasRateLimited(errors) {
  return errors.some(message => /github[^\n]*rate[ -]limit/i.test(message));
}

function syncPresentation(run, retryAt) {
  if(syncCoolingDown(retryAt))return {connection:'GitHub cooldown',signal:'warning',tone:'warning',title:'GitHub is temporarily rate-limiting requests',description:'Saved work is preserved. You can sync again after ' + formatTime(retryAt) + '.'};
  const errors=run?.errors||[], warnings=run?.warnings||[];
  if(!run)return {connection:'Local workspace',signal:'',tone:'info',title:'',description:''};
  if(syncWasRateLimited(errors))return {connection:'GitHub sync paused',signal:'warning',tone:'warning',title:'GitHub paused the last sync',description:'GitHub temporarily restricted requests. Saved work is preserved.'};
  if(run.status==='failed')return {connection:'Sync needs attention',signal:'error',tone:'error',title:'GitHub sync failed',description:'Saved work is preserved. Check the failure details before trying again.'};
  if(errors.length||run.status==='partial')return {connection:'Sync needs attention',signal:'warning',tone:'warning',title:errors.length?`Sync completed with ${errors.length} request failure${errors.length===1?'':'s'}`:'Some data could not be refreshed',description:'Saved work is preserved. Failed requests and contribution coverage notes are listed separately below.'};
  if(warnings.length||run.status==='limited')return {connection:'GitHub connected · limited coverage',signal:'online',tone:'info',title:'Synced with limited contribution coverage',description:'Your PRs, reviews and issues synced. Some contributions may be missing from this scan.'};
  return {connection:'GitHub connected',signal:'online',tone:'info',title:'',description:''};
}

function diagnosticSummary(errors=[],warnings=[]) {
  return [errors.length?`${errors.length} request failure${errors.length===1?'':'s'}`:'',warnings.length?`${warnings.length} coverage note${warnings.length===1?'':'s'}`:''].filter(Boolean).join(' · ');
}

function diagnosticsHTML(errors=[],warnings=[],cooling=false) {
  const list=items=>`<ul>${items.map(message=>`<li>${esc(message)}</li>`).join('')}</ul>`;
  const advice=cooling?'Workdesk is waiting for GitHub’s retry window.':syncWasRateLimited(errors)?'Use Sync GitHub when the rate limit has cleared.':'Use Sync GitHub to retry. If a failure persists, check authentication or your connection.';
  return (errors.length?`<section class="sync-diagnostic-errors"><h3>Requests to retry (${errors.length})</h3>${list(errors)}<p>${advice}</p></section>`:'')+
    (warnings.length?`<section class="sync-diagnostic-notes"><h3>Contribution coverage notes (${warnings.length})</h3>${list(warnings)}<p>Contribution discovery settings let you prioritise repositories and add alternate commit emails. A retry may still report the same scan limits.</p></section>`:'');
}

function syncBannerHTML(run, retryAt) {
  const cooling=syncCoolingDown(retryAt);
  const view=syncPresentation(run,retryAt), errors=run?.errors||[], warnings=run?.warnings||[];
  if(!view.title)return '';
  const count=diagnosticSummary(errors,warnings);
  const details=count?`<details id="sync-diagnostics" data-run-id="${esc(run.id)}" ${errors.length&&!cooling?'open':''}><summary>View details · ${esc(count)}</summary>${diagnosticsHTML(errors,warnings,cooling)}</details>`:'';
  return `<strong>${esc(view.title)}</strong><p class="sync-banner-description">${esc(view.description)}</p>${details}<div class="sync-banner-actions">${!cooling&&(errors.length||run?.status==='failed')?'<button type="button" data-sync-retry>Retry sync</button>':''}${warnings.length?'<button type="button" data-go="contributions">View contributions</button>':''}<button type="button" data-go="settings">Open settings</button></div>`;
}

function renderSyncNotice(run,retryAt) {
  const html=syncBannerHTML(run,retryAt);
  if(!html)return false;
  // Keep an expanded report open while the dashboard refreshes.
  const previous=document.getElementById('sync-diagnostics');
  const expanded=previous?.dataset.runId===String(run?.id)?previous.open:null;
  banner(html,syncPresentation(run,retryAt).tone);
  const details=document.getElementById('sync-diagnostics');
  if(expanded!==null&&details)details.open=expanded;
  const retry=document.querySelector('[data-sync-retry]');
  if(retry){retry.disabled=!!state.data.sync.running;retry.onclick=startSync}
  return true;
}
