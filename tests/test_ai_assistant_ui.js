const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const assistant = fs.readFileSync(path.join(__dirname, '../static/ai-assistant.js'), 'utf8');

function chatHarness(request, writeText) {
  const elements = new Map();
  const get = id => {
    if (!elements.has(id)) elements.set(id, {value:'', querySelectorAll:() => [], replaceChildren() {}, setAttribute(name, value) { this[name] = value; }});
    return elements.get(id);
  };
  const messages = [];
  get('ai-send').firstChild = {};
  get('ai-prompt').disabled = false;
  const context = vm.createContext({
    crypto:require('node:crypto').webcrypto,
    $:get, request, aiRecording:false, state:{data:{}}, showAIVoice() {},
    navigator:{clipboard:{writeText}}, URL, clearTimeout, setTimeout:() => {},
    buildAIContext:async () => [],
  });
  vm.runInContext(assistant, context);
  vm.runInContext(`aiPanel.settings = {provider:'compatible',
    providers:{compatible:{connection:'test', model:'test-model'}}}`, context);
  context.aiStatus = () => {};
  context.appendAIMessage = (role, text) => {
    const message = {role,text};
    messages.push(message);
    return {remove:() => messages.splice(messages.indexOf(message), 1)};
  };
  return {context, prompt:get('ai-prompt'), setDraft:context.setAIPrompt, get, show:context.showAIChat, copy:context.copyAIChat,
    send:() => context.sendAIMessage({preventDefault() {}}), messages};
}

function exampleHarness() {
  const chat = chatHarness(() => assert.fail('Choosing an example should not send a message'));
  const {context, get, prompt} = chat;
  vm.runInContext(fs.readFileSync(path.join(__dirname, '../static/ai-context.js'),'utf8'), context);
  const sources = ['daily','prs','issues','contributions','notifications','completed'].map(value => ({value}));
  get('ai-context-options').querySelectorAll = selector =>
    selector === 'input:checked' ? sources.filter(source => source.checked) : sources;
  get('ai-work-item-toggle').setAttribute = () => {};
  get('ai-send').firstChild = {};
  context.renderAISources = () => {};
  context.window = {confirm:() => assert.fail('Unexpected draft replacement')};
  prompt.focus = () => { chat.focused = true; };
  return chat;
}

test('examples fill an editable draft and select only the matching Workdesk sources', () => {
  const html = fs.readFileSync(path.join(__dirname, '../static/index.html'), 'utf8');
  const [visible, more] = html.split('<details id="ai-more-examples">');
  const keys = markup => Array.from(markup.matchAll(/data-ai-starter="([^"]+)"/g), match => match[1]);
  assert.deepEqual(keys(visible), ['daily','prs','notifications']);
  assert.deepEqual(keys(more), ['reviews','issues','standup']);
  const chat = exampleHarness();
  const {context, get, prompt} = chat;
  context.state.view = 'daily-work';
  context.dailyView = {report:{start:'2026-12-01',end:'2026-12-04',from:'08:00',to:'17:00'}};
  const examples = {daily:['daily'], prs:['prs'], notifications:['notifications'], reviews:['prs'],
    issues:['issues'], standup:['daily']};
  for (const [key, expected] of Object.entries(examples)) {
    chat.focused = false;
    get('ai-start-date').value = '';
    context.applyAIStarter(key);
    assert.equal(chat.focused, true);
    assert.ok(prompt.value.trim());
    assert.deepEqual(Array.from(vm.runInContext('aiSources()', context)), expected);
    assert.equal(get('ai-start-date').value, expected.includes('daily') ? '2026-12-01' : '');
  }
  assert.deepEqual(chat.messages, []);
  get('ai-more-examples').open = true;
  chat.show(null);
  assert.equal(get('ai-more-examples').open, false);
  assert.equal(get('ai-transcript').scrollTop, 0);
});

test('date and daily hour inputs are visible outside the optional source list', () => {
  const html = fs.readFileSync(path.join(__dirname, '../static/index.html'),'utf8');
  const filters = html.split('<fieldset id="ai-filters"')[1].split('</fieldset>')[0];
  const [range, more] = filters.split('<div id="ai-context" hidden>');
  assert.ok(more.includes('id="ai-context-options"'));
  for (const id of ['ai-start-date','ai-end-date','ai-from-time','ai-to-time']) {
    assert.ok(range.includes('id="' + id + '"'));
  }
  assert.ok(!range.includes('type="checkbox"'));
});

