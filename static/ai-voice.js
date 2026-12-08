'use strict';

const AI_VOICE_LIMIT_SECONDS = 10 * 60;
const AI_VOICE_SEGMENT_SECONDS = 60;
const AI_VOICE_MIN_SECONDS = .2;
let aiRecording = null;

function showAIVoice(phase) {
  const button = $('ai-voice');
  const recording = phase === 'recording';
  button.classList.toggle('ai-voice-recording', recording);
  button.setAttribute('aria-pressed', String(recording));
  $('ai-voice-label').textContent = recording ? 'Stop recording' : phase === 'retry' ? 'Retry transcription' : 'Dictate';
  $('ai-voice-meter').hidden = !recording;
  $('ai-voice-partial').hidden = phase !== 'retry';
  button.disabled = phase === 'starting' || phase === 'transcribing' || aiPanel.sending;
  $('ai-send').disabled = !!phase || aiPanel.sending;
}

function releaseAIVoice(session) {
  clearTimeout(session.timer);
  cancelAnimationFrame(session.meterFrame);
  session.stream?.getTracks().forEach(track => track.stop());
  if (session.audio.state !== 'closed') void session.audio.close().catch(() => {});
}

function cancelAIVoice() {
  if (!aiRecording) return;
  const session = aiRecording;
  aiRecording = null;
  releaseAIVoice(session);
  session.controller.abort();
  showAIVoice('');
  aiStatus('ai-chat-status', '');
}

function aiVoiceWAV(chunks, rate) {
  const recorded = chunks.reduce((total, chunk) => total + chunk.length, 0);
  if (recorded > rate * AI_VOICE_SEGMENT_SECONDS) throw Error('A transcription segment exceeded one minute.');
  const count = Math.max(recorded, Math.ceil(rate * AI_VOICE_MIN_SECONDS));
  const view = new DataView(new ArrayBuffer(44 + count * 2));
  const label = (start, text) => {
    for (let index = 0; index < text.length; index++) view.setUint8(start + index, text.charCodeAt(index));
  };
  label(0, 'RIFF');
  view.setUint32(4, 36 + count * 2, true);
  label(8, 'WAVEfmt ');
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, rate, true);
  view.setUint32(28, rate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  label(36, 'data');
  view.setUint32(40, count * 2, true);
  let index = 0;
  for (const chunk of chunks) {
    for (const sample of chunk) {
      view.setInt16(44 + index++ * 2, sample, true);
    }
  }
  return view.buffer;
}

function queueAIVoiceSegment(session, segment) {
  session.queue = session.queue.then(async () => {
    if (aiRecording !== session) return;
    try {
      const result = await request('/api/ai/voice', {method:'POST', body:segment.audio, signal:session.controller.signal,
        headers:{'Content-Type':'audio/wav', 'X-Workdesk-Voice-Model':session.model}});
      if (typeof result.text !== 'string') throw Error('TypeWhisper returned an invalid transcript.');
      segment.text = result.text;
      segment.audio = null;
      segment.error = '';
    } catch (error) {
      segment.error = error.message || 'The audio could not be transcribed.';
    }
  });
}

function flushAIVoiceSegment(session) {
  if (!session.frames) return;
  const segment = {audio:aiVoiceWAV(session.chunks, session.audio.sampleRate), text:'', error:''};
  session.segments.push(segment);
  session.chunks = [];
  session.frames = session.quietFrames = 0;
  queueAIVoiceSegment(session, segment);
}

function captureAIVoiceSamples(session, samples) {
  const rate = session.audio.sampleRate;
  const limit = rate * AI_VOICE_LIMIT_SECONDS;
  const segmentLimit = rate * AI_VOICE_SEGMENT_SECONDS;
  const count = Math.min(samples.length, limit - session.totalFrames);
  session.totalFrames += count;
  for (let offset = 0; offset < count;) {
    const next = Math.min(count, offset + segmentLimit - session.frames);
    const chunk = samples.subarray(offset, next);
    session.chunks.push(chunk);
    session.frames += chunk.length;
    session.quietFrames = chunk.some(sample => Math.abs(sample) > 400) ? 0 : session.quietFrames + chunk.length;
    offset = next;
    const nearBoundary = session.frames >= rate * (AI_VOICE_SEGMENT_SECONDS - 5);
    if (session.frames === segmentLimit || (nearBoundary && session.quietFrames >= rate * .25)) {
      flushAIVoiceSegment(session);
    }
  }
  if (session.totalFrames === limit && session.phase === 'recording') void stopAIVoice(session, true);
}

