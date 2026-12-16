/* Agent Execution Activity rendering & live SSE streaming */
(function () {
  function statusBadge(status) {
    if (status === 'completed') return { cls: 'badge-completed', label: 'Completed' };
    if (status === 'failed' || status === 'killed') return { cls: 'badge-failed', label: status === 'killed' ? 'Stopped' : 'Failed' };
    if (status === 'awaiting_human') return { cls: 'badge-approval', label: 'Requires approval' };
    return { cls: 'badge-running', label: status === 'planning' ? 'Planning' : 'Running' };
  }

  function specialistLabel(name) {
    const labels = {
      browser: 'Browser Specialist',
      research: 'Research Specialist',
      coding: 'Coding Specialist',
      document: 'Document Specialist',
      general: 'Workspace Agent',
    };
    return labels[name] || 'Workspace Agent';
  }

  function isImageArtifact(path) {
    return /\.(png|jpg|jpeg)$/i.test(path);
  }

  function renderActivityPanel(container, runData, openByDefault) {
    if (!runData) {
      container.innerHTML = '';
      return;
    }

    const existingDetails = container.querySelector('details.agent-activity');
    const shouldBeOpen = existingDetails ? existingDetails.open : Boolean(openByDefault);
    const badge = statusBadge(runData.status);

    const details = document.createElement('details');
    details.className = 'agent-activity';
    details.open = shouldBeOpen;

    const summary = document.createElement('summary');
    summary.className = 'agent-activity-summary';

    const left = document.createElement('div');
    left.className = 'agent-activity-left';

    const pill = document.createElement('span');
    pill.className = `status-pill ${badge.cls}`;
    const dot = document.createElement('span');
    dot.className = 'status-dot';
    const label = document.createElement('span');
    label.textContent = badge.label;
    pill.appendChild(dot);
    pill.appendChild(label);

    const taskSpan = document.createElement('span');
    taskSpan.className = 'agent-activity-task';
    taskSpan.textContent = runData.current_task || `${specialistLabel(runData.active_specialist)}`;

    left.appendChild(pill);
    left.appendChild(taskSpan);

    const right = document.createElement('div');
    right.className = 'agent-activity-right';
    const stepCount = (runData.steps || []).length;
    right.textContent = `${specialistLabel(runData.active_specialist)} · ${stepCount} step${stepCount === 1 ? '' : 's'}`;

    summary.appendChild(left);
    summary.appendChild(right);
    details.appendChild(summary);

    const body = document.createElement('div');
    body.className = 'agent-activity-details';

    const meta = document.createElement('div');
    meta.className = 'activity-meta-grid';
    const verificationText =
      runData.task_verification === 'passed'
        ? 'Trusted checks passed'
        : runData.task_verification === 'failed'
        ? 'Trusted checks failed'
        : 'Not independently verified';
    meta.innerHTML = '';
    [
      `Specialist: ${specialistLabel(runData.active_specialist)}`,
      `Model: ${runData.model || 'configured'}`,
      `Verification: ${verificationText}`,
    ].forEach((txt) => {
      const span = document.createElement('span');
      span.textContent = txt;
      meta.appendChild(span);
    });
    body.appendChild(meta);

    if (runData.plan && runData.plan.length > 0) {
      const planOl = document.createElement('ol');
      planOl.className = 'activity-plan';
      runData.plan.forEach((stepText) => {
        const li = document.createElement('li');
        li.textContent = stepText;
        planOl.appendChild(li);
      });
      body.appendChild(planOl);
    }

    if (runData.steps && runData.steps.length > 0) {
      const stepsWrap = document.createElement('div');
      stepsWrap.className = 'activity-steps';
      runData.steps.forEach((s) => {
        const stepEl = document.createElement('div');
        stepEl.className = 'activity-step';

        const head = document.createElement('div');
        head.className = 'activity-step-head';
        const title = document.createElement('span');
        title.textContent = `${s.index}. ${s.tool || s.type}`;
        const state = document.createElement('span');
        state.textContent = s.success === false ? 'failed' : s.verification_status === 'blocked' ? 'approval needed' : 'done';
        head.appendChild(title);
        head.appendChild(state);
        stepEl.appendChild(head);

        if (s.output) {
          const out = document.createElement('div');
          out.className = 'activity-step-out';
          out.textContent = s.output;
          stepEl.appendChild(out);
        }
        if (s.error) {
          const err = document.createElement('div');
          err.className = 'activity-step-err';
          err.textContent = s.error;
          stepEl.appendChild(err);
        }
        stepsWrap.appendChild(stepEl);
      });
      body.appendChild(stepsWrap);
    }

    details.appendChild(body);
    container.replaceChildren(details);

    if (runData.artifacts && runData.artifacts.length > 0) {
      const strip = document.createElement('div');
      strip.className = 'artifact-strip';
      runData.artifacts.forEach((artPath) => {
        const href = `/api/artifacts/file?path=${encodeURIComponent(artPath)}`;
        const link = document.createElement('a');
        link.className = 'artifact-chip';
        link.href = href;
        link.target = '_blank';
        link.rel = 'noopener';
        link.textContent = artPath;
        strip.appendChild(link);

        if (isImageArtifact(artPath)) {
          const img = document.createElement('img');
          img.className = 'artifact-preview-img';
          img.src = href;
          img.alt = `Artifact ${artPath}`;
          img.onerror = () => img.remove();
          strip.appendChild(img);
        }
      });
      container.appendChild(strip);
    }
  }

  function watchRun(runId, { onUpdate, onDone, onError }) {
    let closed = false;
    let pollTimer = null;
    const terminal = new Set(['completed', 'failed', 'killed', 'awaiting_human']);

    async function pollOnce() {
      if (closed) return;
      try {
        const resp = await fetch(`/api/runs/${encodeURIComponent(runId)}`);
        if (!resp.ok) throw new Error('Failed to fetch run status.');
        const snapshot = await resp.json();
        onUpdate(snapshot);
        if (terminal.has(snapshot.status)) {
          closed = true;
          onDone(snapshot);
          return;
        }
      } catch (err) {
        if (!closed && onError) onError(err);
      }
      if (!closed) {
        pollTimer = setTimeout(pollOnce, 900);
      }
    }

    if (window.EventSource) {
      const source = new EventSource(`/api/runs/${encodeURIComponent(runId)}/events`);
      source.addEventListener('snapshot', (e) => {
        if (closed) return;
        const snapshot = JSON.parse(e.data);
        onUpdate(snapshot);
      });
      source.addEventListener('done', (e) => {
        if (closed) return;
        closed = true;
        source.close();
        const snapshot = JSON.parse(e.data);
        onUpdate(snapshot);
        onDone(snapshot);
      });
      source.onerror = () => {
        source.close();
        if (!closed) {
          pollOnce();
        }
      };
      return () => {
        closed = true;
        source.close();
        if (pollTimer) clearTimeout(pollTimer);
      };
    }

    pollOnce();
    return () => {
      closed = true;
      if (pollTimer) clearTimeout(pollTimer);
    };
  }

  window.XALGVAgentStatus = {
    renderActivityPanel,
    watchRun,
  };
})();
