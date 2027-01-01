const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const daily = vm.createContext({});
for (const file of ['time-zone-cities.js', 'time-zone.js', 'daily-work.js']) {
  vm.runInContext(fs.readFileSync(path.join(__dirname, '../static', file), 'utf8'), daily);
}

function task(number, extra = {}) {
  return {id:'gh:example/demo#' + number, source:'github', kind:'pr', title:'Example ' + number, github_state:'open',
    url:'https://github.com/example/demo/pull/' + number, role_author:true,
    created_at:'2026-11-25T00:00:00Z', ...extra};
}

test('an unavailable PR keeps its original activity without claiming an active request', () => {
  const item = task(1);
  const data = {settings:{workspace_timezone:'UTC',last_synced_user:'fixture'},tasks:[item],contributions:{username:'fixture'},
    pr_readiness:{[item.id]:{unavailable:true,missing_since:'2026-12-09T00:00:00Z'}}};
  const range = {start:'2026-11-25',end:'2026-11-26',from:'00:00',to:'23:59'};
  const saved = {entries:[], review_requests:{[item.id]:[{name:'reviewer',timestamp:item.created_at}]}};
  const report = daily.dailyWorkReport(data, range, saved, new Date('2026-11-26T01:00:00Z'));
  assert.equal(report.sections[0].items.length,1);
  assert.equal(report.sections[1].items.length,0);
});

