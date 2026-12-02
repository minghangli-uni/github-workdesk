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

test('the one-minute limit displayed in Dictate also caps the recorded audio', () => {
  const rate = 8000;
  const duration = vm.runInContext('AI_VOICE_LIMIT_SECONDS', voice);
  const wav = voice.aiVoiceWAV([new Int16Array((duration + 1) * rate)], rate);
  assert.equal(voice.formatAIVoiceTime(duration), '1:00');
  assert.equal(new DataView(wav).getUint32(40, true), 60 * rate * 2);
});
