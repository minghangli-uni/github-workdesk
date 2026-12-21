'use strict';

const PR_VIEWS = ['prs', 'reviews'];
const PR_NEXT_ACTIONS = ['all','mine','others','ci','ready','draft','blocked','unknown'];
const PR_ACTION_COLOURS = {mine:'blocked', others:'draft', ci:'progress', ready:'done', draft:'draft', blocked:'blocked', unknown:'unknown'};
const PR_CI_LABELS = {passed:'Checks passed', failed:'Checks failed', pending:'Checks pending', none:'No checks reported', unknown:'Checks unavailable'};
const PR_MERGE_LABELS = {CLEAN:'Ready', BLOCKED:'Blocked', DIRTY:'Merge conflict', BEHIND:'Branch out of date',
  DRAFT:'Draft', UNSTABLE:'Checks need attention', HAS_HOOKS:'Pre-receive hooks apply', UNKNOWN:'Not confirmed'};
const PR_REVIEW_LABELS = {APPROVED:'Approving reviews received', REVIEW_REQUIRED:'Approval required', CHANGES_REQUESTED:'Changes requested'};
const PR_DEPENDENCY_STATES = {OPEN:['Open', 'open'], MERGED:['Merged', 'merged'], CLOSED:['Closed without merge', 'closed']};
const dependencyDrafts = new Map();
const savingDependencies = new Set();
let expandedPR = null;

function githubPRNextAction(task, snapshot) {
  const data = snapshot?.data;
  const stale = !!data && (snapshot.unavailable || task.last_seen_at > snapshot.checked_at);
  const action = (kind, label, reasons = []) => ({kind, label, reasons, stale});
  if (task.kind !== 'pr' || task.github_state !== 'open') return action('closed', '—');
  if (snapshot?.recheck_at) return action('unknown', 'PR unavailable', [
    'GitHub could not find this PR with your current access. Local work is preserved.',
    'Workdesk will check again if it returns in search or on the first sync after ' + formatTime(snapshot.recheck_at) + '.',
  ]);
  if (!stale && data?.state && data.state !== 'OPEN') return action('closed', data.state === 'MERGED' ? 'Merged' : 'Closed');
  const draft = !stale && typeof data?.draft === 'boolean' ? data.draft : task.is_draft;
  if (draft) {
    return action('draft', 'Draft', ['Mark the PR ready for review on GitHub when it is ready.']);
  }
  if (!data || stale) {
    if (task.role_review && !task.role_author) return action('mine', 'Review requested', ['GitHub requested your review.']);
    if (stale) return action('unknown', 'Status out of date', ['Sync GitHub to refresh the last known state.']);
    if (snapshot?.unavailable) return action('unknown', 'Status unavailable', ['GitHub did not return details for this PR.']);
    return action('unknown', 'Sync to check', ['Sync GitHub to load the checks and review details.']);
  }

  const checks = data.checks;
  const needsWork = [];
  const waitingCI = [];
  const awaitingApproval = data.review === 'REVIEW_REQUIRED';
  const pendingFeedback = data.pending_reviews > 0 && data.review !== 'APPROVED';
  if (data.mergeable === 'CONFLICTING' || data.merge_state === 'DIRTY') needsWork.push('Resolve merge conflicts.');
  if (data.merge_state === 'BEHIND') needsWork.push('Update this branch from the base branch.');
  if (data.review === 'CHANGES_REQUESTED') needsWork.push('Reviewers requested changes.');
  if (checks.items.some(check => check.required && check.result === 'failed')) needsWork.push('A required check did not pass.');
  if (data.requires_resolution && data.threads.length) needsWork.push('The base branch requires all review discussions to be resolved.');
  if (checks.missing.length) waitingCI.push('Required checks are waiting to be reported.');
  if (checks.items.some(check => check.required && check.result === 'pending')) waitingCI.push('Required checks are still running or queued.');
  const reasons = [...needsWork, ...waitingCI];
  if (awaitingApproval) reasons.push('An approving review is required.');
  if (data.pending_reviews > 0) reasons.push(`${data.pending_reviews} review ${data.pending_reviews === 1 ? 'request is' : 'requests are'} pending.`);
  if (data.requires_queue) reasons.push('This branch uses the GitHub merge queue.');

  if (task.role_review && !task.role_author) {
    return action('mine', 'Review requested', ['GitHub requested your review.', ...reasons]);
  }
  if (needsWork.length) return action(task.role_author ? 'mine' : 'blocked', task.role_author ? 'Needs me' : 'Blocked', reasons);
  if (data.queue_position != null) return action('others', 'In merge queue', [`Position ${data.queue_position} in the GitHub merge queue.`, ...reasons]);
  if (waitingCI.length) return action('ci', 'Waiting for CI', reasons);
  if (awaitingApproval || pendingFeedback) return action('others', 'Waiting for review', reasons);
  if (data.merge_state === 'CLEAN') return action('ready', data.requires_queue ? 'Ready for queue' : 'Ready to merge', reasons);
  if (checks.status === 'pending') return action('ci', 'Checks pending', reasons);
  if (data.merge_state === 'BLOCKED') return action('blocked', 'Blocked on GitHub', [...reasons, 'GitHub reports a blocker. Open the PR for the exact requirement.']);
  return action('unknown', 'Check GitHub', ['GitHub has not confirmed merge readiness.', ...reasons]);
}

