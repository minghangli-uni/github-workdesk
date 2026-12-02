const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const assistant = fs.readFileSync(path.join(__dirname, '../static/ai-assistant.js'), 'utf8');

function chatHarness(request) {
  const elements = new Map();
  const get = id => {
    if (!elements.has(id)) elements.set(id, {value:'', querySelectorAll:() => []});
    return elements.get(id);
  };
  const messages = [];
  const context = vm.createContext({
    $:get, request, aiRecording:false, state:{data:{}}, showAIVoice() {},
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
  return {prompt:get('ai-prompt'), send:() => context.sendAIMessage({preventDefault() {}}), messages};
}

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
