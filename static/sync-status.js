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
  if(errors.length||run.status==='partial')return {connection:'Sync needs attention',signal:'warning',tone:'warning',title:errors.length?`Sync completed with ${errors.length} request failure${errors.length===1?'':'s'}`:'Some data could not be refreshed',description:'Saved work is preserved. Check the affected requests below.'};
  if(warnings.length||run.status==='limited')return {connection:'GitHub connected',signal:'online',tone:'info',title:'GitHub synced',description:'Some records could not be verified.'};
  return {connection:'GitHub connected',signal:'online',tone:'info',title:'',description:''};
}

function diagnosticSummary(errors=[],warnings=[]) {
  return [errors.length?`${errors.length} request failure${errors.length===1?'':'s'}`:'',warnings.length?`${warnings.length} coverage note${warnings.length===1?'':'s'}`:''].filter(Boolean).join(' · ');
}

function diagnosticsHTML(errors=[],warnings=[],cooling=false) {
  const list=items=>`<ul>${items.map(message=>`<li>${esc(message)}</li>`).join('')}</ul>`;
  const advice=cooling?'Workdesk is waiting for GitHub’s retry window.':syncWasRateLimited(errors)?'Use Sync GitHub when the rate limit has cleared.':'The next sync will try again.';
  const prs=[], contributions=[];
  for(const note of warnings) {
    if(/^(Saved PR |Direct checks |PR readiness:|Some Daily Work )/.test(note))prs.push(note);
    else contributions.push(note);
  }
  return (errors.length?`<section class="sync-diagnostic-errors"><h3>Requests to retry (${errors.length})</h3>${list(errors)}<p>${advice}</p></section>`:'')+
    (prs.length?`<section class="sync-diagnostic-notes"><h3>PR coverage notes (${prs.length})</h3>${list(prs)}</section>`:'')+
    (contributions.length?`<section class="sync-diagnostic-notes"><h3>Contribution coverage notes (${contributions.length})</h3>${list(contributions)}<p>Prioritise repositories or add alternate commit emails in Settings. Retrying may reach the same scan limits.</p></section>`:'');
}

function syncBannerHTML(run, retryAt) {
  const cooling=syncCoolingDown(retryAt);
  const view=syncPresentation(run,retryAt), errors=run?.errors||[], warnings=run?.warnings||[];
  if(!view.title)return '';
  const count=diagnosticSummary(errors,warnings);
  if(view.tone==='info'&&count) {
    return `<details id="sync-diagnostics" data-run-id="${esc(run.id)}"><summary>${esc(view.title)} · ${esc(count)}</summary>
      ${diagnosticsHTML(errors,warnings)}
      <div class="sync-banner-actions"><button type="button" data-go="contributions">View contributions</button><button type="button" data-go="settings">Open settings</button></div></details>`;
  }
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
