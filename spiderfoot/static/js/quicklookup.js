(() => {
  'use strict';

  const root = document.body.dataset.docroot || '';
  const form = document.getElementById('quick-lookup-form');
  const targetInput = document.getElementById('lookup-target');
  const modeInput = document.getElementById('lookup-mode');
  const submitButton = document.getElementById('lookup-submit');
  const errorBox = document.getElementById('lookup-error');
  const progressCard = document.getElementById('lookup-progress');
  const resultsSection = document.getElementById('results-section');
  const resultsList = document.getElementById('source-results');
  const historyList = document.getElementById('lookup-history');
  const emptyFilter = document.getElementById('empty-filter');
  const filterButtons = [...document.querySelectorAll('[data-filter]')];

  let activeJobId = null;
  let pollTimer = null;
  let activeFilter = 'all';
  let latestResults = [];
  let lastResultSignature = '';
  let shouldRevealJob = false;
  let jobGeneration = 0;
  let inFlightJobId = null;

  function api(path) {
    return `${root}${path}`;
  }

  async function request(path, options = {}) {
    const response = await fetch(api(path), {
      headers: { Accept: 'application/json' },
      ...options,
    });
    let payload;
    try {
      payload = await response.json();
    } catch (_error) {
      throw new Error(`Server returned HTTP ${response.status}.`);
    }
    if (!response.ok) {
      throw new Error(payload.error?.message || `Lookup request failed (HTTP ${response.status}).`);
    }
    return payload;
  }

  function showError(message) {
    errorBox.textContent = message;
    errorBox.hidden = false;
    submitButton.disabled = false;
    submitButton.textContent = 'Run lookup';
  }

  function clearError() {
    errorBox.hidden = true;
    errorBox.textContent = '';
  }

  function setRunning(running) {
    submitButton.disabled = running;
    submitButton.textContent = running ? 'Checking sources…' : 'Run lookup';
  }

  function statusLabel(status) {
    return status.replace('_', ' ');
  }

  function updateCoverage(job) {
    const counts = job.summary.counts;
    const total = job.summary.total;
    const definitive = job.summary.checked;
    const unresolved = counts.failed + counts.blocked + counts.not_checked + counts.pending;
    const percentage = total ? Math.round((definitive / total) * 100) : 0;
    document.getElementById('current-target').textContent = job.target.value;
    const state = document.getElementById('job-state');
    const coverageComplete = job.summary.coverage_complete;
    state.textContent = job.status === 'complete' ? (coverageComplete ? 'Complete' : 'Partial') : 'Checking';
    const stateClass = job.status === 'complete' ? (coverageComplete ? 'complete' : 'partial') : 'running';
    state.className = `state-badge ${stateClass}`;
    document.querySelectorAll('[data-count]').forEach((element) => {
      element.textContent = counts[element.dataset.count] || 0;
    });
    const coverage = coverageComplete ? 'complete coverage' : 'incomplete coverage';
    const coverageSummary = document.getElementById('coverage-summary');
    coverageSummary.replaceChildren();
    appendTextElement(coverageSummary, 'span', '', `${definitive}/${total} definitive outcomes`);
    appendTextElement(coverageSummary, 'span', '', `${unresolved} unresolved`);
    appendTextElement(coverageSummary, 'span', '', `${counts.found} found`);
    appendTextElement(
      coverageSummary,
      'span',
      coverageComplete ? 'coverage-complete' : 'coverage-incomplete',
      coverage,
    );
    const progress = document.querySelector('.progress-track');
    progress.setAttribute('aria-valuenow', String(percentage));
    document.getElementById('coverage-progress').style.width = `${percentage}%`;
    progressCard.hidden = false;
  }

  function matchesFilter(result) {
    if (activeFilter === 'all') return true;
    if (activeFilter === 'issues') return ['failed', 'blocked', 'not_checked'].includes(result.status);
    return result.status === activeFilter;
  }

  function appendTextElement(parent, tag, className, text) {
    const element = document.createElement(tag);
    element.className = className;
    element.textContent = text;
    parent.appendChild(element);
    return element;
  }

  function renderResult(result) {
    const item = document.createElement('li');
    item.className = 'source-result';
    item.dataset.status = result.status;
    appendTextElement(item, 'span', 'source-name', result.source);
    const status = appendTextElement(item, 'span', 'source-status', statusLabel(result.status));
    status.dataset.status = result.status;

    const meta = [];
    if (result.detail) meta.push(result.detail);
    if (result.http_status !== null) meta.push(`HTTP\u00a0${result.http_status}`);
    if (result.elapsed_ms !== null) meta.push(`${result.elapsed_ms}\u00a0ms`);
    if (meta.length) appendTextElement(item, 'p', 'source-detail', meta.join(' · '));

    if (result.evidence_url) {
      const link = appendTextElement(item, 'a', 'source-evidence', result.evidence_url);
      link.href = result.evidence_url;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
    }
    if (result.data && Object.keys(result.data).length) {
      const details = appendTextElement(item, 'details', 'source-data', '');
      appendTextElement(details, 'summary', '', 'Source data');
      appendTextElement(details, 'pre', '', JSON.stringify(result.data, null, 2));
    }
    return item;
  }

  function renderResults(results) {
    latestResults = results;
    const signature = JSON.stringify([activeFilter, results]);
    if (signature === lastResultSignature) return;
    lastResultSignature = signature;
    resultsList.replaceChildren();
    const visible = results.filter(matchesFilter);
    visible.forEach((result) => resultsList.appendChild(renderResult(result)));
    emptyFilter.hidden = visible.length > 0;
    resultsSection.hidden = false;
  }

  async function loadHistory() {
    try {
      const history = await request('/quicklookuphistory');
      historyList.replaceChildren();
      if (!history.length) {
        appendTextElement(historyList, 'li', 'empty-state', 'No lookups yet.');
        return;
      }
      history.forEach((job) => {
        const item = document.createElement('li');
        item.className = 'history-item';
        const target = appendTextElement(item, 'button', 'history-target', job.target.value);
        target.type = 'button';
        target.addEventListener('click', () => openJob(job.id));
        const open = appendTextElement(item, 'button', 'history-open', 'Open');
        open.type = 'button';
        open.setAttribute('aria-label', `Open lookup for ${job.target.value}`);
        open.addEventListener('click', () => openJob(job.id));
        const counts = job.summary.counts;
        appendTextElement(
          item,
          'p',
          'history-meta',
          `${job.target.kind} · ${job.mode} · ${counts.found} found · ${counts.failed + counts.blocked + counts.not_checked + counts.pending} unresolved`,
        );
        historyList.appendChild(item);
      });
    } catch (error) {
      historyList.replaceChildren();
      appendTextElement(historyList, 'li', 'empty-state', error.message);
    }
  }

  function revealJobAfterLayout() {
    if (!shouldRevealJob) return;
    shouldRevealJob = false;
    progressCard.scrollIntoView({ behavior: 'instant', block: 'start' });
  }

  async function refreshJob(jobId, generation) {
    if (!jobId || generation !== jobGeneration || inFlightJobId === jobId) return;
    inFlightJobId = jobId;
    try {
      const job = await request(`/quicklookupstatus?id=${encodeURIComponent(jobId)}`);
      if (generation !== jobGeneration || jobId !== activeJobId) return;
      updateCoverage(job);
      renderResults(job.results);
      revealJobAfterLayout();
      if (job.status === 'complete') {
        clearInterval(pollTimer);
        pollTimer = null;
        setRunning(false);
        loadHistory();
      }
    } catch (error) {
      if (generation !== jobGeneration || jobId !== activeJobId) return;
      clearInterval(pollTimer);
      pollTimer = null;
      showError(error.message);
    } finally {
      if (inFlightJobId === jobId) inFlightJobId = null;
    }
  }

  function openJob(jobId) {
    clearInterval(pollTimer);
    const generation = ++jobGeneration;
    activeJobId = jobId;
    shouldRevealJob = true;
    lastResultSignature = '';
    clearError();
    setRunning(true);
    progressCard.hidden = false;
    refreshJob(jobId, generation);
    pollTimer = setInterval(() => refreshJob(jobId, generation), 600);
  }

  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    const target = targetInput.value.trim();
    if (!target) {
      showError('Enter a lookup target.');
      targetInput.focus();
      return;
    }
    clearInterval(pollTimer);
    const generation = ++jobGeneration;
    activeJobId = null;
    shouldRevealJob = false;
    latestResults = [];
    lastResultSignature = '';
    resultsList.replaceChildren();
    resultsSection.hidden = true;
    progressCard.hidden = true;
    clearError();
    setRunning(true);
    try {
      const body = new URLSearchParams({ target, mode: modeInput.value });
      const started = await request('/quicklookupstart', {
        method: 'POST',
        headers: { 'Content-Type': 'application/x-www-form-urlencoded', Accept: 'application/json' },
        body: body.toString(),
      });
      if (generation !== jobGeneration) return;
      openJob(started.id);
    } catch (error) {
      if (generation !== jobGeneration) return;
      showError(error.message);
    }
  });

  filterButtons.forEach((button) => {
    button.addEventListener('click', () => {
      activeFilter = button.dataset.filter;
      filterButtons.forEach((item) => item.setAttribute('aria-pressed', String(item === button)));
      lastResultSignature = '';
      renderResults(latestResults);
    });
  });

  document.getElementById('history-refresh').addEventListener('click', loadHistory);
  loadHistory();
})();