function aiVoiceLevel(samples) {
  const rms = Math.sqrt(samples.reduce((sum, sample) => sum + sample * sample, 0) / samples.length);
  return Math.max(0, Math.min(1, (20 * Math.log10(rms) + 55) / 42));
}

function formatAIVoiceTime(seconds) {
  return Math.floor(seconds / 60) + ':' + String(seconds % 60).padStart(2, '0');
}

function startAIVoiceMeter(session, analyser) {
  const timer = $('ai-voice-time');
  const bars = [...$('ai-voice-wave').children];
  const levels = bars.map(() => 0);
  const samples = new Float32Array(analyser.fftSize);
  const started = performance.now();
  const limit = formatAIVoiceTime(AI_VOICE_LIMIT_SECONDS);
  let lastFrame = -Infinity;
  let lastSecond = -1;
  const draw = now => {
    if (aiRecording !== session || session.phase !== 'recording') return;
    const seconds = Math.max(0, Math.min(AI_VOICE_LIMIT_SECONDS, Math.floor((now - started) / 1000)));
    if (seconds !== lastSecond) {
      timer.textContent = formatAIVoiceTime(seconds) + ' / ' + limit;
      lastSecond = seconds;
    }
    if (now - lastFrame >= 40) {
      analyser.getFloatTimeDomainData(samples);
      levels.shift();
      levels.push(aiVoiceLevel(samples));
      bars.forEach((bar, index) => bar.style.scale = '1 ' + (.17 + .83 * levels[index]).toFixed(3));
      lastFrame = now;
    }
    session.meterFrame = requestAnimationFrame(draw);
  };
  draw(started);
}

function insertAIVoice(text, notice = '') {
  const prompt = $('ai-prompt');
  const {value, selectionStart, selectionEnd, maxLength} = prompt;
  const left = value.slice(0, selectionStart);
  const right = value.slice(selectionEnd);
  const separator = (first, second) => /[\p{L}\p{N}]$/u.test(first) && /^[\p{L}\p{N}]/u.test(second)
    && !/\p{Script=Han}$/u.test(first) && !/^\p{Script=Han}/u.test(second) ? ' ' : '';
  const insertion = separator(left, text) + text + separator(text, right);
  prompt.setRangeText(insertion, selectionStart, selectionEnd, 'end');
  aiPanel.dictatedDraft = true;
  prompt.focus();
  resizeAIPrompt();
  const tooLong = prompt.value.length > maxLength;
  const lengthNote = tooLong ? 'Shorten the draft before sending.' : 'Review it before sending.';
  aiStatus('ai-chat-status', [notice || 'Transcription added.', lengthNote].join(' '), !!notice || tooLong);
}

function useAIVoiceTranscript(session, partial = false) {
  aiRecording = null;
  releaseAIVoice(session);
  showAIVoice('');
  const text = session.segments.map(segment => segment.text.trim()).filter(Boolean).join('\n\n');
  if (text) insertAIVoice(text, partial ? 'Available transcription added. Some audio could not be transcribed.' : '');
  else aiStatus('ai-chat-status', partial ? 'Recording discarded.' : 'No speech was recognised. Try speaking a little closer to the microphone.', !partial);
}

async function finishAIVoice(session) {
  await session.queue;
  if (aiRecording !== session) return;
  const failed = session.segments.filter(segment => segment.error);
  if (!failed.length) {
    useAIVoiceTranscript(session);
    return;
  }
  const partial = session.segments.some(segment => segment.text.trim());
  $('ai-voice-partial').textContent = partial ? 'Use available text' : 'Discard recording';
  session.phase = 'retry';
  showAIVoice(session.phase);
  aiStatus('ai-chat-status', `${failed.length} recording ${failed.length === 1 ? 'segment needs' : 'segments need'} a retry. ${failed[0].error}`, true);
}

function retryAIVoice(session) {
  session.phase = 'transcribing';
  showAIVoice(session.phase);
  aiStatus('ai-chat-status', 'Retrying remaining audio on this Mac…');
  for (const segment of session.segments.filter(segment => segment.error)) queueAIVoiceSegment(session, segment);
  void finishAIVoice(session);
}

