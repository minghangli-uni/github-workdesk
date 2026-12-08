const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const voice = vm.createContext({});
vm.runInContext(fs.readFileSync(path.join(__dirname, '../static/ai-voice.js'), 'utf8'), voice);

test('the microphone meter shows louder speech with higher bars and rests in silence', () => {
  const samples = new Float32Array(1024);
  assert.equal(voice.aiVoiceLevel(samples), 0);
  const quiet = voice.aiVoiceLevel(samples.fill(.015));
  const loud = voice.aiVoiceLevel(samples.fill(.18));
  assert.ok(quiet > 0 && loud > quiet + .4);
  assert.equal(voice.aiVoiceLevel(samples.fill(1)), 1);
});

test('ten minutes of audio are divided into one-minute segments without dropping samples', () => {
  const rate = 8000;
  const duration = vm.runInContext('AI_VOICE_LIMIT_SECONDS', voice);
  const session = {audio:{sampleRate:rate}, frames:0, quietFrames:0, totalFrames:0,
    phase:'transcribing', chunks:[], segments:[], queue:Promise.resolve()};
  const sample = new Int16Array(4096).fill(1200);
  for (let offset = 0; offset <= (duration + 1) * rate; offset += sample.length) {
    voice.captureAIVoiceSamples(session, sample);
  }
  assert.equal(voice.formatAIVoiceTime(duration), '10:00');
  assert.equal(session.totalFrames, rate * 600);
  assert.equal(session.frames, 0);
  assert.equal(session.segments.length, 10);
  for (const {audio} of session.segments) {
    const pcm = new DataView(audio);
    assert.equal(pcm.getUint32(40, true), rate * 60 * 2);
    assert.equal(pcm.getInt16(audio.byteLength - 2, true), 1200);
  }
});

test('part boundaries prefer a pause and short final tails are padded instead of dropped', () => {
  const rate = 8000;
  const session = {audio:{sampleRate:rate}, frames:0, quietFrames:0, totalFrames:0,
    phase:'transcribing', chunks:[], segments:[], queue:Promise.resolve()};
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

test('dictation keeps text beyond the send limit in the editable draft', () => {
  const prompt = {
    value:'Start ', maxLength:10, selectionStart:6, selectionEnd:6, focus() {},
    setRangeText(text, start, end) { this.value = this.value.slice(0, start) + text + this.value.slice(end); },
  };
  voice.$ = () => prompt;
  voice.aiPanel = {dictatedDraft:false};
  voice.resizeAIPrompt = () => {};
  let status;
  voice.aiStatus = (_id, message) => {status = message;};
  voice.insertAIVoice('full transcription');
  assert.equal(voice.aiPanel.dictatedDraft, true);
  assert.equal(prompt.value, 'Start full transcription');
  assert.match(status, /Shorten the draft before sending/);
});
