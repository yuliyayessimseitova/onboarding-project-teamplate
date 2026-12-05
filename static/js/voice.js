// Живая голосовая тренировка (этап 08): WebRTC с OpenAI Realtime через SDP-прокси нашего сервера.
// Ключ OpenAI в браузер не передаётся: браузер отправляет SDP-offer на свой сервер и получает answer.
// Субтитры здесь — только для удобства; источник для оценки — реплики, зафиксированные сервером.
(function () {
  'use strict';
  var root = document.getElementById('voice-app');
  if (!root) return;
  var d = root.dataset;
  var pc = null, dc = null, stream = null, timerId = null, left = parseInt(d.maxSeconds, 10), ended = false;
  function el(id) { return document.getElementById(id); }
  function status(text, bad) { var s = el('voice-status'); s.textContent = text; s.className = bad ? 'text-danger' : ''; }
  function sub(role, text) {
    if (!text) return;
    var p = document.createElement('p');
    p.className = 'mb-1 aio-sub-' + role;
    var b = document.createElement('strong');
    b.textContent = (role === 'employee' ? d.tYou : d.tClient) + ': ';
    p.appendChild(b);
    p.appendChild(document.createTextNode(text));
    var box = el('voice-subs'); box.appendChild(p); box.scrollTop = box.scrollHeight;
  }
  function controls(on) {
    ['btn-mute', 'btn-interrupt', 'btn-stop'].forEach(function (id) { el(id).disabled = !on; });
  }
  function tick() {
    left -= 1;
    var m = Math.max(0, Math.floor(left / 60)), s = Math.max(0, left % 60);
    el('voice-timer').textContent = m + ':' + (s < 10 ? '0' : '') + s;
    if (left <= 0) stop(d.tTimeout);
  }
  function cleanup() {
    if (timerId) clearInterval(timerId);
    timerId = null;
    if (dc) { try { dc.close(); } catch (e) { /* уже закрыт */ } }
    if (pc) { try { pc.close(); } catch (e) { /* уже закрыт */ } }
    if (stream) stream.getTracks().forEach(function (t) { t.stop(); });
    el('voice-mic').textContent = d.tMicOff;
    controls(false);
  }
  function post(url) {
    return fetch(url, { method: 'POST', credentials: 'same-origin', headers: { 'X-CSRFToken': d.csrf } });
  }
  function stop(message) {
    if (ended) return;
    ended = true;
    cleanup();
    status(message || d.tEnding);
    post(d.endUrl).then(function (r) { return r.json(); }).then(function (j) {
      window.location.href = j.result;
    }).catch(function () { status(d.tEndFailed, true); });
  }
  function fail(message, serverClosed) {
    if (ended) return;
    cleanup();
    status(message, true);
    el('voice-alt').hidden = false;
    if (!serverClosed) { ended = true; post(d.endUrl); }
    el('btn-start').disabled = true;
  }
  function onEvent(e) {
    var ev;
    try { ev = JSON.parse(e.data); } catch (x) { return; }
    if (ev.type === 'conversation.item.input_audio_transcription.completed') sub('employee', ev.transcript);
    else if (ev.type === 'response.output_audio_transcript.done') sub('customer', ev.transcript);
    else if (ev.type === 'error') status(d.tProviderError, true);
  }
  function start() {
    el('btn-start').disabled = true;
    status(d.tAskMic);
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia || !window.RTCPeerConnection) {
      fail(d.tNoSupport, false); return;
    }
    navigator.mediaDevices.getUserMedia({ audio: true }).then(function (s) {
      stream = s;
      el('voice-mic').textContent = d.tMicOn;
      pc = new RTCPeerConnection();
      pc.ontrack = function (e) { el('voice-audio').srcObject = e.streams[0]; };
      pc.onconnectionstatechange = function () {
        if (pc.connectionState === 'connected') status(d.tConnected);
        else if (pc.connectionState === 'failed') fail(d.tNetwork, false);
      };
      stream.getTracks().forEach(function (t) { pc.addTrack(t, stream); });
      dc = pc.createDataChannel('oai-events');
      dc.onmessage = onEvent;
      status(d.tConnecting);
      return pc.createOffer();
    }, function () {
      fail(d.tNoMic, false);
      throw new Error('mic');
    }).then(function (offer) {
      return pc.setLocalDescription(offer).then(function () {
        return fetch(d.sdpUrl, { method: 'POST', credentials: 'same-origin', body: offer.sdp,
                                 headers: { 'Content-Type': 'application/sdp', 'X-CSRFToken': d.csrf } });
      });
    }).then(function (r) {
      if (!r.ok) {
        return r.json().catch(function () { return {}; }).then(function (j) {
          fail(j.error || d.tFailed, true); throw new Error('sdp');
        });
      }
      return r.text();
    }).then(function (answer) {
      return pc.setRemoteDescription({ type: 'answer', sdp: answer });
    }).then(function () {
      controls(true);
      timerId = setInterval(tick, 1000);
    }).catch(function (e) {
      if (e && (e.message === 'mic' || e.message === 'sdp')) return;
      fail(d.tFailed, false);
    });
  }
  el('btn-start').addEventListener('click', start);
  el('btn-stop').addEventListener('click', function () { stop(); });
  el('btn-mute').addEventListener('click', function () {
    if (!stream) return;
    var on = !stream.getAudioTracks()[0].enabled;
    stream.getAudioTracks().forEach(function (t) { t.enabled = on; });
    el('btn-mute').textContent = on ? d.tMute : d.tUnmute;
    el('voice-mic').textContent = on ? d.tMicOn : d.tMicMuted;
  });
  el('btn-interrupt').addEventListener('click', function () {
    if (dc && dc.readyState === 'open') {
      dc.send(JSON.stringify({ type: 'response.cancel' }));
      dc.send(JSON.stringify({ type: 'output_audio_buffer.clear' }));
    }
  });
  // Закрытие вкладки во время разговора: закрываем сессию на сервере (иначе её закроет таймер сервера).
  window.addEventListener('pagehide', function () {
    if (!pc || ended) return;
    ended = true;
    cleanup();
    if (navigator.sendBeacon) {
      var f = new FormData();
      f.append('csrfmiddlewaretoken', d.csrf);
      navigator.sendBeacon(d.endUrl, f);
    }
  });
})();