test('Daily Work filters review requests, completed activity and manual items by their own dates', () => {
  const data = {
    settings:{workspace_timezone:'Australia/Melbourne', last_synced_user:'Fixture'},
    tasks:[
      task(1, {kind:'issue', url:'https://github.com/example/demo/issues/1', github_state:'closed',
        closed_at:'2026-12-01T20:00:00Z'}),
      task(2, {github_state:'merged', closed_at:'2026-12-02T05:00:00Z'}),
      task(3, {created_at:'2026-12-01T19:59:00Z'}),
      task(4, {created_at:'2026-12-01T22:00:00Z'}),
      task(5, {role_author:false,role_review:true}),
      task(6, {role_author:false,role_review:true,is_draft:true}),
      task(8),
      task(9, {role_author:false,role_review:true,title:'Undated pending request'}),
    ],
    contributions:{username:'fixture',items:[
      {...task(4),kind:'pr',status:'Awaiting review',evidence:[]},
      {...task(7),kind:'pr',evidence:[
        {type:'comment', title:'Commented on the conversation', date:'2026-12-01T22:00:00Z',
          url:task(7).url + '#issuecomment-22'},
        {type:'review', title:'Review: commented', date:'2026-12-02T03:00:00Z',
          url:task(7).url + '#pullrequestreview-27'},
        {type:'review', title:'Review: approved', date:'2026-12-02T02:00:00Z',
          url:task(7).url + '#pullrequestreview-30'},
      ]},
    ]},
  };
  const entries = [
    {id:'manual:1',title:'Plan the release',timestamp:'2026-12-01T21:00:00Z',status:'doing'},
    {id:'manual:2',title:'Evening notes',timestamp:'2026-12-02T08:01:00Z',status:'todo'},
  ];
  const range = {start:'2026-12-01',end:'2026-12-02',from:'07:00',to:'19:00'};
  const now = new Date('2026-12-02T06:30:00Z');
  const saved = {entries, review_requests:{
    'gh:example/demo#4':[{name:'reviewer-one',timestamp:'2026-12-02T01:00:00Z'},
      {name:'earlier-teammate',timestamp:'2026-11-25T01:00:00Z'}],
    'gh:example/demo#5':[{name:'fixture',timestamp:'2026-12-01T23:00:00Z'}],
    'gh:example/demo#6':[{name:'fixture',timestamp:'2026-12-01T23:00:00Z'}],
    'gh:example/demo#8':[{name:'old-reviewer',timestamp:'2026-11-01T23:00:00Z'}],
  }};
  const report = daily.dailyWorkReport(data, range, saved, now);
  assert.equal(report.sections[0].items.map(item => item.description).join(', '),
    'Issue closed, , Review, Merged');
  assert.equal(report.sections[1].items.map(item => item.title).join(','), 'Example 4');
  assert.equal(report.sections[2].items.map(item => item.title).join(','), 'Example 5,Undated pending request');
  const all = daily.dailyFilteredSections(report, 'all');
  const markdown = daily.dailyWorkMarkdown(report, all);
  assert.match(markdown, /^## 2026-12-01 – 2026-12-02/);
  assert.match(markdown, /- \[-\] Personal — Plan the release — 2026-12-02 08:00/);
  assert.match(markdown, /- \[x\] example\/demo — \[Example 7\].*#pullrequestreview-27.* — Review/);
  assert.match(markdown, /Waiting review — Reviewers: earlier-teammate, reviewer-one/);
  assert.match(markdown, /### To Review\n\n- \[ \] example\/demo/);
  assert.doesNotMatch(markdown, /Evening notes|comment-22|approved|@reviewer-one|Example [368]/);
  const open = daily.dailyFilteredSections(report, 'outstanding');
  assert.equal(open[0].items.map(item => item.title).join(','), 'Plan the release');
  const narrower = daily.dailyWorkReport(data, {...range,start:'2026-12-01',end:'2026-12-01'}, saved, now);
  assert.equal(narrower.sections[0].items.length, 0);
  assert.equal(narrower.sections[1].items.length, 0);
  assert.equal(narrower.sections[2].items.length, 0);
  const doneOnly = daily.dailyFilteredSections(report, 'done');
  assert.equal(doneOnly[1].items.length, 1);
  assert.equal(doneOnly[2].items.length, 2);
});

test('Under Review requires a dated pending request inside the selected window', () => {
  const data = {
    settings:{workspace_timezone:'Australia/Melbourne', last_synced_user:'fixture'},
    tasks:[
      task(1),
      task(2),
      task(3),
      task(4),
      task(5, {created_at:'2026-12-01T20:10:00Z'}),
      task(6, {created_at:'2026-12-01T21:00:00Z'}),
      task(7),
    ],
    contributions:{username:'fixture', items:[{...task(5), status:'Awaiting review'}]},
  };
  const saved = {review_requests:{
    'gh:example/demo#1':[{name:'previous-day',timestamp:'2026-12-01T06:30:00Z'}],
    'gh:example/demo#2':[{name:'in-hours',timestamp:'2026-12-01T20:00:00Z'}],
    'gh:example/demo#3':[{name:'outside-hours',timestamp:'2026-12-02T08:01:00Z'}],
    'gh:example/demo#4':[{name:'next-day',timestamp:'2026-12-02T20:00:00Z'}],
    'gh:example/demo#6':[{name:'undated-new',timestamp:null}],
    'gh:example/demo#7':[{name:'undated-old',timestamp:null}],
  }};
  const range = {start:'2026-12-02', end:'2026-12-02', from:'07:00', to:'19:00'};
  const now = new Date('2026-12-03T05:00:00Z');
  const underReview = (dates = {}) => daily.dailyWorkReport(data, {...range,...dates}, saved, now).sections[1].items;
  assert.deepEqual(Array.from(underReview(), item => [item.title,item.day,item.time,item.description]), [
    ['Example 2','2026-12-02','07:00','Waiting review'],
  ]);
  assert.equal(underReview({start:'2026-12-01'})[0].title, 'Example 1');
  assert.equal(underReview({end:'2026-12-03'}).at(-1).title, 'Example 4');
});

test('verified approval requirements and requested reviewers are reported separately', () => {
  const data = {
    settings:{workspace_timezone:'Australia/Melbourne',last_synced_user:'fixture'},
    tasks:Array.from({length:6}, (_,index) => task(index + 1, {
      created_at:'2026-12-01T23:00:00Z', last_seen_at:'2026-12-02T00:00:00Z',
    })),
    contributions:{username:'fixture', items:[{...task(1), status:'Awaiting review'}]},
  };
  const readiness = (review, pending_reviews, extra = {}) => ({
    checked_at:'2026-12-02T01:00:00Z', data:{state:'OPEN',draft:false,review,pending_reviews}, ...extra,
  });
  data.pr_readiness = {
    'gh:example/demo#1':readiness(null, 0),
    'gh:example/demo#2':readiness('REVIEW_REQUIRED', 0),
    'gh:example/demo#3':readiness('APPROVED', 0),
    'gh:example/demo#4':readiness('APPROVED', 1),
    'gh:example/demo#5':readiness('REVIEW_REQUIRED', 0, {checked_at:'2026-12-01T23:59:00Z'}),
    'gh:example/demo#6':readiness(null, 1, {data:{state:'MERGED', pending_reviews:1}}),
  };
  const request = {name:'sample-reviewer',timestamp:'2026-12-02T00:10:00Z'};
  const saved = {review_requests:Object.fromEntries([2,3,4,5,6].map(number => [task(number).id, [request]]))};
  const range = {start:'2026-12-02',end:'2026-12-02',from:'07:00',to:'19:00'};
  const report = daily.dailyWorkReport(data, range, saved, new Date('2026-12-02T06:30:00Z'));
  const items = title => Array.from(report.sections.find(section => section.title === title).items, item => item.number);
  assert.deepEqual(items('Under Review'), ['4','5']);
  assert.deepEqual(items('Awaiting Reviewer'), ['2']);
  assert.ok(items("Today's Work").includes('1'));
  const markdown = daily.dailyWorkMarkdown(report, report.sections);
  assert.match(markdown, /Approval required · No reviewer requested/);
  assert.match(markdown, /Waiting review — Reviewers: sample-reviewer/);
});

test('manual timestamps keep their instant when viewed in another time zone', () => {
  const timestamp = daily.dateTimeInWorkspace('2026-12-02T07:30', 'Australia/Melbourne');
  assert.equal(timestamp, '2026-12-01T20:30:00Z');
  assert.equal(daily.workspaceTimeParts(timestamp, 'Asia/Singapore').time, '04:30:00');
  assert.equal(daily.workspaceTimeParts(timestamp, 'America/New_York').day, '2026-12-01');
  assert.throws(() => daily.dateTimeInWorkspace('2026-10-04T02:30', 'Australia/Melbourne'), /does not exist/);
});

test('weekly presets use Monday through Sunday in the workspace time zone across DST and year boundaries', () => {
  const data = {settings:{workspace_timezone:'Australia/Melbourne'}, tasks:[]};
  const hours = {from:'08:00',to:'17:30'};
  const range = (preset, timestamp) => {
    const {start, end, from, to} = daily.dailyWorkReport(data, {preset,...hours}, null, new Date(timestamp));
    return [start,end,from,to];
  };
  // Sunday UTC, already Monday in Melbourne after the spring DST change.
  assert.deepEqual(range('this-week','2026-10-04T13:30:00Z'), ['2026-10-05','2026-10-11','08:00','17:30']);
  assert.deepEqual(range('last-week','2026-10-04T13:30:00Z'), ['2026-09-28','2026-10-04','08:00','17:30']);
  assert.deepEqual(range('this-week','2026-12-31T23:00:00Z'), ['2026-12-28','2027-01-03','08:00','17:30']);
});

test('weekly Markdown keeps work statuses together and shows review queues and dependency blockers', () => {
  const data = {
    settings:{workspace_timezone:'Australia/Melbourne',last_synced_user:'fixture'},
    tasks:[
      task(1, {github_state:'merged', closed_at:'2026-11-26T00:00:00Z', title:'Shipped upstream release'}),
      task(2, {github_state:'merged', closed_at:'2026-12-01T00:00:00Z', title:'Opened last week, merged later'}),
      task(3, {created_at:'2026-11-10T00:00:00Z', title:'Blocked release'}),
      task(4, {title:'Pending collaborator review'}),
      task(5, {title:'Pending my review', role_author:false,role_review:true}),
      task(6, {created_at:'2026-12-01T00:00:00Z', title:'Opened after range'}),
    ],
    contributions:{username:'fixture',items:[{...task(7),evidence:[
      {type:'review',date:'2026-11-26T02:00:00Z',url:task(7).url + '#pullrequestreview-27'},
      {type:'comment',date:'2026-11-26T03:00:00Z',url:task(7).url + '#issuecomment-100'},
    ]}]},
    pr_dependencies:{
      'gh:example/demo#3':[
        {url:'https://github.com/example/upstream/pull/25',state:'OPEN'},
        {url:'https://github.com/example/libraries/pull/5',state:'CLOSED'},
        {url:'https://github.com/example/another/pull/26',state:'MERGED'},
        {url:'https://github.com/Example/Demo/pull/44',state:'OPEN'},
      ],
      'gh:example/demo#6':[{url:'https://github.com/example/upstream/pull/27',state:'OPEN'}],
    },
  };
  const saved = {entries:[
    {id:'manual:1',title:'Sent release notes',timestamp:'2026-11-27T01:00:00Z',status:'done'},
    {id:'manual:2',title:'Prepare team demo',timestamp:'2026-11-27T01:00:00Z',status:'doing'},
  ], review_requests:{
    'gh:example/demo#4':[{name:'collaborator',timestamp:'2026-11-27T00:00:00Z'}],
    'gh:example/demo#5':[{name:'fixture',timestamp:'2026-11-10T00:00:00Z'}],
  }};
  const range = {preset:'last-week',from:'07:00',to:'19:00'};
  const report = daily.dailyWorkReport(data, range, saved, new Date('2026-12-02T06:30:00Z'));
  const markdown = daily.dailyWorkMarkdown(report, report.sections);
  assert.match(markdown, /^## Weekly Work Report · 2026-11-23 – 2026-11-29/);
  const [work, underReview, toReview, blockers] = Array.from(report.sections);
  assert.equal(work.title, 'Work in This Range');
  assert.ok(work.items.some(item => item.description === 'Merged' && item.status === 'done'));
  assert.ok(work.items.some(item => item.description === 'Review' && item.status === 'done'));
  assert.match(markdown, /- \[x\] Personal — Sent release notes/);
  assert.equal(work.items.find(item => item.number === '2').status, 'doing');
  assert.match(markdown, /- \[-\] Personal — Prepare team demo/);
  assert.equal(underReview.items[0].reviewers[0], 'collaborator');
  assert.equal(toReview.items[0].title, 'Pending my review');
  assert.equal(blockers.items.length, 1);
  assert.match(markdown, /\[example\/upstream#25\]\(https:\/\/github.com\/example\/upstream\/pull\/25\) — Waiting for merge/);
  assert.match(markdown, /example\/libraries#5.* — Closed without merge/);
  assert.doesNotMatch(markdown, /### Completed|### Other Work|issuecomment-100|another#26|Demo#44|Opened after range/);
  const doneOnly = daily.dailyFilteredSections(report, 'done');
  assert.equal(doneOnly[0].title, work.title);
  assert.ok(doneOnly[0].items.every(item => item.status === 'done'));
  assert.equal(doneOnly.at(-1).items.length, 1);
});

test('China standard time uses the Harbin label for saved Shanghai and Harbin settings', () => {
  const now = new Date('2026-12-01T17:00:00Z');
  for (const workspace_timezone of ['Asia/Shanghai', 'Asia/Harbin']) {
    const report = daily.dailyWorkReport({settings:{workspace_timezone}, tasks:[]}, null, null, now);
    assert.equal(report.today, '2026-12-02');
    assert.equal(daily.workspaceTimeParts(now, report.zone).time, '01:00:00');
    assert.match(daily.dailyWorkMarkdown(report, report.sections), /07:00–19:00 · Asia\/Harbin/);
  }
});

test('the offline picker finds capitals and regional cities with their distinct clock rules', () => {
  const catalog = daily.workspaceZoneCatalog();
  assert.deepEqual(Array.from(catalog.slice(0,2), group => group.region), ['Asia','Europe']);
  const countries = Object.fromEntries(Array.from(catalog, group => [group.region, group.cities]));
  const zones = Object.fromEntries(countries.Oceania.filter(city => city.label.startsWith('Australia / '))
    .map(city => [city.label.split(' / ')[1], city.zone]));
  assert.equal(zones.Canberra, 'Australia/Sydney');
  assert.equal(zones.Melbourne, 'Australia/Melbourne');
  assert.equal(zones.Perth, 'Australia/Perth');
  assert.equal(zones.Sydney, 'Australia/Sydney');
  assert.equal(daily.findWorkspaceCity(catalog, zones.Sydney, 'Australia / Canberra').label, 'Australia / Canberra');
  assert.equal(daily.findWorkspaceCity(catalog, 'Asia/Shanghai').label, 'China / Harbin');
  assert.equal(daily.findWorkspaceCity(catalog, 'Asia/Shanghai', 'China / Beijing').label, 'China / Beijing');
  const instant = '2026-12-02T00:00:00Z';
  assert.equal(daily.workspaceTimeParts(instant, zones.Melbourne).time, '11:00:00');
  assert.equal(daily.workspaceTimeParts(instant, zones.Perth).time, '08:00:00');
  assert.equal(daily.workspaceTimeParts(instant, zones.Adelaide).time, '10:30:00');
  const data = {settings:{workspace_timezone:zones.Canberra,workspace_timezone_location:'Australia / Canberra'}, tasks:[]};
  const report = daily.dailyWorkReport(data, null, null, new Date(instant));
  assert.match(daily.dailyWorkMarkdown(report, report.sections), /Australia \/ Canberra/);
});

test('DeskMate keeps a large Daily Work section, distinguishes reviews and respects hours', async () => {
  const timestamp = '2025-12-12T09:30:00Z';
  const items = Array.from({length:120}, (_, i) => task(i+1, {account_roles:['author'], title:'Example '.repeat(12),
    created_at:timestamp, closed_at:timestamp, github_state:'merged'}));
  const data = {settings:{workspace_timezone:'UTC',last_synced_user:'fixture',hide_private_repositories:true},
    tasks:items, repositories:['example/demo'], runs:[], contributions:{username:'fixture',items:[
      {...task(121), evidence:[{type:'review',date:timestamp,url:task(121).url+'#pullrequestreview-1'}]},
    ]}};
  const ctx = vm.createContext({URL, URLSearchParams, request:async () => ({username:'fixture',entries:[
    {id:'day', title:'Morning',timestamp,status:'doing'},
    {id:'night',title:'Evening',timestamp:'2025-12-12T22:00:00Z',status:'doing'},
  ]})});
  for (const file of ['time-zone-cities.js','time-zone.js','daily-work.js','ai-context.js']) {
    vm.runInContext(fs.readFileSync(path.join(__dirname, '../static', file), 'utf8'), ctx);
  }
  const range = {start:'2025-12-01',end:'2025-12-31',from:'07:00',to:'19:00'};
  const context = await ctx.buildAIContext(data, ['daily'], range);
  assert.match(context, /Completed work = 120/);
  assert.match(context, /Reviews submitted = 1/);
  assert.match(context, /In progress = 1/);
  assert.match(context, /pullrequestreview-1/);
  assert.doesNotMatch(context, /Evening|Showing \d+ records/);
  assert.ok(context.length < 40000);
  await assert.rejects(ctx.buildAIContext({...data,tasks:[],repositories:[]}, ['prs'], range), /No public work/);
});

test('Daily Work summary counts a PR once across days but preserves separate review activity', () => {
  const ctx = vm.createContext({});
  vm.runInContext(fs.readFileSync(path.join(__dirname, '../static/ai-context.js'),'utf8'), ctx);
  const item = {id:'work:demo', key:'demo', link:task(1).url, title:'Initial work', status:'doing'};
  const entries = [item, {...item, title:'Final work', status:'done'}, {...item,id:'reviewed:demo',status:'done'}];
  const report = {start:'2026-12-01',end:'2026-12-31',from:'07:00',to:'19:00',zoneLabel:'UTC',
    sections:[{items:entries},{items:[]},{items:[{...item,id:'to-review:demo'}]}]};
  const {groups} = ctx.aiDailySummary(report);
  assert.equal(groups.completed.count, 1);
  assert.equal(groups.completed.examples[0].title, 'Final work');
  assert.equal(groups.doing.count, 0);
  assert.equal(groups.reviewed.count, 1);
  assert.equal(groups.requested.count, 1);
  assert.equal(entries.length, 3);
});

test('DeskMate scopes roles to the synced account and preserves mixed manual attachments', async () => {
  const ctx = vm.createContext({URL, URLSearchParams});
  for (const file of ['time-zone-cities.js','time-zone.js','ai-context.js']) {
    vm.runInContext(fs.readFileSync(path.join(__dirname, '../static', file),'utf8'), ctx);
  }
  const data = {settings:{workspace_timezone:'UTC',last_synced_user:'sample'}, runs:[],
    contributions:{username:'sample'}, tasks:[
      task(1, {account_roles:['review']}), task(2, {account_roles:['author'],is_draft:true}), task(3),
      {source:'manual',local_status:'done',closed_at:'2026-12-02T00:00:00Z',title:'Manual item'}]};
  const range = {start:'2026-12-01',end:'2026-12-31'};
  let snapshot;
  const text = await ctx.buildAIContext(data,['prs','completed'],range, value => {snapshot=value;});
  assert.match(text, /Manual item/);
  assert.match(text, /Saved GitHub account @sample/);
  assert.equal(ctx.aiWorkSnapshot(snapshot,null,['prs','completed'],range),'');
  const {groups} = JSON.parse(ctx.aiWorkSnapshot(snapshot,'prs',['prs'],range));
  assert.equal(groups.prs.length,1);
  assert.equal(groups.prs[0].draft,true);
  assert.match(groups.prs[0].url,/pull\/2$/);
  assert.match(groups.reviews[0].url,/pull\/1$/);
  assert.ok(!text.includes('Example 3'));
});

test('DeskMate separates actual completions from opening events and unmerged closures', () => {
  const ctx = vm.createContext({});
  vm.runInContext(fs.readFileSync(path.join(__dirname, '../static/ai-context.js'),'utf8'), ctx);
  const items = ['Opened PR','Merged','Closed without merge','Opened issue','Issue closed','PR closed'].map((description,i) => ({
    id:'work:'+i, key:'item-'+(i===1 ? 0 : i), day:'2026-12-03', title:'Example '+i, status:'done', description
  }));
  const result = ctx.aiDailySummary({start:'2026-12-01',end:'2026-12-31',from:'07:00',to:'19:00',
    zoneLabel:'UTC',sections:[{items}]});
  assert.equal(result.groups.completed.count,2);
  assert.equal(result.merged,1);
  assert.equal(result.issues,1);
  assert.equal(result.groups.opened.count,1);
  assert.equal(result.groups.closed.count,2);
});