test('Daily Work and Auto switch sources without resetting an edited range or enabling optional lookups', () => {
  const {context, get} = exampleHarness();
  context.state.view = 'daily-work';
  context.dailyView = {report:{start:'2026-12-01',end:'2026-12-31',from:'07:00',to:'19:00'}};
  vm.runInContext('aiPanel.rangeEdited=true',context);
  context.setAIRange({start:'2026-12-06',end:'2026-12-10',from:'11:00',to:'15:00'});
  context.applyAIStarter('daily');
  assert.equal(context.aiRange().start,'2026-12-06');
  assert.equal(context.aiRange().from,'11:00');
  assert.deepEqual(Array.from(vm.runInContext('aiSources()', context)),['daily']);
  get('ai-auto-lookup').checked = get('ai-zulip-search').checked = true;
  context.showAISourceOptions(true);
  context.selectAISources([]);
  assert.deepEqual(Array.from(vm.runInContext('aiSources()', context)),[]);
  assert.equal(get('ai-context').hidden,true);
  assert.equal(get('ai-auto-lookup').checked,false);
  assert.equal(get('ai-zulip-search').checked,false);
});

test('cancelling an example leaves edited text, dictation and selected sources intact', () => {
  const {context, prompt, setDraft} = exampleHarness();
  context.applyAIStarter('reviews');
  const edited = prompt.value + ' Include team requests.';
  setDraft(edited, true);
  context.window.confirm = () => false;
  context.applyAIStarter('issues');
  assert.equal(prompt.value, edited);
  assert.equal(vm.runInContext('aiPanel.dictatedDraft', context), true);
  assert.deepEqual(Array.from(vm.runInContext('aiSources()', context)), ['prs']);
  context.window.confirm = () => true;
  context.applyAIStarter('issues');
  assert.notEqual(prompt.value, edited);
  assert.deepEqual(Array.from(vm.runInContext('aiSources()', context)), ['issues']);
});

test('History explains the public-only filter even when no chats are visible', async () => {
  const {context, get} = chatHarness(async () => ({chats:[]}));
  context.state.data.settings = {hide_private_repositories:true};
  get('ai-history-toggle').setAttribute = () => {};
  context.cancelAIVoice = () => {};
  context.aiStatus = (id, text) => {get(id).textContent = text;};
  await context.toggleAIHistory();
  assert.equal(get('ai-history-privacy').hidden, false);
  assert.equal(get('ai-history-status').textContent, '');
  await context.toggleAIHistory();
  context.state.data.settings.hide_private_repositories = false;
  await context.toggleAIHistory();
  assert.equal(get('ai-history-privacy').hidden, true);
  assert.match(get('ai-history-status').textContent, /saved chats/);
});

test('phone chat shows the Mac model without connection controls or history deletion', async () => {
  const paths = [];
  const {context,get} = chatHarness(async path => {
    paths.push(path);
    if (path === '/api/ai/phone-model') return {provider:'compatible', ready:true, model:'Example', connection:'test'};
    return {chats:[{id:'sample',provider:'compatible',title:'Example'}]};
  });
  const data = context.state.data = {platform:'darwin', phone_access:{remote:true, chat:true}};
  context.renderAIDock(data);
  assert.equal(get('ai-dock').hidden, false);
  for (const id of ['ai-voice','ai-connections','ai-work-item-toggle']) assert.equal(get(id).hidden, true);
  context.renderAISources = () => {};
  await context.loadAISettings();
  assert.equal(context.aiReady(), true);
  assert.match(get('ai-connection-label').textContent, /Example/);
  get('ai-history-toggle').setAttribute = () => {};
  context.cancelAIVoice = () => {};
  context.formatTime = () => 'today';
  const rows = [];
  get('ai-history-list').append = row => rows.push(row);
  context.document = {createElement:() => ({append(){}})};
  await context.toggleAIHistory();
  assert.deepEqual(paths, ['/api/ai/phone-model','/api/ai/chats']);
  assert.equal(rows[0].className, 'ai-history-item');
  assert.equal(rows.length, 1);
});

