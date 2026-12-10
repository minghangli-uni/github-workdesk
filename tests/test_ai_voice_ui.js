const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../static/ai-voice.js'), 'utf8');

function voiceContext(globals = {}) {
  const context = vm.createContext(globals);
  vm.runInContext(source, context);
  return context;
}

function recording(rate, extra = {}) {
  return {audio:{sampleRate:rate}, frames:0, quietFrames:0, totalFrames:0, bufferedBytes:0, phase:'recording',
    chunks:[], segments:[], queue:Promise.resolve(), writes:Promise.resolve(), ...extra};
}

const voice = voiceContext();

test('the microphone meter shows louder speech with higher bars and rests in silence', () => {
  const samples = new Float32Array(1024);
  assert.equal(voice.aiVoiceLevel(samples), 0);
  const quiet = voice.aiVoiceLevel(samples.fill(.015));
  const loud = voice.aiVoiceLevel(samples.fill(.18));
  assert.ok(quiet > 0 && loud > quiet + .4);
  assert.equal(voice.aiVoiceLevel(samples.fill(1)), 1);
});

test('four simulated hours stop exactly at the frame limit with 240 one-minute segments', () => {
  const context = voiceContext();
  const rate = 100;
  const duration = 4 * 60 * 60;
  const session = recording(rate);
  let stopNotice;
  context.stopAIVoice = (recording, notice) => {
    assert.equal(recording, session);
    stopNotice = notice;
  };
  const sample = new Int16Array(4096).fill(1200);
  for (let offset = 0; offset < duration * rate; offset += sample.length) {
    context.captureAIVoiceSamples(session, sample);
  }
  assert.equal(stopNotice, 'Four-hour recording limit reached.');
  assert.equal(context.formatAIVoiceTime(3661), '1:01:01');
  assert.equal(context.formatAIVoiceTime(duration), '4:00:00');
  assert.equal(session.totalFrames, rate * duration);
  assert.equal(session.frames, 0);
  assert.equal(session.segments.length, 240);
  for (const {audio} of session.segments) {
    const pcm = new DataView(audio);
    assert.equal(pcm.getUint32(40, true), rate * 60 * 2);
    assert.equal(pcm.getInt16(audio.byteLength - 2, true), 1200);
  }
});

test('part boundaries prefer a pause and short final tails are padded instead of dropped', () => {
  const rate = 8000;
  const session = recording(rate);
  voice.captureAIVoiceSamples(session, new Int16Array(rate * 55).fill(1200));
  voice.captureAIVoiceSamples(session, new Int16Array(rate / 4));
  assert.equal(session.segments.length, 1);
  assert.equal(new DataView(session.segments[0].audio).getUint32(40, true), rate * 55.25 * 2);
  voice.captureAIVoiceSamples(session, new Int16Array([1234, 1235]));
  voice.flushAIVoiceSegment(session);
  const tail = new DataView(session.segments[1].audio);
  assert.equal(tail.getUint32(40, true), rate * .2 * 2);
  assert.equal(tail.getInt16(44, true), 1234);
  assert.equal(tail.getInt16(46, true), 1235);
});

test('failed segments remain on disk until retried and successful segments release their audio', async () => {
  const files = new Map();
  const directory = {
    getFileHandle: async name => ({
      createWritable: async () => ({write: async data => files.set(name, data), close: async () => {}}),
      getFile: async () => files.get(name),
    }),
    removeEntry: async name => assert.ok(files.delete(name)),
  };
  let attempts = 0;
  const context = voiceContext({request:async (_path, options) => {
    assert.ok(options.body.byteLength > 44);
    if (++attempts === 1) throw Error('TypeWhisper unavailable');
    return {text:'Recognized speech.'};
  }});
  const session = recording(8000, {controller:new AbortController(), buffer:{directory}});
  context.session = session;
  vm.runInContext('aiRecording = session', context);
  context.captureAIVoiceSamples(session, new Int16Array(8000 * 60).fill(1200));
  await session.queue;
  assert.equal(session.bufferedBytes, 0);
  assert.equal(files.size, 1);
  assert.equal(session.segments[0].audio, null);
  assert.equal(session.segments[0].error, 'TypeWhisper unavailable');
  context.queueAIVoiceSegment(session, session.segments[0]);
  await session.queue;
  assert.equal(files.size, 0);
  assert.equal(session.segments[0].text, 'Recognized speech.');
  assert.equal(session.segments[0].error, '');
});

test('a browser without storage stops recording before the audio backlog grows without bound', () => {
  const context = voiceContext();
  const limit = vm.runInContext('AI_VOICE_MEMORY_LIMIT', context);
  const session = recording(8000, {bufferedBytes:limit - 1});
  let stopNotice;
  context.stopAIVoice = (_, notice) => { stopNotice = notice; };
  context.captureAIVoiceSamples(session, new Int16Array(8000 * 60).fill(1200));
  assert.match(stopNotice, /audio buffer filled up/);
  assert.equal(session.segments.length, 1);
  assert.ok(session.segments[0].audio.byteLength > 44);
});

test('dictation keeps and downloads the full draft beyond the send limit', async () => {
  const prompt = {
    value:'Start ', maxLength:10, selectionStart:6, selectionEnd:6, focus() {},
    setRangeText(text, start, end) { this.value = this.value.slice(0, start) + text + this.value.slice(end); },
  };
  let status;
  let blob;
  const download = {};
  const link = {click() { assert.equal(this.download, 'workdesk-draft.txt'); }};
  const context = voiceContext({$: id => id === 'ai-prompt' ? prompt : {append:(_, button) => assert.equal(button, download)},
    aiPanel:{dictatedDraft:false}, resizeAIPrompt() {}, aiStatus:(_id, message) => {status = message;},
    aiTextButton:() => download, document:{createElement:() => link}, Blob, setTimeout:callback => callback(),
    URL:{createObjectURL(data) { blob = data; return 'blob:fixture'; }, revokeObjectURL() {}},
  });
  context.insertAIVoice('full transcription');
  assert.equal(context.aiPanel.dictatedDraft, true);
  assert.equal(prompt.value, 'Start full transcription');
  assert.match(status, /Shorten the draft to 10 characters before sending/);
  download.onclick();
  assert.equal(await blob.text(), prompt.value);
});