async function stopAIVoice(session, limitReached = false) {
  if (aiRecording !== session || session.phase !== 'recording') return;
  session.phase = 'transcribing';
  showAIVoice(session.phase);
  aiStatus('ai-chat-status', limitReached ? 'Ten-minute limit reached. Finishing transcription…' : 'Finishing transcription on this Mac…');
  clearTimeout(session.timer);
  cancelAnimationFrame(session.meterFrame);
  session.stream.getTracks().forEach(track => track.stop());
  try {
    await new Promise(resolve => {
      const timeout = setTimeout(resolve, 800);
      session.flushed = () => {
        clearTimeout(timeout);
        resolve();
      };
      session.node.port.postMessage('flush');
    });
    releaseAIVoice(session);
    if (aiRecording !== session) return;
    if (session.totalFrames < session.audio.sampleRate * AI_VOICE_MIN_SECONDS) throw Error('Record a little longer and try again.');
    flushAIVoiceSegment(session);
    await finishAIVoice(session);
  } catch (error) {
    if (aiRecording === session) {
      cancelAIVoice();
      aiStatus('ai-chat-status', error.message, true);
    }
  }
}

async function startAIVoice() {
  if (aiRecording || aiPanel.sending) return;
  if (!window.AudioContext || !window.AudioWorkletNode || !navigator.mediaDevices?.getUserMedia) {
    aiStatus('ai-chat-status', 'Open local Workdesk in a browser with microphone support.', true);
    return;
  }
  let session;
  try {
    session = {audio:new AudioContext(), controller:new AbortController(), chunks:[], segments:[],
      frames:0, quietFrames:0, totalFrames:0, queue:Promise.resolve(), phase:'starting'};
    aiRecording = session;
    showAIVoice(session.phase);
    aiStatus('ai-chat-status', 'Checking TypeWhisper…');
    // Resume from the button’s user gesture before waiting for the local service.
    void session.audio.resume().catch(() => {});
    const {model, label} = await request('/api/ai/voice', {signal:session.controller.signal});
    if (aiRecording !== session) return;
    if (!model || !label) throw Error('Dictation could not select a local model. Refresh Workdesk and try again.');
    session.model = model;
    session.stream = await navigator.mediaDevices.getUserMedia({video:false, audio:{channelCount:1}});
    if (aiRecording !== session) {
      releaseAIVoice(session);
      return;
    }
    await session.audio.audioWorklet.addModule('/static/ai-voice-worklet.js');
    if (aiRecording !== session) return;
    session.node = new AudioWorkletNode(session.audio, 'workdesk-microphone');
    session.node.port.onmessage = ({data}) => {
      if (data === null) session.flushed?.();
      else if (aiRecording === session) captureAIVoiceSamples(session, data);
    };
    const analyser = session.audio.createAnalyser();
    analyser.fftSize = 1024;
    session.audio.createMediaStreamSource(session.stream).connect(analyser).connect(session.node);
    session.node.connect(session.audio.destination);
    session.phase = 'recording';
    session.stream.getAudioTracks().forEach(track => {
      track.addEventListener('ended', () => stopAIVoice(session), {once:true});
    });
    session.timer = setTimeout(() => stopAIVoice(session, true), AI_VOICE_LIMIT_SECONDS * 1000);
    showAIVoice(session.phase);
    startAIVoiceMeter(session, analyser);
    aiStatus('ai-chat-status', `Listening with ${label} on this Mac. Click Stop recording when you’re done.`);
  } catch (error) {
    if (aiRecording !== session && session) return;
    cancelAIVoice();
    const message = error.name === 'NotAllowedError' ? 'Allow microphone access for local Workdesk in your browser, then try again.' : error.message;
    aiStatus('ai-chat-status', message, true);
  }
}

function bindAIVoice() {
  $('ai-voice').onclick = () => {
    if (!aiRecording) return startAIVoice();
    if (aiRecording.phase === 'retry') return retryAIVoice(aiRecording);
    return stopAIVoice(aiRecording);
  };
  $('ai-voice-partial').onclick = () => {
    if (aiRecording?.phase === 'retry') useAIVoiceTranscript(aiRecording, true);
  };
  window.addEventListener('pagehide', cancelAIVoice);
}