test('phone sends ordinary chat turns without invoking desktop voice or work actions', async () => {
  const turns = [];
  const chat = chatHarness(async (path, options) => {
    assert.equal(path, '/api/ai/chat');
    turns.push(JSON.parse(options.body));
    return {reply:'Sample reply', chat_id:'sample'};
  });
  chat.context.state.data.phone_access = {remote:true, chat:true};
  delete chat.context.aiRecording;
  delete chat.context.showAIVoice;
  for (const text of ['First question', 'Follow up']) {
    chat.prompt.value = text;
    await chat.send();
  }
  assert.equal(turns[0].chat_id, null);
  assert.equal(turns[1].chat_id, 'sample');
  assert.equal(turns[1].revision, 2);
  assert.equal(turns[1].messages.length, 3);
  assert.equal(chat.prompt.value, '');
});

test('History confirms deletion and clears only the selected saved conversation after success', async () => {
  const chats = ['current', 'other'].map(id => ({id, title:id, updated_at:'today', provider:'compatible'}));
  const calls = [];
  let confirmed = false, fail = true;
  const {context, get, show, prompt} = chatHarness(async (path, options) => {
    if (path === '/api/ai/chats') return {chats};
    calls.push([path, options.method, JSON.parse(options.body)]);
    if (fail) throw Error('Chat changed');
  });
  const rows = [];
  const list = get('ai-history-list');
  list.append = row => rows.push(row);
  list.querySelectorAll = () => rows.flatMap(row => row.children);
  Object.defineProperty(list, 'childElementCount', {get:() => rows.length});
  get('ai-history-toggle').setAttribute = () => {};
  context.cancelAIVoice = () => {};
  context.formatTime = time => time;
  context.aiStatus = (id, text) => {get(id).textContent = text;};
  context.document = {createElement:() => ({
    setAttribute() {}, append(...children) {this.children = children;},
    remove() {rows.splice(rows.indexOf(this), 1);},
  })};
  context.window = {confirm:() => confirmed};
  show({...chats[0], connection:'test', messages:[{role:'user', content:'Question'}]});
  prompt.value = 'Unsent draft';
  await context.toggleAIHistory();
  const [current, other] = rows.map(row => row.children[1]);
  assert.equal(current.textContent, 'Delete');
  await current.onclick();
  assert.equal(calls.length, 0);
  confirmed = true;
  await current.onclick();
  assert.equal(get('ai-history-status').textContent, 'Chat changed');
  assert.equal(current.disabled, false);
  assert.equal(rows.length, 2);
  fail = false;
  await other.onclick();
  assert.deepEqual(calls.at(-1), ['/api/ai/chats/delete', 'POST', {chat_id:'other', updated_at:'today'}]);
  assert.equal(rows.length, 1);
  assert.equal(get('ai-copy-chat').disabled, false);
  await current.onclick();
  assert.equal(rows.length, 0);
  assert.equal(get('ai-copy-chat').disabled, true);
  assert.equal(get('ai-welcome').hidden, false);
  assert.equal(vm.runInContext('aiPanel.chat', context), null);
  assert.equal(prompt.value, 'Unsent draft');
});

