const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const daily = vm.createContext({});
for (const file of ['time-zone.js', 'daily-work.js']) {
  vm.runInContext(fs.readFileSync(path.join(__dirname, '../static', file), 'utf8'), daily);
}

function task(number, extra = {}) {
  return {id:'gh:example/demo#' + number, source:'github', kind:'pr', title:'Example ' + number, github_state:'open',
    url:'https://github.com/example/demo/pull/' + number, role_author:true,
    created_at:'2026-11-25T00:00:00Z', ...extra};
}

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

test('Under Review requires an in-range request or a recent opening while awaiting review', () => {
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
    ['Example 5','2026-12-02','07:10','Ready for review'],
    ['Example 6','2026-12-02','08:00','Opened · review request date unavailable'],
  ]);
  assert.deepEqual(Array.from(underReview().find(item => item.number === '6').reviewers), ['undated-new']);
  assert.equal(underReview({start:'2026-12-01'})[0].title, 'Example 1');
  assert.equal(underReview({end:'2026-12-03'}).at(-1).title, 'Example 4');
});

test('manual timestamps keep their instant when viewed in another time zone', () => {
  const timestamp = daily.dateTimeInWorkspace('2026-12-02T07:30', 'Australia/Melbourne');
  assert.equal(timestamp, '2026-12-01T20:30:00Z');
  assert.equal(daily.workspaceTimeParts(timestamp, 'Asia/Singapore').time, '04:30:00');
  assert.equal(daily.workspaceTimeParts(timestamp, 'America/New_York').day, '2026-12-01');
  assert.throws(() => daily.dateTimeInWorkspace('2026-10-04T02:30', 'Australia/Melbourne'), /does not exist/);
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
