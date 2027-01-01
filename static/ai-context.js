'use strict';

const AI_SOURCES = {
  daily:'Daily Work', prs:'Open pull requests', issues:'Open issues',
  contributions:'Contributions', notifications:'Notifications', completed:'Completed work',
};

function aiContextText(value, limit = 310) {
  return String(value ?? '').replace(/[\s\u0000-\u001f\u007f]+/g, ' ').trim().slice(0, limit);
}

function aiGitHubLink(value) {
  try {
    const url = new URL(value);
    return url.href.length <= 1000 && url.origin === 'https://github.com' && !url.username && !url.password
      ? url.origin + url.pathname + url.hash : '';
  } catch (_) {
    return '';
  }
}

function aiRow(item, ...details) {
  return [aiContextText(item.repo, 200), aiContextText(item.title),
    ...details.map(value => aiContextText(value)), aiGitHubLink(item.comment_url || item.url)].filter(Boolean).join(' | ');
}

function aiContextSection(title, rows, budget, summary = '') {
  const lines = [`### ${title}`, summary, `${rows.length} matching records in the available data.`].filter(Boolean);
  let remaining = budget - lines.join('\n').length - 90;
  let included = 0;
  for (const row of rows) {
    if (row.length + 3 > remaining) break;
    lines.push('- ' + row);
    remaining -= row.length + 3;
    included++;
  }
  if (included < rows.length) lines.push(`Showing ${included} records of ${rows.length} to fit the attachment.`);
  return lines.join('\n');
}

