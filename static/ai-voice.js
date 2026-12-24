'use strict';

const AI_VOICE_LIMIT_SECONDS = 4 * 60 * 60;
const AI_VOICE_LIMIT_NOTICE = 'Four-hour recording limit reached.';
const AI_VOICE_SEGMENT_SECONDS = 60;
const AI_VOICE_MIN_SECONDS = .2;
const AI_VOICE_MEMORY_LIMIT = 64 * 1024 * 1024;
const AI_VOICE_BUFFER_LIFETIME = 24 * 60 * 60 * 1000;
let aiRecording = null;

function showAIVoice(phase) {
  const button = $('ai-voice');
  const recording = phase === 'recording';
  button.classList.toggle('ai-voice-recording', recording);
  button.setAttribute('aria-pressed', String(recording));
  $('ai-voice-label').textContent = recording ? 'Stop recording' : phase === 'retry' ? 'Retry transcription' : 'Dictate';
  $('ai-voice-meter').hidden = !recording;
  showAIVoicePartial();
  for (const id of ['ai-new', 'ai-history-toggle', 'ai-connections']) $(id).disabled = !!phase || aiPanel.sending;
  const locked = aiPanel.sending && !aiPanel.pending;
  button.disabled = phase === 'starting' || phase === 'transcribing' || locked;
  $('ai-send').disabled = !!phase || locked;
}

function showAIVoicePartial() {
  const button = $('ai-voice-partial');
  const phase = aiRecording?.phase;
  const available = aiRecording?.segments.some(segment => segment.text.trim());
  button.hidden = !(phase === 'retry' || (phase === 'transcribing' && available));
  button.textContent = available ? 'Use available text' : 'Discard recording';
}

async function openAIVoiceBuffer(session) {
  try {
    const root = await navigator.storage?.getDirectory?.();
    if (!root || aiRecording !== session) return;
    const parent = await root.getDirectoryHandle('workdesk-dictation', {create:true});
    const now = Date.now();
    for await (const name of parent.keys()) {
      const created = /^(\d+)-[\da-f-]+$/.exec(name);
      if (created && now - Number(created[1]) > AI_VOICE_BUFFER_LIFETIME) {
        await parent.removeEntry(name, {recursive:true}).catch(() => {});
      }
    }
    if (aiRecording !== session) return;
    const name = `${now}-${crypto.randomUUID()}`;
    const directory = await parent.getDirectoryHandle(name, {create:true});
    session.buffer = {parent, name, directory};
    if (aiRecording !== session) discardAIVoiceBuffer(session);
  } catch {
    // Ordinary recordings also work when private browser storage is unavailable.
  }
}

