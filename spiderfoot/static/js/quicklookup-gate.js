(() => {
  'use strict';

  class QuickLookupRequestGate {
    constructor() {
      this.generation = 0;
      this.activeJobId = null;
      this.inFlight = null;
    }

    open(jobId) {
      this.generation += 1;
      this.activeJobId = jobId;
      this.inFlight = null;
      return { jobId, generation: this.generation };
    }

    invalidate() {
      this.generation += 1;
      this.activeJobId = null;
      this.inFlight = null;
      return { jobId: null, generation: this.generation };
    }

    isCurrent(token) {
      return Boolean(token)
        && token.generation === this.generation
        && token.jobId === this.activeJobId;
    }

    begin(token) {
      if (!this.isCurrent(token)) return false;
      if (this.inFlight
        && this.inFlight.jobId === token.jobId
        && this.inFlight.generation === token.generation) return false;
      this.inFlight = { jobId: token.jobId, generation: token.generation };
      return true;
    }

    finish(token) {
      if (this.inFlight
        && this.inFlight.jobId === token.jobId
        && this.inFlight.generation === token.generation) {
        this.inFlight = null;
      }
    }
  }

  globalThis.QuickLookupRequestGate = QuickLookupRequestGate;
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = QuickLookupRequestGate;
  }
})();