async function buildAIContext(data, sources, range, onSnapshot) {
  if (!sources.length) return '';
  const zone = workspaceTimeZone(data.settings);
  const dateValue = /^\d{4}-\d{2}-\d{2}$/;
  const timeValue = /^(?:[01]\d|2[0-3]):[0-5]\d$/;
  if (![range.start, range.end].every(value => dateValue.test(value)) || range.start > range.end) {
    throw Error('Choose a start date on or before the end date.');
  }
  if (sources.includes('daily') && (![range.from, range.to].every(value => timeValue.test(value)) || range.from > range.to)) {
    throw Error('Choose a Daily Work start time on or before the end time.');
  }
  const [dailySnapshot, inbox] = await Promise.all([
    sources.includes('daily') ? request('/api/daily-work?' + new URLSearchParams({start:range.start, end:range.end})) : null,
    sources.includes('notifications') ? request('/api/notifications') : null,
  ]);
  const account = (data.settings.last_synced_user || '').toLowerCase();
  const currentAccount = data.contributions?.username || '';
  const tasks = data.tasks.flatMap(task => {
    if (task.source === 'manual') return [task];
    if (!account || currentAccount !== account || !task.account_roles?.length) return [];
    return [{...task, role_author:task.account_roles.includes('author'),
      role_review:task.account_roles.includes('review'), role_assigned:task.account_roles.includes('assigned')}];
  });
  const missingRoles = tasks.length < data.tasks.length && sources.some(source => ['prs','issues','completed','daily'].includes(source));
  const dateOf = timestamp => workspaceTimeParts(timestamp, zone)?.day || '';
  const inDates = timestamp => {
    const day = dateOf(timestamp);
    return day >= range.start && day <= range.end;
  };
  const sections = [];
  const groupsByView = {};
  const record = (item, stamp, labels = []) => {
    const url = aiGitHubLink(item.url);
    const repo = item.repo || url.split('/').slice(3, 5).join('/');
    const pr = item.kind === 'pr' && item.github_state === 'open';
    return {repo, url, title:aiContextText(item.title, 180), stamp, labels, pr,
      draft:pr && item.is_draft != null ? !!item.is_draft : null};
  };
  let dailyReport;
  if (dailySnapshot) {
    if (dailySnapshot.username !== currentAccount) throw Error('Refresh Workdesk to load the current GitHub account.');
    const report = dailyWorkReport({...data, tasks}, range, dailySnapshot);
    dailyReport = report;
    const [activity, ...queues] = report.sections;
    const groups = Object.entries({
      completed:'Completed work', doing:'In progress', todo:'Not started', opened:'Opened in range',
      closed:'Closed without merge or unconfirmed', reviewed:'Reviews submitted',
    }).map(([key,title]) => ({title, items:activity.items.filter(item => aiDailyGroup(item) === key)}));
    groups.push(...queues);
    for (const {title, items} of groups) {
      sections.push({title:'Daily Work · ' + title, dailyItems:[...items].reverse(), rows:[...items].reverse().map(item =>
        aiRow({...item, url:item.link || item.url}, item.day, item.time, item.description,
          item.status, item.reviewers?.length ? 'Reviewers ' + item.reviewers.join(', ') : ''))});
    }
  }
  if (sources.includes('prs')) {
    const current = tasks.filter(task => task.kind === 'pr' && task.github_state === 'open');
    for (const [role, title] of [['role_author','My open PRs'], ['role_review','Open PRs requesting my review']]) {
      groupsByView[role === 'role_author' ? 'prs' : 'reviews'] = current.filter(task => task[role])
        .map(task => record(task, task.created_at));
      sections.push({title, rows:current.filter(task => task[role]).map(task =>
        aiRow(task, task.is_draft ? 'Draft' : '', 'Opened ' + dateOf(task.created_at)))});
    }
  }
  if (sources.includes('issues')) {
    const current = tasks.filter(task => task.kind === 'issue' && task.github_state === 'open' && (task.role_author || task.role_assigned));
    groupsByView.issues = current.filter(t => t.role_assigned).map(t => record(t, t.created_at));
    groupsByView.authored_issues = current.filter(t => t.role_author).map(t => record(t, t.created_at));
    sections.push({title:'Current open issues', summary:'Assigned to me ' + current.filter(t => t.role_assigned).length,
      rows:current.map(task => aiRow(task,
        [task.role_author && 'Author', task.role_assigned && 'Assignee'].filter(Boolean).join(', '), 'Opened ' + dateOf(task.created_at)))});
  }
  if (sources.includes('contributions')) {
    const evidence = (data.contributions?.items || []).flatMap(item => (item.evidence || [])
      .filter(event => event.type !== 'comment' && inDates(event.date))
      .map(event => ({item, event}))).sort((a, b) => Date.parse(b.event.date) - Date.parse(a.event.date));
    const counts = new Map();
    for (const {event} of evidence) {
      const key = aiContextText(event.type, 30) || 'other';
      counts.set(key, (counts.get(key) || 0) + 1);
    }
    groupsByView.contributions = evidence.map(({item, event}) => record(item, event.date, [event.type || 'Contribution']));
    sections.push({title:'Contribution evidence',
      summary:[...counts].map(([type, count]) => `${type} ${count}`).join(' · '),
      rows:evidence.map(({item, event}) => aiRow({...item, url:event.url || item.url}, dateOf(event.date),
        event.title, event.roles?.join(', '), item.status))});
  }
  if (inbox) {
    if (currentAccount && inbox.username !== currentAccount) throw Error('Refresh the notification inbox for the current account.');
    const items = inbox.items.filter(item => inDates(item.updated_at));
    groupsByView.notifications = items.map(item => record(item, item.updated_at,
      [item.unread ? 'Unread' : 'Read', (item.reason || '').replaceAll('_', ' ')]));
    sections.push({title:'Recent notifications', summary:`Current inbox unread total ${inbox.unread}. Workdesk supplies up to 200 inbox items.`,
      rows:items.map(item => aiRow(item, dateOf(item.updated_at), item.unread ? 'Unread' : 'Read', item.reason))});
  }
  if (sources.includes('completed')) {
    const completed = tasks.filter(task => task.source === 'manual' ? task.local_status === 'done'
      : ['merged','closed','closed_unknown'].includes(task.github_state)).filter(task => inDates(task.closed_at))
      .sort((a, b) => Date.parse(b.closed_at) - Date.parse(a.closed_at));
    if (completed.every(task => task.source === 'github')) {
      groupsByView.completed = completed.map(task => record(task, task.closed_at, [task.github_state]));
    }
    sections.push({title:'Completed work', rows:completed.map(task => aiRow(task,
      dateOf(task.closed_at), task.kind, task.source === 'manual' ? 'Done' : task.github_state))});
  }
  if (data.settings.hide_private_repositories && !data.repositories?.length && sections.every(section => !section.rows.length)) {
    throw Error('No public work is visible. Retry Sync GitHub after any cooldown, then refresh Workdesk.');
  }
  const last = data.runs.find(run => run.finished_at && ['success','limited','partial'].includes(run.status));
  const header = [
    `Workdesk date range ${range.start} – ${range.end} (${workspaceTimeZoneLabel(zone, data.settings)}).`,
    currentAccount ? `Saved GitHub account @${currentAccount}.` : '',
    dailySnapshot ? `Daily Work hours ${range.from}–${range.to}.` : '',
    data.settings.hide_private_repositories ? 'Private and unverified repositories are hidden.' : '',
    'Open PRs and issues are current snapshots when included.',
    missingRoles ? 'Unverified account roles omitted. Sync GitHub to refresh them.' : '',
    last ? `Last GitHub sync ${last.finished_at} (${last.status}). Coverage depends on local sync history.`
      : 'No completed GitHub sync is recorded. Only available local records are shown.',
  ].filter(Boolean).join('\n');
  // Return unused space from small queues to larger sections, preserving display order.
  let remaining = 37_000;
  const bySize = sections.map(section => ({section, size:section.rows.reduce((n,row) => n + row.length + 3, 0)}))
    .sort((a,b) => a.size - b.size);
  bySize.forEach(({section}, index) => {
    const budget = Math.floor(remaining / (bySize.length - index));
    section.text = aiContextSection(section.title, section.rows, budget, section.summary);
    remaining -= section.text.length;
  });
  onSnapshot?.({header, sections, dailyReport, groupsByView, missingRoles, account:currentAccount,
    partial:!last || last.status !== 'success', hidden:data.settings.hide_private_repositories});
  const totals = sections.map(section => section.title + ' = ' + section.rows.length).join(' | ');
  return [header, ...sections.map(section => section.text), 'Totals by section (entries): ' + totals].join('\n\n');
}