function prDependencyAction(dependencies) {
  const closed = dependencies.filter(dep => !dep.unavailable && dep.state === 'CLOSED');
  if (closed.length) return {kind:'blocked', label:'Dependency closed',
    reasons:closed.map(dep => `${dep.label} closed without merging.`)};
  const unchecked = dependencies.filter(dep => dep.state !== 'MERGED' && (!dep.state || dep.unavailable));
  if (unchecked.length) return {kind:'unknown', label:'Check dependencies',
    reasons:unchecked.map(dep => dep.unavailable ? `GitHub could not verify ${dep.label}.` : `Sync GitHub to check ${dep.label}.`)};
  const waiting = dependencies.filter(dep => dep.state === 'OPEN');
  if (waiting.length) return {kind:'others',
    label:waiting.length === 1 ? `Waiting for ${waiting[0].label}` : `Waiting for ${waiting.length} PRs`,
    reasons:waiting.map(dep => `Waiting for ${dep.label} to merge.`)};
  return null;
}

function prNextAction(task, snapshot, dependencies = []) {
  const current = githubPRNextAction(task, snapshot);
  const dependency = prDependencyAction(dependencies);
  if (!dependency || current.kind === 'closed' || snapshot?.recheck_at) return current;
  const reasons = [...dependency.reasons, ...current.reasons];
  if (current.kind === 'draft' || (task.role_review && !task.role_author)) {
    return {...current, reasons, dependencyLabel:dependency.label};
  }
  return {...current, ...dependency, reasons};
}

function prSnapshot(task) {
  return state.data.pr_readiness?.[task.id];
}

function prDependencies(task) {
  return state.data.pr_dependencies?.[task.id] || [];
}

function prReadinessId(task) {
  return 'pr-readiness-' + encodeURIComponent(task.id);
}

function prNextCell(task) {
  if (!PR_VIEWS.includes(state.view)) return '';
  const snapshot = prSnapshot(task);
  const current = prNextAction(task, snapshot, prDependencies(task));
  if (current.kind === 'closed') return `<td class="pr-next-cell">${esc(current.label)}</td>`;
  const open = expandedPR === task.id;
  const data = current.stale ? null : snapshot?.data;
  const ci = data ? PR_CI_LABELS[data.checks.status] : '';
  const discussions = data?.threads.length ? `${data.threads.length}${data.more_threads ? '+' : ''} unresolved` : '';
  const meta = [current.dependencyLabel, ci, discussions].filter(Boolean).join(' · ');
  return `<td class="pr-next-cell"><button type="button" class="small-badge status-badge pr-next-button status-${PR_ACTION_COLOURS[current.kind]}"
    data-pr-next="${esc(task.id)}" aria-expanded="${open}"${open ? ` aria-controls="${prReadinessId(task)}"` : ''}>
    ${esc(current.label)} <span aria-hidden="true">${open ? '▴' : '▾'}</span></button>
    ${meta ? `<div class="pr-next-meta">${esc(meta)}</div>` : ''}</td>`;
}

