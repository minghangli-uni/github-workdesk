'use strict';

const AI_VOICE_LIMIT_SECONDS = 60;
let aiRecording = null;

function showAIVoice(phase) {
  const button = $('ai-voice');
  const recording = phase === 'recording';
  button.classList.toggle('ai-voice-recording', recording);
  button.setAttribute('aria-pressed', String(recording));
  $('ai-voice-label').textContent = recording ? 'Stop recording' : 'Dictate';
  $('ai-voice-meter').hidden = !recording;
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
  const count = Math.min(chunks.reduce((total, chunk) => total + chunk.length, 0), rate * AI_VOICE_LIMIT_SECONDS);
  if (count < rate * .2) throw Error('Record a little longer and try again.');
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
      if (index === count) break;
      view.setInt16(44 + index++ * 2, sample, true);
    }
  }
  return view.buffer;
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

function insertAIVoice(text) {
  const prompt = $('ai-prompt');
  const {value, selectionStart, selectionEnd, maxLength} = prompt;
  const left = value.slice(0, selectionStart);
  const right = value.slice(selectionEnd);
  const separator = (first, second) => /[\p{L}\p{N}]$/u.test(first) && /^[\p{L}\p{N}]/u.test(second)
    && !/\p{Script=Han}$/u.test(first) && !/^\p{Script=Han}/u.test(second) ? ' ' : '';
  const insertion = separator(left, text) + text + separator(text, right);
  const capacity = Math.max(0, maxLength - left.length - right.length);
  if (!capacity) throw Error('The message is full. Shorten it before dictating more.');
  prompt.setRangeText(insertion.slice(0, capacity), selectionStart, selectionEnd, 'end');
  prompt.focus();
  resizeAIPrompt();
  aiStatus('ai-chat-status', insertion.length > capacity ? 'The message reached its character limit.' : 'Transcription added. Review it before sending.');
}

async function stopAIVoice(session, limitReached = false) {
  if (aiRecording !== session || session.phase !== 'recording') return;
  session.phase = 'transcribing';
  showAIVoice(session.phase);
  aiStatus('ai-chat-status', limitReached ? 'One-minute limit reached. Transcribing on this Mac…' : 'Transcribing on this Mac…');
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
    const audio = aiVoiceWAV(session.chunks, session.audio.sampleRate);
    const result = await request('/api/ai/voice', {method:'POST', body:audio, signal:session.controller.signal,
      headers:{'Content-Type':'audio/wav'}});
    if (aiRecording === session) insertAIVoice(result.text);
  } catch (error) {
    if (aiRecording === session) aiStatus('ai-chat-status', error.message, true);
  } finally {
    if (aiRecording === session) {
      aiRecording = null;
      releaseAIVoice(session);
      showAIVoice('');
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
    session = {audio:new AudioContext(), controller:new AbortController(), chunks:[], phase:'starting'};
    aiRecording = session;
    showAIVoice(session.phase);
    aiStatus('ai-chat-status', 'Checking TypeWhisper…');
    // Resume from the button’s user gesture before waiting for the local service.
    void session.audio.resume().catch(() => {});
    await request('/api/ai/voice', {signal:session.controller.signal});
    if (aiRecording !== session) return;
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
      else session.chunks.push(data);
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
    aiStatus('ai-chat-status', 'Listening. Click Stop recording when you’re done.');
  } catch (error) {
    if (aiRecording !== session && session) return;
    cancelAIVoice();
    const message = error.name === 'NotAllowedError' ? 'Allow microphone access for local Workdesk in your browser, then try again.' : error.message;
    aiStatus('ai-chat-status', message, true);
  }
}

function bindAIVoice() {
  $('ai-voice').onclick = () => aiRecording ? stopAIVoice(aiRecording) : startAIVoice();
  window.addEventListener('pagehide', cancelAIVoice);
}