// Keep full counts in the expandable attachment even when a chat snapshot has to be shortened.
function aiWorkSnapshot(snapshot, starter, sources, range) {
  if (!snapshot?.groupsByView || !Object.keys(snapshot.groupsByView).length || sources.includes('daily')
      || sources.some(source => !Object.hasOwn(snapshot.groupsByView, source))) return '';
  const groups = {};
  const current = sources.every(source => ['prs','issues'].includes(source));
  const coverage = (snapshot.account ? 'Saved for @' + snapshot.account + '. ' : '') +
    (snapshot.missingRoles ? 'Unverified roles omitted. Sync GitHub to refresh them. ' : '') + (current ? 'Current snapshot. ' : range.start + ' – ' + range.end + '. ') +
    snapshot.header.split('\n').at(-1) +
    (sources.includes('notifications') ? ' Inbox limited to 200 notifications.' : '') +
    (snapshot.hidden ? ' Private and unverified repositories hidden.' : '');
  let remaining = 38000;
  let partial = false;
  for (const [view, rows] of Object.entries(snapshot.groupsByView)) {
    groups[view] = [];
    let budget = Math.floor(remaining / (Object.keys(snapshot.groupsByView).length - Object.keys(groups).length + 1));
    for (const row of rows) {
      const size = JSON.stringify(row).length + 1;
      if (size > budget) { partial = true; break; }
      groups[view].push(row);
      budget -= size;
      remaining -= size;
    }
  }
  return JSON.stringify({starter, groups, coverage:coverage + (partial ? ' Partial attachment. Expand source records for all items.' : '')});
}