function prDetailLink(url, label) {
  try {
    const target = new URL(url);
    if (target.protocol === 'https:' && !target.username && !target.password) {
      return `<a href="${esc(target.href)}" target="_blank" rel="noopener noreferrer">${esc(label)}</a>`;
    }
  } catch (_) { /* Some providers omit the check URL. */ }
  return esc(label);
}

function prCheckDetails(task, checks) {
  const order = {failed:0, pending:1, unknown:2, passed:3};
  const items = [...checks.items].sort((a,b) => order[a.result] - order[b.result] || Number(b.required) - Number(a.required));
  const label = checks.sha ? `${checks.source} ${checks.sha.slice(0, 8)}` : checks.source;
  return `<div><h4>${PR_CI_LABELS[checks.status] || PR_CI_LABELS.unknown}</h4>
    <p>${esc(label)}${checks.more ? ` · Showing ${items.length} of ${esc(checks.total)}` : ''}</p>
    <ul>${items.map(check => `<li>${prDetailLink(check.url || task.url + '/checks', check.name)} <span>·
      ${esc((check.state || check.result).toLowerCase().replaceAll('_',' '))}${check.required ? ' · Required' : ''}</span></li>`).join('')}
    ${checks.missing.map(name => `<li>${esc(name)} <span>· Required · Not reported</span></li>`).join('')}</ul>
    ${prDetailLink(task.url + '/checks', 'Open GitHub checks')}</div>`;
}

function prThreadDetails(task, data) {
  const more = data.more_threads;
  const heading = data.threads_known ? `${more ? 'At least ' : ''}${data.threads.length} unresolved discussions` : 'Review discussions unavailable';
  return `<div><h4>${heading}</h4>
    ${data.review ? `<p>${esc(PR_REVIEW_LABELS[data.review])}</p>` : ''}
    ${more ? '<p>More review discussions are available on GitHub.</p>' : ''}
    <ul>${data.threads.map(thread => `<li>${prDetailLink(thread.url || task.url + '/files', thread.path || 'Review discussion')}${thread.outdated ? ' <span>· Outdated diff</span>' : ''}</li>`).join('')}</ul>
    ${prDetailLink(task.url + '/files', 'Open GitHub review')}</div>`;
}

function prDependencyDetails(task, dependencies) {
  const pending = savingDependencies.has(task.id);
  const disabled = pending ? ' disabled' : '';
  const rows = dependencies.map(dep => {
    const verified = PR_DEPENDENCY_STATES[dep.state];
    const [label, colour] = dep.unavailable ? ['Status unavailable', 'unknown'] : verified || ['Not checked yet', 'unknown'];
    const lastKnown = dep.unavailable && verified ? ` · Last known: ${verified[0]}` : '';
    const link = dep.title ? `${dep.label} · ${dep.title}` : dep.label;
    return `<li class="pr-dependency-item">
      ${prDetailLink(dep.url, link)}
      <span class="small-badge status-badge status-${colour}" title="${dep.checked_at ? esc(formatTime(dep.checked_at)) : ''}">${esc(label + lastKnown)}</span>
      <button type="button" class="row-action" data-pr-dependency-remove="${esc(dep.url)}"
        aria-label="Remove dependency ${esc(dep.label)}"${disabled}>Remove</button>
    </li>`;
  }).join('');
  return `<div class="pr-dependencies">
    <h4>Depends on</h4>
    ${rows ? `<ul>${rows}</ul>` : ''}
    <form class="pr-dependency-form" data-pr-dependency-form="${esc(task.id)}"${pending ? ' aria-busy="true"' : ''}>
      <input name="url" type="url" required maxlength="2048" autocomplete="off"
        aria-label="Upstream GitHub PR link" placeholder="Paste a GitHub PR link"
        value="${esc(dependencyDrafts.get(task.id) || '')}"${disabled}>
      <button type="submit" class="row-action"${disabled}>Add dependency</button>
    </form>
  </div>`;
}

