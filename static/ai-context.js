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

async function buildAIContext(data, sources, range) {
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
  const tasks = data.tasks.filter(task => task.source === 'manual' || currentAccount === account);
  const dateOf = timestamp => workspaceTimeParts(timestamp, zone)?.day || '';
  const inDates = timestamp => {
    const day = dateOf(timestamp);
    return day >= range.start && day <= range.end;
  };
  const sections = [];
  if (dailySnapshot) {
    if (dailySnapshot.username !== currentAccount) throw Error('Refresh Workdesk to load the current GitHub account.');
    const report = dailyWorkReport(data, range, dailySnapshot);
    for (const section of report.sections) {
      sections.push({title:'Daily Work · ' + section.title, rows:[...section.items].reverse().map(item =>
        aiRow({...item, url:item.link}, item.day, item.time, item.description,
          item.status, item.reviewers?.length ? 'Reviewers ' + item.reviewers.join(', ') : ''))});
    }
  }
  if (sources.includes('prs')) {
    const current = tasks.filter(task => task.kind === 'pr' && task.github_state === 'open' && (task.role_author || task.role_review));
    sections.push({title:'Current open PRs and requested reviews', rows:current.map(task => aiRow(task,
      [task.role_author && 'Author', task.role_review && 'Review requested', task.is_draft && 'Draft'].filter(Boolean).join(', '),
      'Opened ' + dateOf(task.created_at)))});
  }
  if (sources.includes('issues')) {
    const current = tasks.filter(task => task.kind === 'issue' && task.github_state === 'open' && (task.role_author || task.role_assigned));
    sections.push({title:'Current open issues', rows:current.map(task => aiRow(task,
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
    sections.push({title:'Contribution evidence',
      summary:[...counts].map(([type, count]) => `${type} ${count}`).join(' · '),
      rows:evidence.map(({item, event}) => aiRow({...item, url:event.url || item.url}, dateOf(event.date),
        event.title, event.roles?.join(', '), item.status))});
  }
  if (inbox) {
    if (currentAccount && inbox.username !== currentAccount) throw Error('Refresh the notification inbox for the current account.');
    const items = inbox.items.filter(item => inDates(item.updated_at));
    sections.push({title:'Recent notifications', summary:`Current inbox unread total ${inbox.unread}. Workdesk supplies up to 200 inbox items.`,
      rows:items.map(item => aiRow(item, dateOf(item.updated_at), item.unread ? 'Unread' : 'Read', item.reason))});
  }
  if (sources.includes('completed')) {
    const completed = tasks.filter(task => task.source === 'manual' ? task.local_status === 'done'
      : ['merged','closed','closed_unknown'].includes(task.github_state)).filter(task => inDates(task.closed_at))
      .sort((a, b) => Date.parse(b.closed_at) - Date.parse(a.closed_at));
    sections.push({title:'Completed work', rows:completed.map(task => aiRow(task,
      dateOf(task.closed_at), task.kind, task.source === 'manual' ? 'Done' : task.github_state))});
  }
  const last = data.runs.find(run => run.finished_at && ['success','limited','partial'].includes(run.status));
  const header = [
    `Workdesk date range ${range.start} – ${range.end} (${workspaceTimeZoneLabel(zone, data.settings)}).`,
    dailySnapshot ? `Daily Work hours ${range.from}–${range.to}.` : '',
    'Open PRs and issues are current snapshots when included.',
    last ? `Last GitHub sync ${last.finished_at} (${last.status}). Coverage depends on local sync history.`
      : 'No completed GitHub sync is recorded. Only available local records are shown.',
  ].filter(Boolean).join('\n');
  const budget = Math.floor(37_000 / Math.max(sections.length, 1));
  return [header, ...sections.map(({title, rows, summary}) => aiContextSection(title, rows, budget, summary))].join('\n\n');
}