// Show exact source records in the current tab without saving the snapshot in chat history.
function aiSnapshotDetails({header, sections}) {
  const details = document.createElement('details');
  details.className = 'ai-snapshot';
  const summary = document.createElement('summary');
  summary.textContent = 'Source records · ' + header.split('\n')[0];
  details.append(summary);
  const note = document.createElement('p');
  note.textContent = header.split('\n').slice(1).join(' ');
  details.append(note);
  for (const {title, rows, summary, dailyItems} of sections) {
    const group = document.createElement('details');
    const label = document.createElement('summary');
    label.textContent = title + ' (' + rows.length + ')';
    group.append(label);
    if (summary) group.append(summary);
    group.ontoggle = () => {
      if (!group.open || group.querySelector('ul')) return;
      const list = document.createElement('ul');
      for (const [index, row] of rows.entries()) {
        const item = document.createElement('li');
        const daily = dailyItems?.[index];
        const url = daily ? daily.link : row.split(' | ').at(-1);
        if (url && aiGitHubLink(url) === url) {
          const link = document.createElement('a');
          link.href = url;
          link.target = '_blank';
          link.rel = 'noopener noreferrer';
          link.textContent = daily ? daily.title : row.slice(0, -url.length - 3) || url;
          item.append(link);
        } else item.textContent = daily ? daily.title : row;
        if (daily) {
          const meta = document.createElement('small');
          const ref = daily.repo && daily.number ? daily.repo + ' #' + daily.number : '';
          meta.textContent = [daily.description || DAILY_STATES[daily.status]?.[1], ref, daily.day,
            daily.time, daily.reviewers?.join(', ')].filter(Boolean).join(' · ');
          item.append(meta);
        }
        list.append(item);
      }
      group.append(list);
    };
    details.append(group);
  }
  return details;
}

// A task's current state is not evidence it finished during the selected hours.
function aiDailyGroup(item) {
  if (item.id.startsWith('reviewed:')) return 'reviewed';
  if (item.status !== 'done') return item.status === 'doing' ? 'doing' : 'todo';
  if (!item.manual) {
    if (['Opened PR','Draft PR','Opened issue'].includes(item.description)) return 'opened';
    if (['Closed without merge','PR closed'].includes(item.description)) return 'closed';
  }
  return 'completed';
}

// Daily Work records activity by day. The summary counts distinct work and
// review targets, while the expandable source list keeps the full timeline.
function aiDailySummary(report) {
  const [activity, ...queues] = report.sections;
  const sections = {
    completed:[], doing:[], todo:[], reviewed:[], opened:[], closed:[],
    waiting:[], unassigned:[], requested:[],
  };
  for (const {items} of queues) {
    for (const item of items) {
      if (item.id.startsWith('under-review:')) sections.waiting.push(item);
      if (item.id.startsWith('awaiting-reviewer:')) sections.unassigned.push(item);
      if (item.id.startsWith('to-review:')) sections.requested.push(item);
    }
  }
  const seen = new Set();
  for (const item of [...activity.items].reverse()) {
    const review = item.id.startsWith('reviewed:');
    const id = (review ? 'review:' : 'work:') + (item.key || item.id);
    if (seen.has(id)) continue;
    seen.add(id);
    sections[aiDailyGroup(item)].push(item);
  }
  const groups = {};
  for (const [key, items] of Object.entries(sections)) {
    // Prefer one recent example per repository before adding more from the same project.
    const repos = new Set();
    const first = [], rest = [];
    for (const item of items) {
      (repos.has(item.repo) ? rest : first).push(item);
      repos.add(item.repo);
    }
    groups[key] = {count:items.length, examples:first.concat(rest).slice(0, 3).map(item => ({
      title:aiContextText(item.title, 150), link:item.link || '', day:item.day,
      event:aiContextText(item.description, 48),
    }))};
  }
  const dates = new Intl.DateTimeFormat('en-GB', {day:'numeric', month:'short', year:'numeric', timeZone:'UTC'});
  const period = dates.formatRange(new Date(report.start), new Date(report.end));
  const blockers = queues.flatMap(section => section.items).filter(item => item.id.startsWith('blocker:')).length;
  const merged = sections.completed.filter(item => item.description === 'Merged').length;
  const issues = sections.completed.filter(item => item.description === 'Issue closed').length;
  return {period, merged, issues, blockers, hours:report.from + '–' + report.to, zone:report.zoneLabel, groups};
}