function prDetailRow(task) {
  if (!PR_VIEWS.includes(state.view) || expandedPR !== task.id) return '';
  const snapshot = prSnapshot(task);
  const dependencies = prDependencies(task);
  const current = prNextAction(task, snapshot, dependencies);
  if (current.kind === 'closed') return '';
  const data = snapshot?.data;
  const checked = snapshot?.checked_at ? `Last checked ${formatTime(snapshot.checked_at)}` : 'Current details are unavailable.';
  const notices = [checked, current.stale ? 'Showing the last saved details.' : '', data?.partial ? 'GitHub returned limited details.' : ''];
  return `<tr class="pr-detail-row"><td colspan="7"><section id="${prReadinessId(task)}" class="pr-detail"
    aria-label="Merge readiness for ${esc(task.title)}">
    <div class="pr-detail-heading"><h3>${esc(current.label)}</h3>${prDetailLink(task.url, 'Open pull request ↗')}</div>
    <p>${esc(notices.filter(Boolean).join(' '))}</p>
    ${data ? `<p>GitHub merge status · ${esc(PR_MERGE_LABELS[data.merge_state] || 'Not confirmed')}</p>` : ''}
    ${current.reasons.length ? `<ul>${current.reasons.map(reason => `<li>${esc(reason)}</li>`).join('')}</ul>` : ''}
    ${prDependencyDetails(task, dependencies)}
    ${data ? `<div class="pr-detail-grid">${prCheckDetails(task, data.checks)}${prThreadDetails(task, data)}</div>` : ''}
    </section></td></tr>`;
}

async function savePRDependency(taskId, action, url) {
  if (savingDependencies.has(taskId)) return;
  savingDependencies.add(taskId);
  renderTable();
  try {
    const dependencies = await request('/api/pr-dependencies', {
      method:'POST', body:JSON.stringify({task_id:taskId, action, url}),
    });
    state.data.pr_dependencies ??= {};
    state.data.pr_dependencies[taskId] = dependencies;
    if (action === 'add') dependencyDrafts.delete(taskId);
    toast(action === 'add' ? 'Dependency saved. Select Sync GitHub to check its status.' : 'Dependency removed.');
  } catch (error) {
    toast(error.message, true);
  } finally {
    savingDependencies.delete(taskId);
    renderTable();
    const form = $('tasks-body').querySelector('[data-pr-dependency-form]');
    if (form?.dataset.prDependencyForm === taskId) form.elements.url.focus({preventScroll:true});
  }
}

function bindPRReadiness() {
  $('next-action-select').onchange = event => {
    state.filter.nextAction = event.target.value;
    state.limit = 30;
    queueFilterSave();
    renderTable();
  };
  const body = $('tasks-body');
  body.addEventListener('input', event => {
    const form = event.target.form;
    const id = form?.dataset.prDependencyForm;
    if (id) dependencyDrafts.set(id, event.target.value);
  });
  body.addEventListener('submit', event => {
    const form = event.target;
    const id = form.dataset.prDependencyForm;
    if (!id) return;
    event.preventDefault();
    savePRDependency(id, 'add', form.elements.url.value);
  });
  body.addEventListener('click', event => {
    const remove = event.target.closest('[data-pr-dependency-remove]');
    if (remove) {
      const form = remove.closest('.pr-dependencies').querySelector('form');
      savePRDependency(form.dataset.prDependencyForm, 'remove', remove.dataset.prDependencyRemove);
      return;
    }
    const button = event.target.closest('[data-pr-next]');
    if (!button) return;
    const id = button.dataset.prNext;
    expandedPR = id === expandedPR ? null : id;
    renderTable();
    Array.from(body.querySelectorAll('[data-pr-next]')).find(item => item.dataset.prNext === id)?.focus({preventScroll:true});
  });
}
