(() => {
  'use strict';

  const RETRY_MS = 3000;
  const CHANNEL_POLL_MS = 5000;
  const MAX_TRANSCRIPT_LINES = 200;
  const ICE_GATHERING_TIMEOUT_MS = 2000;

  const el = {
    status: document.getElementById('status'),
    channels: document.getElementById('channels'),
    join: document.getElementById('join-btn'),
    leave: document.getElementById('leave-btn'),
    volume: document.getElementById('volume'),
    transcript: document.getElementById('transcript'),
    audio: document.getElementById('audio'),
    fontUp: document.getElementById('font-up'),
    fontDown: document.getElementById('font-down'),
  };

  const state = {
    selected: null,
    active: null,
    channels: [],
    pc: null,
    sessionUrl: null,
    events: null,
    retryTimer: null,
    fontSize: parseFloat(localStorage.getItem('lt.fontSize')) || 1.25,
  };

  function setStatus(text, kind) {
    el.status.textContent = text;
    el.status.className = `status ${kind || 'idle'}`;
  }

  // ---- background playback (locked screen) -----------------------------------

  function channelName(code) {
    const channel = state.channels.find((c) => c.code === code);
    return channel ? channel.name : code;
  }

  // Safari (iOS 16.4+): declare this page as media playback so audio keeps running
  // in the background / with the screen locked and ignores the silent switch.
  function enablePlaybackAudioSession() {
    try {
      if (navigator.audioSession) navigator.audioSession.type = 'playback';
    } catch (e) {
      /* not supported */
    }
  }

  // Lock-screen / notification controls. Browsers treat pages with an active media
  // session as media players and are far less likely to suspend them in the background.
  function updateMediaSession() {
    if (!('mediaSession' in navigator)) return;
    const session = navigator.mediaSession;
    try {
      if (state.active) {
        session.metadata = new MediaMetadata({
          title: channelName(state.active),
          artist: 'Live Translation',
          album: location.host,
        });
        session.playbackState = 'playing';
      } else {
        session.playbackState = 'paused';
      }
      session.setActionHandler('play', () => join(state.active || state.selected));
      session.setActionHandler('pause', () => leave());
      session.setActionHandler('stop', () => leave());
    } catch (e) {
      /* partial Media Session support */
    }
  }

  // When the phone is unlocked / the tab returns, repair anything the OS suspended.
  function resumeIfNeeded() {
    if (document.visibilityState !== 'visible' || !state.active) return;
    const pcState = state.pc ? state.pc.connectionState : 'closed';
    if (!['connected', 'connecting', 'new'].includes(pcState)) {
      startAudio(state.active);
    } else if (el.audio.paused && el.audio.srcObject) {
      el.audio.play().catch(() => setStatus('Tap "Listen" to resume audio', 'warn'));
    }
    if (!isOriginalAudio(state.active) && (!state.events || state.events.readyState === EventSource.CLOSED)) {
      startText(state.active);
    }
    loadChannels();
  }

  // ---- channels --------------------------------------------------------------

  async function loadChannels() {
    try {
      const res = await fetch('/api/channels', { cache: 'no-store' });
      const channels = await res.json();
      renderChannels(channels);
    } catch (e) {
      // Reset so the channel buttons are rebuilt once the server is reachable again.
      delete el.channels.dataset.codes;
      el.channels.innerHTML = '<p class="hint">Could not load channels. Retrying…</p>';
    }
  }

  function renderChannels(channels) {
    state.channels = channels;
    const previous = el.channels.dataset.codes;
    const codes = JSON.stringify(channels);
    if (previous === codes) return;
    el.channels.dataset.codes = codes;
    el.channels.innerHTML = '';

    if (!channels.length) {
      if (state.active) leave('Channel no longer available');
      el.join.disabled = true;
      el.channels.innerHTML = '<p class="hint">No translation channels available yet.</p>';
      return;
    }

    // The channel the listener is tuned into was removed by the operator.
    if (state.active && !channels.some((c) => c.code === state.active)) {
      leave('Channel no longer available');
    }

    const params = new URLSearchParams(location.search);
    const preferred = state.selected || params.get('lang') || localStorage.getItem('lt.lang');

    for (const channel of channels) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'channel';
      btn.setAttribute('role', 'radio');
      btn.dataset.code = channel.code;
      btn.textContent = channel.name;
      btn.title = channel.code;
      btn.addEventListener('click', () => selectChannel(channel.code, true));
      el.channels.appendChild(btn);
    }

    const initial = channels.some((c) => c.code === preferred) ? preferred : channels[0].code;
    selectChannel(initial, false);
  }

  function selectChannel(code, userAction) {
    state.selected = code;
    localStorage.setItem('lt.lang', code);
    for (const btn of el.channels.querySelectorAll('.channel')) {
      btn.setAttribute('aria-checked', String(btn.dataset.code === code));
    }
    el.join.disabled = false;
    // Switching channel while listening: rejoin directly (we already have a user gesture).
    if (userAction && state.active && state.active !== code) {
      join(code);
    }
  }

  // ---- audio (WHEP) -------------------------------------------------------------

  function waitForIceGathering(pc) {
    if (pc.iceGatheringState === 'complete') return Promise.resolve();
    return new Promise((resolve) => {
      const timer = setTimeout(resolve, ICE_GATHERING_TIMEOUT_MS);
      pc.addEventListener('icegatheringstatechange', () => {
        if (pc.iceGatheringState === 'complete') {
          clearTimeout(timer);
          resolve();
        }
      });
    });
  }

  function scheduleRetry(code) {
    clearTimeout(state.retryTimer);
    state.retryTimer = setTimeout(() => {
      if (state.active === code) startAudio(code);
    }, RETRY_MS);
  }

  function closePeer() {
    if (state.pc) {
      state.pc.onconnectionstatechange = null;
      state.pc.close();
      state.pc = null;
    }
    if (state.sessionUrl) {
      fetch(state.sessionUrl, { method: 'DELETE' }).catch(() => {});
      state.sessionUrl = null;
    }
  }

  async function startAudio(code) {
    closePeer();
    const pc = new RTCPeerConnection({ iceServers: [] });
    state.pc = pc;
    pc.addTransceiver('audio', { direction: 'recvonly' });

    pc.ontrack = (event) => {
      el.audio.srcObject = event.streams[0] || new MediaStream([event.track]);
      el.audio.play().catch(() => setStatus('Tap "Listen" to start audio', 'warn'));
    };

    pc.onconnectionstatechange = () => {
      if (state.pc !== pc) return;
      switch (pc.connectionState) {
        case 'connected':
          setStatus('Listening', 'ok');
          break;
        case 'failed':
        case 'disconnected':
        case 'closed':
          setStatus('Connection lost – reconnecting…', 'warn');
          scheduleRetry(code);
          break;
        default:
          break;
      }
    };

    try {
      setStatus('Connecting…', 'warn');
      await pc.setLocalDescription(await pc.createOffer());
      await waitForIceGathering(pc);
      if (state.pc !== pc) return;

      const res = await fetch(`/whep/${encodeURIComponent(code)}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/sdp' },
        body: pc.localDescription.sdp,
      });
      if (state.pc !== pc) return;

      if (res.status === 404) {
        setStatus('Waiting for audio to start…', 'warn');
        scheduleRetry(code);
        return;
      }
      if (!res.ok) throw new Error(`HTTP ${res.status}`);

      state.sessionUrl = res.headers.get('Location');
      await pc.setRemoteDescription({ type: 'answer', sdp: await res.text() });
    } catch (e) {
      if (state.pc !== pc) return;
      setStatus('Server not reachable – retrying…', 'err');
      scheduleRetry(code);
    }
  }

  // ---- text (SSE) -----------------------------------------------------------------

  function isOriginalAudio(code) {
    return state.channels.some((channel) => channel.code === code && channel.kind === 'original');
  }

  function clearTranscript(hint) {
    el.transcript.innerHTML = '';
    if (hint) {
      const p = document.createElement('p');
      p.className = 'hint';
      p.textContent = hint;
      el.transcript.appendChild(p);
    }
  }

  function appendTranscript(text) {
    const hint = el.transcript.querySelector('.hint');
    if (hint) hint.remove();

    const nearBottom =
      el.transcript.scrollHeight - el.transcript.scrollTop - el.transcript.clientHeight < 80;

    const previous = el.transcript.querySelector('p.latest');
    if (previous) previous.classList.remove('latest');

    const p = document.createElement('p');
    p.className = 'latest';
    p.textContent = text;
    el.transcript.appendChild(p);

    while (el.transcript.children.length > MAX_TRANSCRIPT_LINES) {
      el.transcript.firstElementChild.remove();
    }
    if (nearBottom) el.transcript.scrollTop = el.transcript.scrollHeight;
  }

  function startText(code) {
    stopText();
    if (isOriginalAudio(code)) {
      clearTranscript('Original microphone audio - no transcript.');
      return;
    }
    clearTranscript('Waiting for translated text…');
    const events = new EventSource(`/events?lang=${encodeURIComponent(code)}`);
    events.onmessage = (event) => {
      try {
        appendTranscript(JSON.parse(event.data).text);
      } catch (e) {
        /* ignore malformed events */
      }
    };
    state.events = events;
  }

  function stopText() {
    if (state.events) {
      state.events.close();
      state.events = null;
    }
  }

  // ---- join / leave -----------------------------------------------------------

  function join(code) {
    if (!code) return;
    clearTimeout(state.retryTimer);
    state.active = code;
    el.join.hidden = true;
    el.leave.hidden = false;
    enablePlaybackAudioSession();
    // Must be triggered by a user gesture so that browsers allow audio playback.
    el.audio.play().catch(() => {});
    startText(code);
    startAudio(code);
    updateMediaSession();
  }

  function leave(reason) {
    clearTimeout(state.retryTimer);
    state.active = null;
    closePeer();
    stopText();
    el.audio.srcObject = null;
    el.join.hidden = false;
    el.leave.hidden = true;
    setStatus(typeof reason === 'string' ? reason : 'Stopped', typeof reason === 'string' ? 'warn' : 'idle');
    updateMediaSession();
  }

  // ---- misc ---------------------------------------------------------------------

  function applyFontSize() {
    document.documentElement.style.setProperty('--transcript-size', `${state.fontSize}rem`);
    localStorage.setItem('lt.fontSize', String(state.fontSize));
  }

  el.join.addEventListener('click', () => join(state.selected));
  el.leave.addEventListener('click', () => leave());
  el.volume.addEventListener('input', () => { el.audio.volume = parseFloat(el.volume.value); });
  el.fontUp.addEventListener('click', () => { state.fontSize = Math.min(3, state.fontSize + 0.125); applyFontSize(); });
  el.fontDown.addEventListener('click', () => { state.fontSize = Math.max(0.75, state.fontSize - 0.125); applyFontSize(); });
  window.addEventListener('pagehide', closePeer);
  document.addEventListener('visibilitychange', resumeIfNeeded);
  window.addEventListener('pageshow', resumeIfNeeded);
  window.addEventListener('online', resumeIfNeeded);

  applyFontSize();
  loadChannels();
  setInterval(loadChannels, CHANNEL_POLL_MS);
})();