test('Copy chat includes every saved turn in raw Markdown and excludes drafts and other chats', async () => {
  const copies = [];
  const chat = chatHarness(async () => ({reply:'**Done**'}), text => copies.push(text));
  chat.prompt.value = 'Start here';
  const sending = chat.send();
  assert.equal(chat.get('ai-copy-chat').disabled, true);
  await sending;
  assert.equal(chat.get('ai-copy-chat').disabled, false);
  chat.prompt.value = 'Unsent draft';
  await chat.copy();
  assert.equal(copies[0], '## You\n\nStart here\n\n## Assistant\n\n**Done**');
  assert.equal(chat.get('ai-copy-chat').textContent, 'Copied');

  const messages = Array.from({length:24}, (_, i) => ({
    role:i % 2 ? 'assistant' : 'user', content:'Message ' + i,
  }));
  messages[1].content = '```js\nconst value = 1;\n```';
  messages[23].content = 'A'.repeat(19000);
  const url = 'https://chat.example.test/#narrow/channel/2/topic/Test/near/42';
  messages[23].zulip_sources = [{url, sender:'Example', topic:'[Test]', quote:'First\nSecond'}];
  chat.show({messages});
  await chat.copy();
  assert.ok(copies[1].startsWith('## You\n\nMessage 0\n\n## Assistant\n\n' + messages[1].content));
  assert.equal(copies[1].match(/^## (You|Assistant)$/gm).length, 24);
  assert.ok(copies[1].includes(messages[23].content));
  assert.ok(copies[1].endsWith(`[Example · \\[Test\\]](<${url}>)\n\n> First\n> Second`));
  assert.doesNotMatch(copies[1], /Start here|Unsent draft/);
  chat.show(null);
  assert.equal(chat.get('ai-copy-chat').disabled, true);
  await chat.copy();
  assert.equal(copies.length, 2);
});

test('blocked clipboard selects the Markdown for manual copying and clears it on chat switch', async () => {
  const chat = chatHarness(null, async () => { throw Error('Clipboard blocked'); });
  const field = chat.get('ai-copy-markdown');
  let selected;
  field.focus = () => {};
  field.select = () => { selected = field.value; };
  chat.show({messages:[{role:'user', content:'**Question**'}]});
  await chat.copy();
  assert.equal(selected, '## You\n\n**Question**');
  assert.equal(chat.get('ai-copy-fallback').hidden, false);
  chat.show(null);
  assert.equal(field.value, '');
  assert.equal(chat.get('ai-copy-fallback').hidden, true);
});

test('the AI composer clears on Send before the provider replies', async () => {
  let reply;
  const provider = new Promise(resolve => { reply = resolve; });
  const chat = chatHarness((_path, options) => {
    assert.equal(JSON.parse(options.body).messages.at(-1).content, 'A message');
    return provider;
  });
  chat.prompt.value = '  A message\n';
  const sending = chat.send();
  assert.equal(chat.prompt.value, '');
  assert.deepEqual(chat.messages, [{role:'user',text:'A message'}]);
  reply({reply:'A response'});
  await sending;
  assert.equal(chat.prompt.value, '');
  assert.equal(chat.messages.at(-1).text, 'A response');
});

test('a failed AI send restores the original draft for retry', async () => {
  const chat = chatHarness(async () => { throw Error('Model unavailable'); });
  const draft = '  First line\nSecond line  ';
  chat.prompt.value = draft;
  await chat.send();
  assert.equal(chat.prompt.value, draft);
  assert.equal(chat.prompt.disabled, false);
  assert.deepEqual(chat.messages, []);
});

test('Shift+Enter submits the AI composer and leaves Enter and composition keys alone', () => {
  const submissions = [];
  const button = {disabled:false, form:{requestSubmit:submitter => submissions.push(submitter)}};
  const context = vm.createContext({$:() => button});
  vm.runInContext(assistant, context);
  const press = (options = {}) => {
    let prevented = false;
    context.sendAIWithShortcut({key:'Enter', shiftKey:true, ...options,
      preventDefault() { prevented = true; }});
    return prevented;
  };
  assert.equal(press({shiftKey:false}), false);
  assert.equal(press({isComposing:true}), false);
  assert.equal(press({keyCode:229}), false);
  assert.equal(press({ctrlKey:true}), false);
  assert.deepEqual(submissions, []);
  assert.equal(press(), true);
  assert.equal(press({repeat:true}), true);
  button.disabled = true;
  assert.equal(press(), true);
  assert.deepEqual(submissions, [button]);
});

test('dictation context stays with a retried draft and clears before the next message', async () => {
  const sent = [];
  const chat = chatHarness(async (_path, options) => {
    sent.push(JSON.parse(options.body).dictated);
    if (sent.length === 1) throw Error('Model unavailable');
    return {reply:'Reply'};
  });
  chat.setDraft('Report on the project I dictated.', true);
  await chat.send();
  assert.equal(chat.prompt.value, 'Report on the project I dictated.');
  await chat.send();
  chat.prompt.value = 'Typed follow-up.';
  await chat.send();
  assert.deepEqual(sent, [true, true, undefined]);
});

test('work requests go to the model and only a confirmed save refreshes Daily Work', async () => {
  const turns = [];
  const chat = chatHarness(async (path, options) => {
    turns.push(JSON.parse(options.body));
    return {reply:'Response', chat_id:'sample', daily_work_saved:turns.length === 2};
  });
  let refreshes = 0;
  chat.context.dailyView = {key:'old'};
  chat.context.renderDailyWork = () => { refreshes++; };
  for (const text of ['Add a work item for today: Run benchmarks', 'Please put that in my log']) {
    chat.setDraft(text);
    await chat.send();
    assert.equal(turns.at(-1).messages.at(-1).content, text);
    assert.equal('work_item' in turns.at(-1), false);
    assert.equal(refreshes, turns.length - 1);
  }
  assert.equal(chat.context.dailyView.key, '');
  assert.equal(chat.prompt.value, '');
});

test('AI work items require a quoted action by the selected handle and keep only supplied links', () => {
  const context = vm.createContext({});
  const dailyWork = fs.readFileSync(path.join(__dirname, '../static/daily-work.js'), 'utf8');
  vm.runInContext(dailyWork + '\n' + assistant, context);
  const evidence = '@owner will prepare the release notes.';
  const other = '@owner-team will run the benchmarks.';
  const source = 'https://github.com/Example/Project/issues/123';
  const notes = evidence + ' ' + source + '\n' + other;
  const good = {evidence, title:'Prepare release notes', status:'todo', url:source};
  const reply = JSON.stringify([
    good, good,
    {...good, evidence:other, title:'Run benchmarks'},
    {...good, evidence:'@owner will push a release.', title:'Push release'},
    {...good, title:'Draft the changelog', url:'https://github.com/example/project/issues/999'},
  ]);
  const items = context.parseAIWorkItems(reply, notes, 'owner');
  assert.equal(items.length, 2);
  assert.equal(items[0].title, good.title);
  assert.equal(items[0].url, source.toLowerCase());
  assert.equal(items[1].url, '');
});

test('the Markdown view recognizes formatted text and keeps other formats out of the toggle', () => {
  const markdownit = require('../static/vendor/markdown-it.min.js');
  const context = vm.createContext({markdownit});
  vm.runInContext(fs.readFileSync(path.join(__dirname, '../static/ai-markdown.js'), 'utf8'), context);
  const render = context.aiMessageMarkdown;
  assert.equal(render('Plain text\nwith a newline.'), null);
  assert.equal(render('{"title":"**literal**"}'), null);
  assert.equal(render('<section><b>HTML</b></section>'), null);
  assert.equal(render('---\nname: example\nactive: true'), null);
  assert.equal(render('\x60\x60\x60json\n{"name":"example"}\n\x60\x60\x60').switchable, false);
  const fencedReply = render('\x60\x60\x60markdown\n## Weekly update\n\n- [x] Finished\n\x60\x60\x60');
  assert.equal(fencedReply.switchable, true);
  assert.match(fencedReply.html, /<h2>Weekly update<\/h2>/);
  assert.match(fencedReply.html, /<input type="checkbox"[^>]*checked>/);
  assert.doesNotMatch(fencedReply.html, /language-markdown/);
  const markdown = render('## Update\n\n- [x] Complete\n\n [Work](https://example.net/)'
    + ' [Unsafe](javascript:alert(1)) ![Alt text](https://example.net/img)\n\n<script>unsafe</script>');
  assert.equal(markdown.switchable, true);
  assert.match(markdown.html, /<h2>Update<\/h2>/);
  assert.match(markdown.html, /<input type="checkbox"[^>]*checked>/);
  assert.match(markdown.html, /href="https:\/\/example\.net\/"[^>]*rel="noopener noreferrer"/);
  assert.match(markdown.html, /Alt text/);
  assert.doesNotMatch(markdown.html, /href="javascript:|<script\b|<img\b/i);
});

test('Ctrl+A and Command+A select only the draft or the current chat transcript', () => {
  let selected;
  const prompt = {select() { selected = this; }};
  const messages = {};
  const message = {matches:() => false};
  const context = vm.createContext({
    $: id => ({'ai-prompt':prompt, 'ai-messages':messages})[id],
    window: {getSelection:() => ({selectAllChildren(node) { selected = node; }})},
  });
  vm.runInContext(assistant, context);
  const press = (target, modifiers) => {
    selected = undefined;
    let prevented = false;
    context.selectAIChatText({target, key:'a', ctrlKey:false, metaKey:false, ...modifiers,
      preventDefault() { prevented = true; }});
    return {selected, prevented};
  };
  for (const modifiers of [{ctrlKey:true}, {metaKey:true}]) {
    assert.deepEqual(press(prompt, modifiers), {selected:prompt, prevented:true});
    assert.deepEqual(press(message, modifiers), {selected:messages, prevented:true});
    assert.deepEqual(press({matches:() => true}, modifiers), {selected:undefined, prevented:false});
    assert.deepEqual(press(message, {...modifiers, shiftKey:true}), {selected:undefined, prevented:false});
  }
});

test('Zulip adds a lookup option without replacing GitHub or Workdesk', () => {
  const {context, get, show} = chatHarness();
  context.setAIZulipConnection('test');
  assert.equal(get('ai-zulip-option').hidden, false);
  assert.doesNotMatch(get('ai-lookup-options').textContent, /Zulip/);
  get('ai-zulip-search').checked = true;
  context.showAIZulipNote();
  assert.match(get('ai-lookup-options').textContent, /Public GitHub, Workdesk, Zulip/);
  assert.equal(get('ai-zulip-note').hidden, false);
  show(null);
  assert.equal(get('ai-zulip-search').checked, false);
  assert.doesNotMatch(get('ai-lookup-options').textContent, /Zulip/);
  context.setAIZulipConnection(null);
  assert.equal(get('ai-zulip-option').hidden, true);
});

test('lookup labels reflect only the current reply and leave older history unlabeled', () => {
  const {context} = chatHarness();
  assert.equal(context.aiReplyLabel(undefined), 'Assistant');
  assert.match(context.aiReplyLabel([]), /No new lookup/);
  assert.match(context.aiReplyLabel(['github', 'zulip']), /Public GitHub \+ Zulip/);
  assert.doesNotMatch(context.aiReplyLabel(['workdesk']), /Zulip/);
  const seen = [];
  context.appendAIMessage = (role, text, scroll, sources, lookups) => seen.push(lookups);
  context.showAIChat({messages:[{role:'user', content:'Question'}, {role:'assistant', content:'Reply', lookups:['github']}]});
  assert.deepEqual(seen, [undefined, ['github']]);
});

test('saved reviews are scoped to the dashboard account and open requests', () => {
  const {context} = chatHarness();
  const pr = {source:'github', kind:'pr', role_review:true, github_state:'open', repo:'Example/Demo'};
  const data = {settings:{last_synced_user:'tester'}, tasks:[pr, {...pr, repo:'other/repo'},
    {...pr, role_review:false}, {...pr, github_state:'closed'}, {...pr, kind:'issue'}]};
  assert.deepEqual(context.savedAIReviews({repo:'example/demo'}, data), [pr]);
  assert.deepEqual(context.savedAIReviews({org:'example', viewer:'TESTER'}, data), [pr]);
  assert.equal(context.savedAIReviews({viewer:'other'}, data).length, 0);
  assert.equal(context.savedAIReviews({}, {...data, settings:{}}).length, 0);
});

function recallHarness(request) {
  const prompts = [{id:1, text:'continue'}, {id:2, text:'pass'}, {id:3, text:'Second\nquestion'}];
  const chat = chatHarness(request || (async path => {
    const [, direction, cursor] = /^\/api\/ai\/prompts\?(before|after)=(\d+)$/.exec(path);
    const page = direction === 'before' ? prompts.filter(p => !+cursor || p.id < +cursor).reverse()
      : prompts.filter(p => p.id > +cursor);
    return {prompts:page.slice(0, 2)};
  }));
  const {prompt, context} = chat;
  prompt.setSelectionRange = (start, end) => {
    prompt.selectionStart = start;
    prompt.selectionEnd = end;
  };
  chat.press = async (key, options = {}) => {
    let prevented = false;
    await context.recallAIPrompt({key, ...options, preventDefault() { prevented = true; }});
    return prevented;
  };
  chat.saved = {provider:'compatible', connection:'test', messages:[
    {role:'user', content:'continue'}, {role:'assistant', content:'First reply'},
    {role:'user', content:'Second\nquestion'}, {role:'assistant', content:'Second reply'},
  ]};
  chat.show(chat.saved);
  return chat;
}

test('recall pages across chats in both directions and starts fresh after New chat', async () => {
  const {press, prompt, show, saved} = recallHarness();
  assert.equal(await press('ArrowUp'), true);
  assert.equal(prompt.value, 'Second\nquestion');
  assert.equal(prompt.selectionStart, prompt.value.length);
  await press('ArrowUp');
  assert.equal(prompt.value, 'pass');
  await press('ArrowUp');
  await press('ArrowUp');
  assert.equal(prompt.value, 'continue');
  await press('ArrowDown');
  assert.equal(prompt.value, 'pass');
  await press('ArrowDown');
  assert.equal(prompt.value, 'Second\nquestion');
  await press('ArrowDown');
  assert.equal(prompt.value, '');
  await press('ArrowDown');
  assert.equal(prompt.value, 'continue');
  show(null);
  assert.equal(prompt.value, '');
  await press('ArrowUp');
  assert.equal(prompt.value, 'Second\nquestion');
  show(saved);
  assert.equal(prompt.value, '');
});

test('rapid arrows recall pass then continue without adding any previous turns to a new chat', async () => {
  const sends = [];
  const chat = recallHarness(async (path, options) => {
    if (path === '/api/ai/prompts?before=0') return {prompts:[{id:2,text:'pass'}, {id:1,text:'continue'}]};
    assert.equal(path, '/api/ai/chat');
    sends.push(JSON.parse(options.body));
    return {reply:'OK', chat_id:'new'};
  });
  chat.show(null);
  await Promise.all([chat.press('ArrowUp'), chat.press('ArrowUp')]);
  assert.equal(chat.prompt.value, 'continue');
  await chat.press('ArrowDown');
  assert.equal(chat.prompt.value, 'pass');
  assert.equal(sends.length, 0);
  await chat.send();
  assert.equal(sends[0].chat_id, null);
  assert.deepEqual(sends[0].messages, [{role:'user', content:'pass'}]);
});

test('delayed recall cannot overwrite new input or a switched chat', async () => {
  for (const action of ['type', 'switch']) {
    let finish;
    const chat = recallHarness(() => new Promise(resolve => {finish = resolve;}));
    const loading = chat.press('ArrowUp');
    if (action === 'type') chat.prompt.value = 'New draft';
    else chat.show(null);
    finish({prompts:[{id:1, text:'Old'}]});
    await loading;
    assert.equal(chat.prompt.value, action === 'type' ? 'New draft' : '');
  }
});

test('prompt recall respects drafts, cursor movement, shortcuts and IME composition', async () => {
  const {press, prompt, setDraft, saved} = recallHarness();
  for (const options of [{isComposing:true}, {keyCode:229}, {altKey:true}, {ctrlKey:true},
                         {metaKey:true}, {shiftKey:true}, {defaultPrevented:true}]) {
    assert.equal(await press('ArrowUp', options), false);
  }
  assert.equal(prompt.value, '');
  setDraft('  ');
  assert.equal(await press('ArrowUp'), false);
  setDraft('');
  await press('ArrowUp');
  prompt.setSelectionRange(0, 3);
  assert.equal(await press('ArrowUp'), false);
  setDraft('');
  await press('ArrowUp');
  prompt.value += ' revised';
  prompt.setSelectionRange(prompt.value.length, prompt.value.length);
  assert.equal(await press('ArrowDown'), false);
  assert.equal(prompt.value, 'Second\nquestion revised');
  assert.equal(saved.messages[2].content, 'Second\nquestion');
  setDraft(saved.messages[2].content);
  assert.equal(await press('ArrowUp'), false);
});

test('after a send, the composer can recall the new prompt without moving focus from another control', async () => {
  let otherControl;
  const {context, prompt, send} = chatHarness(async path => {
    if (path === '/api/ai/prompts?before=0') return {prompts:[{id:1, text:'New prompt'}]};
    context.document.activeElement = otherControl || context.document.body;
    return {reply:'Reply', chat_id:1};
  });
  context.document = {body:{}, activeElement:prompt};
  prompt.focus = () => { context.document.activeElement = prompt; };
  prompt.setSelectionRange = () => {};
  prompt.value = 'New prompt';
  await send();
  assert.equal(context.document.activeElement, prompt);
  await context.recallAIPrompt({key:'ArrowUp', preventDefault() {}});
  assert.equal(prompt.value, 'New prompt');
  otherControl = {};
  await send();
  assert.equal(context.document.activeElement, otherControl);
});

test('unconfirmed review references stay separate, link to the source and survive copying a saved chat', () => {
  const {context} = chatHarness();
  vm.runInContext(fs.readFileSync(path.join(__dirname, '../static/ai-context.js'), 'utf8'), context);
  context.document = {createElement:tag => ({tag, children:[], append(...items) { this.children.push(...items); }})};
  const item = {url:'https://github.com/example/demo/pull/21', date:'2026-12-20',
    source:'https://example.test/#narrow/channel/3/near/22'};
  const details = context.aiReviewReferences([item, {...item, url:'https://example.test/other'}]);
  assert.equal(details.tag, 'details');
  assert.match(details.children[0].textContent, /\(1\).*unconfirmed/);
  const [pr, day, source] = details.children[1].children;
  assert.equal(pr.href, item.url);
  assert.equal(pr.textContent, 'example/demo#21');
  assert.equal(day, item.date);
  assert.equal(source.href, item.source);
  const copy = context.aiChatMarkdown([{role:'assistant', content:'No formal requests.', review_links:[item]}]);
  assert.ok(copy.includes(item.url) && copy.includes(item.source));
  assert.match(copy, /review unconfirmed/);
});

test('additions during an active turn produce a single combined answer and preserve the next draft', async () => {
  const requests = [];
  let resolveFirst;
  const chat = chatHarness(async (path, options) => {
    const payload = JSON.parse(options.body);
    requests.push({path, payload});
    if (path === '/api/ai/chat/interrupt') return {interrupted:true};
    if (requests.length === 1) return new Promise(resolve => {resolveFirst = resolve;});
    return {reply:'Together', chat_id:'chat'};
  });
  chat.setDraft('Summarize the tests.');
  const sending = chat.send();
  await new Promise(setImmediate);
  assert.equal(chat.prompt.disabled, false);
  assert.equal(chat.get('ai-send').firstChild.textContent, 'Add details ');
  chat.setDraft('Only failing cases.', true);
  await chat.send();
  chat.setDraft('Include links.');
  await chat.send();
  assert.equal(requests.length, 2);
  assert.equal(requests[1].path, '/api/ai/chat/interrupt');
  assert.equal(requests[1].payload.turn_id, requests[0].payload.turn_id);
  chat.setDraft('Unsent thought');
  resolveFirst({interrupted:true});
  await sending;
  assert.equal(requests.length, 3);
  const revised = requests[2].payload;
  const text = 'Summarize the tests.\n\nOnly failing cases.\n\nInclude links.';
  assert.deepEqual(revised.messages, [{role:'user',content:text}]);
  assert.equal(revised.revision, 0);
  assert.equal(revised.dictated, true);
  assert.equal(revised.refined, true);
  assert.notEqual(revised.turn_id, requests[0].payload.turn_id);
  assert.deepEqual(chat.messages, [{role:'user', text}, {role:'assistant', text:'Together'}]);
  assert.equal(chat.prompt.value, 'Unsent thought');
  assert.equal(chat.get('ai-send').firstChild.textContent, 'Send ');
});

test('additions during context preparation join the first request without interrupting it', async () => {
  let prepared;
  const calls = [];
  const chat = chatHarness(async (path, options) => {
    calls.push(JSON.parse(options.body));
    return {reply:'OK',chat_id:'new'};
  });
  chat.context.buildAIContext = () => new Promise(resolve => {prepared = resolve;});
  chat.setDraft('Question');
  const posting = chat.send();
  chat.setDraft('More');
  await chat.send();
  prepared('Snapshot');
  await posting;
  assert.equal(calls.length, 1);
  assert.equal(calls[0].context, 'Snapshot');
  assert.equal(calls[0].messages[0].content, 'Question\n\nMore');
});

test('a committed answer wins the race and a late addition follows using the saved revision', async () => {
  const posts = [];
  let finish;
  const chat = chatHarness(async (path, options) => {
    if (path === '/api/ai/chat/interrupt') return {interrupted:false};
    posts.push(JSON.parse(options.body));
    if (posts.length === 1) return new Promise(resolve => {finish = resolve;});
    return {reply:'Updated',chat_id:'existing'};
  });
  chat.setDraft('First');
  const posting = chat.send();
  await new Promise(setImmediate);
  chat.setDraft('Extra');
  await chat.send();
  finish({reply:'Done',chat_id:'existing'});
  await posting;
  assert.equal(posts[1].chat_id, 'existing');
  assert.equal(posts[1].revision, 2);
  assert.deepEqual(posts[1].messages.map(m => m.content), ['First','Done','Extra']);
  assert.deepEqual(chat.messages.map(m => m.text), ['First','Done','Extra','Updated']);
});

test('failed revision restores the entire request and any unsent draft', async () => {
  let finish;
  const chat = chatHarness(async (path, options) => {
    if (path === '/api/ai/chat/interrupt') return {interrupted:true};
    if (JSON.parse(options.body).refined) throw Error('Offline');
    return new Promise(resolve => {finish = resolve;});
  });
  chat.setDraft('First');
  const posting = chat.send();
  await new Promise(setImmediate);
  chat.setDraft('Second');
  await chat.send();
  chat.setDraft('Third');
  finish({interrupted:true});
  await posting;
  assert.equal(chat.prompt.value, 'First\n\nSecond\n\nThird');
  assert.equal(chat.messages.length, 0);
});
