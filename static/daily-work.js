'use strict';

const DAILY_STATES = {todo: [' ', 'Not started'], doing: ['-', 'In progress'], done: ['x', 'Done']};
const DAILY_RANGE_FIELDS = ['start-date', 'end-date', 'start-time', 'end-time'];
const DAILY_PRESETS = ['today', 'this-week', 'last-week'];
const dailyView = {range: null, key: '', load: 0, saved: null, error: '', pending: new Set(), editing: null};

function dailyGitHubItem(value) {
  const match = /^https:\/\/github\.com\/([\w.-]+\/[\w.-]+)\/(issues|pull)\/(\d+)\/?(?:#(pullrequestreview-\d+))?$/i.exec(value || '');
  if (!match) return null;
  const [, repo, route, number, anchor] = match;
  const base = `https://github.com/${repo}/${route}/${number}`;
  return {key:base.toLowerCase(), link:anchor ? base + '#' + anchor : base, repo, number};
}

function dailyContains(range, local) {
  return local && local.day >= range.start && local.day <= range.end &&
    local.time.slice(0, 5) >= range.from && local.time.slice(0, 5) <= range.to;
}

function dailySelectedRange(today, range) {
  const hours = range ? {from:range.from, to:range.to} : {from:'07:00', to:'19:00'};
  if (!range || range.preset === 'today') return {start:today, end:today, preset:'today', ...hours};
  if (!range.preset) return range;
  // Treat the workspace's calendar date as UTC for date arithmetic, independent of DST.
  const localDay = new Date(today + 'T00:00:00Z');
  const weekday = (localDay.getUTCDay() + 6) % 7;
  localDay.setUTCDate(localDay.getUTCDate() - weekday - (range.preset === 'last-week' ? 7 : 0));
  const start = localDay.toISOString().slice(0, 10);
  localDay.setUTCDate(localDay.getUTCDate() + 6);
  return {start, end:localDay.toISOString().slice(0, 10), preset:range.preset, ...hours};
}

function weeklyBlockers(repo, dependencies) {
  return (dependencies || []).flatMap(dep => {
    const upstream = dailyGitHubItem(dep.url);
    if (!upstream || upstream.repo.toLowerCase() === repo.toLowerCase() || dep.state === 'MERGED') return [];
    const status = dep.unavailable ? 'Status unavailable'
      : dep.state === 'OPEN' ? 'Waiting for merge'
      : dep.state === 'CLOSED' ? 'Closed without merge' : 'Not checked yet';
    return [{link:upstream.link, label:`${upstream.repo}#${upstream.number}`, status}];
  });
}

function dailyWorkReport(data, range, saved, now = new Date()) {
  const zone = workspaceTimeZone(data.settings);
  const localNow = workspaceTimeParts(now, zone);
  const today = localNow.day;
  const selected = dailySelectedRange(today, range);
  const weekly = selected.preset === 'this-week' || selected.preset === 'last-week';
  const username = data.contributions?.username || '';
  const lastAccount = (data.settings.last_synced_user || '').toLowerCase();
  const tasks = username && username === lastAccount ? data.tasks.filter(task => task.source === 'github') : [];
  const work = new Map();
  const underReview = [];
  const awaitingReviewer = [];
  const toReview = [];
  const blockers = [];
  const queuedPRs = new Set();
  const includesNow = today < selected.end || (today === selected.end && localNow.time.slice(0, 5) <= selected.to);

  function byRangeEnd(timestamp) {
    const local = workspaceTimeParts(timestamp, zone);
    return local && +new Date(timestamp) <= +now &&
      (local.day < selected.end || (local.day === selected.end && local.time.slice(0, 5) <= selected.to));
  }

  function inRange(timestamp) {
    const local = workspaceTimeParts(timestamp, zone);
    return dailyContains(selected, local) && +new Date(timestamp) <= +now ? local : null;
  }

  function record(kind, item, page, timestamp, description, status = 'done') {
    const local = inRange(timestamp);
    if (!local) return;
    const entry = {id:kind + ':' + page.key, day:local.day, title:item.title, ...page,
      timestamp, time:local.time.slice(0, 5), description, status};
    const key = dailyItemKey(entry);
    const previous = work.get(key);
    const elapsed = previous ? Date.parse(timestamp) - Date.parse(previous.timestamp) : 0;
    // GitHub timestamps can tie. Keep the closing event over the opening record.
    if (!previous || elapsed > 0 || (elapsed === 0 && ['Merged','Issue closed','Closed without merge','PR closed'].includes(description))) {
      work.set(key, entry);
    }
  }

  for (const task of tasks) {
    const page = dailyGitHubItem(task.url);
    if (!page) continue;
    const isPR = task.kind === 'pr';
    if (task.role_author) {
      const closed = task.github_state !== 'open' && (!weekly || byRangeEnd(task.closed_at));
      const status = closed ? 'done' : isPR ? 'doing' : 'todo';
      const description = isPR ? (task.is_draft ? 'Draft PR' : 'Opened PR') : 'Opened issue';
      record('work', task, page, task.created_at, description, status);
      if (isPR && task.github_state === 'merged') record('work', task, page, task.closed_at, 'Merged');
      if (isPR && task.github_state === 'closed') record('work', task, page, task.closed_at, 'Closed without merge');
      if (isPR && task.github_state === 'closed_unknown') record('work', task, page, task.closed_at, 'PR closed');
    }
    if (!isPR && (task.role_author || task.role_assigned) && task.github_state === 'closed') {
      record('work', task, page, task.closed_at, 'Issue closed');
    }
    if (!isPR || task.github_state !== 'open' || !(task.role_author || task.role_review)) continue;
    if (data.pr_readiness?.[task.id]?.missing_since) continue;
    if (weekly && byRangeEnd(task.created_at)) {
      const upstream = weeklyBlockers(page.repo, data.pr_dependencies?.[task.id]);
      if (upstream.length) blockers.push({id:'blocker:' + page.key, ...page, title:task.title, status:'doing', upstream});
    }
    const snapshot = data.pr_readiness?.[task.id];
    const readiness = snapshot?.checked_at && !snapshot.unavailable &&
      (!task.last_seen_at || snapshot.checked_at >= task.last_seen_at) ? snapshot.data : null;
    const draft = readiness?.draft ?? task.is_draft;
    if (draft || (readiness?.state && readiness.state !== 'OPEN')) continue;

    const opened = task.role_author ? inRange(task.created_at) : null;
    if (task.role_author && readiness?.pending_reviews === 0) {
      if (opened && readiness.review === 'REVIEW_REQUIRED') {
        awaitingReviewer.push({id:'awaiting-reviewer:' + page.key, ...page, title:task.title,
          day:opened.day, time:opened.time.slice(0, 5), timestamp:task.created_at, status:'doing',
          description:'Approval required · No reviewer requested'});
        queuedPRs.add(page.key);
      }
      continue;
    }

    const currentRequests = saved?.review_requests?.[task.id] || [];
    const matchesRequest = task.role_author ? inRange : byRangeEnd;
    const requests = currentRequests.filter(request => matchesRequest(request.timestamp));
    const latest = requests.reduce((latest, request) =>
      !latest || request.timestamp > latest.timestamp ? request : latest, null);
    const missingDate = currentRequests.some(request => !request.timestamp);
    const showUndated = !task.role_author && includesNow && (missingDate || currentRequests.length === 0);
    if (!latest && !showUndated) continue;

    const local = latest ? workspaceTimeParts(latest.timestamp, zone) : opened;
    const item = {day:local?.day || today, title:task.title, ...page,
      timestamp:latest?.timestamp || (opened ? task.created_at : undefined), time:local?.time.slice(0, 5)};
    if (task.role_author) {
      const names = currentRequests
        .filter(request => request.timestamp ? byRangeEnd(request.timestamp) : includesNow)
        .map(request => request.name);
      const reviewers = [...new Set(names)].sort();
      underReview.push({...item, id:'under-review:' + page.key,
        description:'Waiting review',
        status:'doing', reviewers});
      queuedPRs.add(page.key);
    } else {
      toReview.push({...item, id:'to-review:' + page.key,
        description:latest ? '' : 'Review requested · date unavailable', status:'todo'});
    }
  }

  for (const item of data.contributions?.items || []) {
    const page = dailyGitHubItem(item.url);
    if (!page || item.kind !== 'pr') continue;
    for (const evidence of item.evidence || []) {
      if (evidence.type === 'author') {
        const status = item.state === 'open' ? 'doing' : 'done';
        record('work', item, page, evidence.date, item.status === 'Draft' ? 'Draft PR' : 'Opened PR', status);
      } else if (evidence.type === 'review') {
        const review = dailyGitHubItem(evidence.url);
        if (review?.key === page.key) record('reviewed', item, review, evidence.date, 'Review');
      }
    }
  }
  for (const entry of saved?.entries || []) {
    const local = workspaceTimeParts(entry.timestamp, zone);
    if (!dailyContains(selected, local)) continue;
    const item = {...entry, ...dailyGitHubItem(entry.url), day:local.day,
      time:local.time.slice(0, 5), description:'', manual:true};
    work.set(dailyItemKey(item), item);
  }

  const byTime = (a,b) => (a.timestamp ? Date.parse(a.timestamp) : Infinity)
    - (b.timestamp ? Date.parse(b.timestamp) : Infinity) || a.id.localeCompare(b.id);
  const activity = [...work.values()].filter(item =>
    !(item.id.startsWith('work:') && item.status === 'doing' && queuedPRs.has(item.key))).sort(byTime);
  const sections = [
    {title:selected.start === today && selected.end === today ? "Today's Work" : 'Work in This Range',
      empty:'No activity or manual items in this range.', items:activity},
  ];
  sections.push({title:'Under Review', empty:'No pending review requests on your PRs for this range.', items:underReview.sort(byTime)});
  if (awaitingReviewer.length) sections.push({title:'Awaiting Reviewer', items:awaitingReviewer.sort(byTime)});
  sections.push({title:'To Review', empty:'No open requests for you by the end of this range.', items:toReview.sort(byTime)});
  if (weekly) sections.push({
    title:'Cross-Repository Blockers',
    empty:'No pending cross-repository dependencies on PRs opened by the end of this range.',
    items:blockers.sort((a,b) => a.key.localeCompare(b.key)),
  });
  return {...selected, today, username, zone, zoneLabel:workspaceTimeZoneLabel(zone, data.settings), weekly, sections};
}

function dailyItemKey(item) {
  return `${item.day}:${item.id}`;
}

function dailyFilteredSections(report, filter) {
  return report.sections.map((section, index) => {
    if (index !== 0 || filter === 'all') return section;
    const items = section.items.filter(item =>
      item.status === filter || (filter === 'outstanding' && item.status !== 'done'));
    return {...section, items, empty:section.items.length ? 'No items with this status.' : section.empty};
  });
}

function dailyDateLabel(report) {
  return report.start === report.end ? report.start : `${report.start} – ${report.end}`;
}

function markdownText(value) {
  return value.replace(/\s+/g, ' ').replace(/[\\[\]*_~`<>]/g, '\\$&');
}

function dailyWorkMarkdown(report, sections) {
  const heading = (report.weekly ? 'Weekly Work Report · ' : '') + dailyDateLabel(report);
  const markdown = [`## ${heading}\n${report.from}–${report.to} · ${report.zoneLabel}`];
  if (report.weekly) markdown.push('Review queues, blockers and manual item statuses reflect the current Workdesk snapshot.');
  for (const {title, empty, items} of sections) {
    const rows = items.map(item => {
      const [symbol] = DAILY_STATES[item.status];
      const title = markdownText(item.title || 'Untitled');
      const task = item.link ? `[${title}](${item.link})` : title;
      const prefix = markdownText(item.repo || 'Personal');
      const when = item.manual ? `${report.start === report.end ? '' : item.day + ' '}${item.time}` : '';
      const reviewers = item.reviewers?.length ? 'Reviewers: ' + item.reviewers.map(markdownText).join(', ') : '';
      const row = `- [${symbol}] ${[prefix, task, item.description, when, reviewers].filter(Boolean).join(' — ')}`;
      const links = (item.upstream || []).map(dep => `  - [${markdownText(dep.label)}](${dep.link}) — ${dep.status}`);
      return [row, ...links].join('\n');
    });
    markdown.push(`### ${title}\n\n${rows.join('\n') || empty}`);
  }
  return markdown.join('\n\n') + '\n';
}

async function fetchDailyWork(report, load) {
  try {
    const result = await request('/api/daily-work?' + new URLSearchParams({start:report.start, end:report.end}));
    if (dailyView.load !== load) return;
    if (result.username !== report.username) throw Error('The GitHub account changed. Refresh Workdesk.');
    dailyView.saved = result;
  } catch (error) {
    if (dailyView.load !== load) return;
    dailyView.error = error.message;
  }
  renderDailyWork();
}

function renderDailyWork() {
  if (state.view !== 'daily-work' || !state.data) return;
  const last = state.data.runs.find(run => run.finished_at && ['success', 'limited', 'partial'].includes(run.status));
  const report = dailyWorkReport(state.data, dailyView.range, dailyView.saved);
  const key = [report.username, report.start, report.end, report.today, report.zone, last?.finished_at].join(':');
  if (dailyView.key !== key) {
    dailyView.key = key;
    dailyView.saved = null;
    dailyView.error = '';
    fetchDailyWork(report, ++dailyView.load);
    return renderDailyWork();
  }
  const previous = dailyView.report;
  dailyView.report = report;
  const filter = $('daily-status-filter').value || 'all';
  const sections = dailyFilteredSections(report, filter);
  const values = [report.start, report.end, report.from, report.to];
  DAILY_RANGE_FIELDS.forEach((field, index) => { $('daily-' + field).value = values[index]; });
  for (const preset of DAILY_PRESETS) $('daily-' + preset).setAttribute('aria-pressed', String(report.preset === preset));
  $('daily-dateline').textContent = (report.weekly ? 'Weekly Work Report · ' : '') + dailyDateLabel(report);
  $('daily-window').textContent = `Daily hours · ${report.zoneLabel}`;
  const entryTime = $('daily-entry-time');
  if (!entryTime.value || (previous && !dailyView.editing && !$('daily-entry-title').value
      && entryTime.value === dailyEntryTime(previous))) {
    entryTime.value = dailyEntryTime(report);
  }

  const synced = last && workspaceTimeParts(last.finished_at, report.zone);
  const source = synced ? `GitHub synced ${synced.day} at ${synced.time.slice(0,5)}.`
    : 'Use Sync GitHub to refresh the GitHub activity.';
  $('daily-status').textContent = dailyView.error ? 'Couldn’t load saved Daily Work. ' + dailyView.error
    : !dailyView.saved ? 'Loading saved work and review requests…'
    : source + (report.weekly
      ? ' Review queues and blockers use the latest synced status. To Review includes older pending requests.'
      : ' Under Review shows pending requests on your PRs in the selected dates and hours. To Review includes older pending requests.')
    + (last?.warnings?.some(warning => warning.startsWith('Some Daily Work'))
      ? ' Some review request dates could not be verified.' : '');
  $('daily-entry-save').disabled = !dailyView.saved;
  $('daily-copy').disabled = report.weekly && !dailyView.saved;
  $('daily-checklist').innerHTML = sections.map(({title, empty, items}) => `<section class="daily-section">
    <h3>${esc(title)}</h3>
    ${items.length ? `<ul>${items.map(item => {
      const [symbol, stateLabel] = DAILY_STATES[item.status];
      const id = dailyItemKey(item);
      const title = esc(item.title || 'Untitled');
      const name = item.link ? `<a href="${esc(item.link)}" target="_blank" rel="noopener noreferrer">${title}</a>` : `<strong>${title}</strong>`;
      const marker = `[${symbol === ' ' ? '&nbsp;' : symbol}]`;
      const indicator = item.manual
        ? `<button class="daily-marker" data-daily-status="${esc(id)}" type="button"
             aria-label="${title}: ${stateLabel}. Click to change status."${dailyView.pending.has(id) ? ' disabled' : ''}>${marker}</button>`
        : `<span class="daily-marker" aria-label="${stateLabel}">${marker}</span>`;
      const when = item.time ? [report.start === report.end ? null : item.day, item.time].filter(Boolean).join(' ') : '';
      const reviewers = item.reviewers?.length ? 'Reviewers: ' + item.reviewers.join(', ') : '';
      return `<li>${indicator}<div class="daily-item">
        <div class="daily-repo">${esc(item.repo ? item.repo + ' #' + item.number : 'Personal')}</div>
        ${name}<div class="daily-meta">${esc([when,item.description,reviewers].filter(Boolean).join(' · '))}</div>
        ${item.upstream?.length ? `<ul class="daily-upstreams">${item.upstream.map(dep =>
          `<li><a href="${esc(dep.link)}" target="_blank" rel="noopener noreferrer">${esc(dep.label)}</a> · ${esc(dep.status)}</li>`
        ).join('')}</ul>` : ''}
        ${item.manual ? `<button class="text-button" data-daily-edit="${esc(id)}" type="button">Edit</button>` : ''}</div></li>`;
    }).join('')}</ul>` : `<p class="daily-meta">${esc(empty)}</p>`}
  </section>`).join('');
  $('daily-raw').value = dailyWorkMarkdown(report, sections);
}

function dateTimeInWorkspace(wallTime, zone) {
  const naive = Date.parse(wallTime + ':00Z');
  if (!Number.isFinite(naive)) throw Error('Choose a valid date and time.');
  const candidates = [naive - 86400000, naive, naive + 86400000].map(sample => {
    const local = workspaceTimeParts(sample, zone);
    const offset = Date.parse(local.day + 'T' + local.time + 'Z') - sample;
    return naive - offset;
  }).filter(value => {
    const local = workspaceTimeParts(value, zone);
    return local.day + 'T' + local.time.slice(0,5) === wallTime;
  });
  if (!candidates.length) throw Error(`This time does not exist in ${workspaceTimeZoneLabel(zone)}. Choose another time.`);
  return new Date(Math.min(...candidates)).toISOString().slice(0, 19) + 'Z';
}

function findDailyItem(id) {
  return dailyView.report.sections.flatMap(section => section.items).find(item => dailyItemKey(item) === id);
}

async function cycleDailyStatus(button) {
  const id = button.dataset.dailyStatus;
  const item = findDailyItem(id);
  if (!item?.manual || dailyView.pending.has(id)) return;
  const status = {todo:'doing', doing:'done', done:'todo'}[item.status];
  dailyView.pending.add(id);
  button.disabled = true;
  try {
    await request('/api/daily-work/status', {method:'POST', body:JSON.stringify({id:item.id,status})});
    const entry = dailyView.saved?.entries.find(entry => entry.id === item.id);
    if (entry) entry.status = status;
  } catch (error) {
    toast('Couldn’t save the Daily Work status. ' + error.message, true);
  } finally {
    dailyView.pending.delete(id);
    renderDailyWork();
  }
}

function editDailyEntry(item) {
  dailyView.editing = item?.id || null;
  $('daily-entry-title').value = item?.title || '';
  $('daily-entry-time').value = item ? item.day + 'T' + item.time : dailyEntryTime(dailyView.report);
  $('daily-entry-save').textContent = item ? 'Save item' : 'Add item';
  $('daily-entry-cancel').classList.toggle('hidden', !item);
  if (item) {
    $('daily-entry-details').open = true;
    $('daily-entry-title').focus();
  }
}

function dailyEntryTime(report) {
  const day = report.today >= report.start && report.today <= report.end ? report.today : report.start;
  return day + 'T' + report.from;
}

async function saveDailyEntry(event) {
  event.preventDefault();
  const load = dailyView.load;
  const {zone} = dailyView.report;
  $('daily-entry-save').disabled = true;
  try {
    const timestamp = dateTimeInWorkspace($('daily-entry-time').value, zone);
    const entry = await request('/api/daily-work/entries', {method:'POST', body:JSON.stringify({
      id:dailyView.editing, title:$('daily-entry-title').value, timestamp,
    })});
    if (dailyView.load === load && dailyView.saved) {
      dailyView.saved.entries = [...dailyView.saved.entries.filter(item => item.id !== entry.id), entry];
    }
    editDailyEntry(null);
    $('daily-entry-details').open = false;
    const visible = dailyContains(dailyView.report, workspaceTimeParts(entry.timestamp, dailyView.report.zone));
    toast(visible ? 'Daily Work item saved' : 'Item saved outside the selected time range');
  } catch (error) {
    toast(error.message, true);
  } finally {
    renderDailyWork();
  }
}

function bindDailyWork() {
  for (const field of DAILY_RANGE_FIELDS) $('daily-' + field).onchange = () => {
    let [start,end,from,to] = DAILY_RANGE_FIELDS.map(field => $('daily-' + field).value);
    if (!start || !end || !from || !to) return;
    if (start > end && field === 'start-date') end = start;
    if (start > end && field === 'end-date') start = end;
    if (from > to) {
      $('daily-status').textContent = 'Choose a daily end time at or after the start time.';
      return;
    }
    const preset = field.endsWith('-time') ? dailyView.report.preset : null;
    dailyView.range = preset ? {preset,from,to} : {start,end,from,to};
    renderDailyWork();
  };
  for (const preset of DAILY_PRESETS) $('daily-' + preset).onclick = () => {
    const {from, to} = dailyView.report;
    dailyView.range = {preset,from,to};
    renderDailyWork();
  };
  $('daily-status-filter').onchange = renderDailyWork;
  $('daily-checklist').onclick = event => {
    const {dailyEdit, dailyStatus} = event.target.dataset;
    if (dailyEdit) editDailyEntry(findDailyItem(dailyEdit));
    if (dailyStatus) cycleDailyStatus(event.target);
  };
  $('daily-entry-form').onsubmit = saveDailyEntry;
  $('daily-entry-cancel').onclick = () => editDailyEntry(null);
  $('daily-copy').onclick = async () => {
    const raw = $('daily-raw');
    try {
      await navigator.clipboard.writeText(raw.value);
      toast('Markdown copied');
    } catch (_) {
      raw.select();
      toast('Markdown selected. Copy it with your keyboard.');
    }
  };
}
