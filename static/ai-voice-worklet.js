class WorkdeskMicrophone extends AudioWorkletProcessor {
  constructor() {
    super();
    this.batch = new Int16Array(4096);
    this.length = 0;
    this.port.onmessage = () => {
      this.flush();
      this.port.postMessage(null);
    };
  }

  flush() {
    if (!this.length) return;
    const chunk = this.batch.slice(0, this.length);
    this.port.postMessage(chunk, [chunk.buffer]);
    this.length = 0;
  }

  process(inputs) {
    for (const sample of inputs[0]?.[0] || []) {
      this.batch[this.length++] = Math.round(Math.max(-1, Math.min(1, sample)) * 32767);
      if (this.length === this.batch.length) this.flush();
    }
    return true;
  }
}

registerProcessor('workdesk-microphone', WorkdeskMicrophone);