function discardAIVoiceBuffer(session) {
  if (!session.buffer) return;
  const {parent, name} = session.buffer;
  void session.writes.then(() => parent.removeEntry(name, {recursive:true})).catch(() => {});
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
  discardAIVoiceBuffer(session);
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

function releaseAIVoiceSegment(session, segment) {
  if (!segment.audio) return;
  session.bufferedBytes -= segment.audio.byteLength;
  segment.audio = null;
}

async function bufferAIVoiceSegment(session, segment) {
  if (aiRecording !== session || session.bufferUnavailable) return;
  let writer;
  try {
    const handle = await session.buffer.directory.getFileHandle(segment.name, {create:true});
    writer = await handle.createWritable();
    await writer.write(segment.audio);
    await writer.close();
    segment.file = handle;
    releaseAIVoiceSegment(session, segment);
  } catch {
    session.bufferUnavailable = true;
    await writer?.abort().catch(() => {});
  }
}

function queueAIVoiceSegment(session, segment) {
  session.queue = session.queue.then(async () => {
    await segment.stored;
    if (aiRecording !== session) return;
    try {
      const audio = segment.file ? await segment.file.getFile() : segment.audio;
      const result = await request('/api/ai/voice', {method:'POST', body:audio, signal:session.controller.signal,
        headers:{'Content-Type':'audio/wav', 'X-Workdesk-Voice-Model':session.model}});
      if (typeof result.text !== 'string') throw Error('TypeWhisper returned an invalid transcript.');
      segment.text = result.text;
      releaseAIVoiceSegment(session, segment);
      if (segment.file) {
        await session.buffer.directory.removeEntry(segment.name).catch(() => {});
        segment.file = null;
      }
      segment.error = '';
    } catch (error) {
      segment.error = error.message || 'The audio could not be transcribed.';
    }
    if (aiRecording === session && session.phase === 'transcribing') showAIVoicePartial();
  });
}

function flushAIVoiceSegment(session) {
  if (!session.frames) return;
  const segment = {name:`${session.segments.length}.wav`, audio:aiVoiceWAV(session.chunks, session.audio.sampleRate),
    text:'', error:''};
  session.bufferedBytes += segment.audio.byteLength;
  session.segments.push(segment);
  session.chunks = [];
  session.frames = session.quietFrames = 0;
  if (session.buffer && !session.bufferUnavailable) {
    segment.stored = session.writes = session.writes.then(() => bufferAIVoiceSegment(session, segment));
  }
  queueAIVoiceSegment(session, segment);
  if (session.bufferedBytes >= AI_VOICE_MEMORY_LIMIT) {
    void stopAIVoice(session, 'Recording stopped because the temporary audio buffer filled up.');
  }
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
  if (session.totalFrames === limit) void stopAIVoice(session, AI_VOICE_LIMIT_NOTICE);
}

function aiVoiceLevel(samples) {
  const rms = Math.sqrt(samples.reduce((sum, sample) => sum + sample * sample, 0) / samples.length);
  return Math.max(0, Math.min(1, (20 * Math.log10(rms) + 55) / 42));
}

function formatAIVoiceTime(seconds) {
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor(seconds / 60) % 60;
  return `${hours}:${String(minutes).padStart(2, '0')}:${String(seconds % 60).padStart(2, '0')}`;
}

function startAIVoiceMeter(session, analyser) {
  const timer = $('ai-voice-time');
  const bars = [...$('ai-voice-wave').children];
  const levels = bars.map(() => 0);
  const samples = new Float32Array(analyser.fftSize);
  const limit = formatAIVoiceTime(AI_VOICE_LIMIT_SECONDS);
  let lastFrame = -Infinity;
  let lastSecond = -1;
  const draw = now => {
    if (aiRecording !== session || session.phase !== 'recording') return;
    const seconds = Math.floor(session.totalFrames / session.audio.sampleRate);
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
  draw(performance.now());
}

function showAIDraftLimit(notice = '') {
  const limit = $('ai-prompt').maxLength.toLocaleString('en-US');
  aiStatus('ai-chat-status', `${notice ? notice + ' ' : ''}Shorten the draft to ${limit} characters before sending.`, true);
  const download = aiTextButton('Download draft');
  download.onclick = () => {
    const url = URL.createObjectURL(new Blob([$('ai-prompt').value], {type:'text/plain;charset=utf-8'}));
    const link = document.createElement('a');
    link.href = url;
    link.download = 'workdesk-draft.txt';
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };
  $('ai-chat-status').append(' ', download);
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
  if (prompt.value.length > maxLength) {
    showAIDraftLimit(notice || 'Transcription added.');
  } else {
    aiStatus('ai-chat-status', `${notice || 'Transcription added.'} Review it before sending.`, !!notice);
  }
}

function useAIVoiceTranscript(session, partial = false) {
  aiRecording = null;
  releaseAIVoice(session);
  session.controller.abort();
  discardAIVoiceBuffer(session);
  showAIVoice('');
  const text = session.segments.map(segment => segment.text.trim()).filter(Boolean).join('\n\n');
  const notice = partial ? 'Available transcription added. Some audio could not be transcribed.' : session.stopNotice;
  if (text) insertAIVoice(text, notice);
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

async function stopAIVoice(session, notice = '') {
  if (aiRecording !== session || session.phase !== 'recording') return;
  session.phase = 'transcribing';
  session.stopNotice = notice && notice !== AI_VOICE_LIMIT_NOTICE ? `${notice} Transcription added.` : '';
  showAIVoice(session.phase);
  aiStatus('ai-chat-status', `${notice ? notice + ' ' : ''}Finishing transcription on this Mac…`);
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
  if (aiRecording || (aiPanel.sending && !aiPanel.pending)) return;
  if (!window.AudioContext || !window.AudioWorkletNode || !navigator.mediaDevices?.getUserMedia) {
    aiStatus('ai-chat-status', 'Open local Workdesk in a browser with microphone support.', true);
    return;
  }
  let session;
  try {
    session = {audio:new AudioContext(), controller:new AbortController(), chunks:[], segments:[],
      frames:0, quietFrames:0, totalFrames:0, bufferedBytes:0, queue:Promise.resolve(), writes:Promise.resolve(), phase:'starting'};
    aiRecording = session;
    showAIVoice(session.phase);
    aiStatus('ai-chat-status', 'Checking TypeWhisper…');
    // Resume from the button’s user gesture before waiting for the local service.
    void session.audio.resume().catch(() => {});
    const {model, label} = await request('/api/ai/voice', {signal:session.controller.signal});
    if (aiRecording !== session) return;
    if (!model || !label) throw Error('Dictation could not select a local model. Refresh Workdesk and try again.');
    session.model = model;
    await openAIVoiceBuffer(session);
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
    session.timer = setTimeout(() => stopAIVoice(session, AI_VOICE_LIMIT_NOTICE), AI_VOICE_LIMIT_SECONDS * 1000);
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
    if (aiRecording && !$('ai-voice-partial').hidden) useAIVoiceTranscript(aiRecording, true);
  };
  window.addEventListener('pagehide', cancelAIVoice);
}
