// Semua kode browser ada di file ini agar mudah diikuti.

const app = document.querySelector("#app");
const roomPattern = /^[A-Z0-9-]{4,32}$/;
const SIGNAL_BIT_WIDTH = 34;
const MAX_MESSAGE_CHARS = 5955;

let username = "";
let closeActiveRoom = null;
let pendingRoomKey = "";

function escapeHtml(text) {
  return String(text).replace(/[&<>"']/g, (character) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  }[character]));
}

function normalizeRoomId(value) {
  return String(value || "").trim().toUpperCase().replace(/\s+/g, "");
}

// Teks diubah menjadi bilangan Extended ASCII (kode 0-255, tabel Windows-1252
// seperti di ascii-code.com), satu karakter = satu byte (8 bit data).
// Contoh: "€" = 128 (0x80), "é" = 233 (0xE9). Emoji tidak ada di tabel ini.
const extendedAsciiDecoder = new TextDecoder("windows-1252");
const characterToByte = new Map(
  Array.from({ length: 256 }, (_, byte) => [
    extendedAsciiDecoder.decode(Uint8Array.of(byte)),
    byte,
  ]),
);

function isAscii(text) {
  return [...text].every((character) => characterToByte.has(character));
}

function asciiToBytes(text) {
  return Uint8Array.from([...text], (character) => characterToByte.get(character));
}

function bytesToText(bytes) {
  return extendedAsciiDecoder.decode(bytes);
}

function bytesToBase64(bytes) {
  let binary = "";
  bytes.forEach((value) => { binary += String.fromCharCode(value); });
  return btoa(binary);
}

function bytesToBase64Url(bytes) {
  return bytesToBase64(bytes).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/g, "");
}

function base64UrlToBytes(value) {
  if (!/^[A-Za-z0-9_-]+$/.test(value)) throw new Error("Kode enkripsi tidak valid.");
  const base64 = value.replace(/-/g, "+").replace(/_/g, "/");
  return Uint8Array.from(atob(base64 + "=".repeat((4 - base64.length % 4) % 4)), (character) => character.charCodeAt(0));
}

function createRoomKey() {
  return bytesToBase64Url(crypto.getRandomValues(new Uint8Array(32)));
}

function validateRoomKey(value) {
  return base64UrlToBytes(value).length === 32;
}

function packFrameBits(bits) {
  const packed = new Uint8Array(Math.ceil(bits.length / 8));
  for (let index = 0; index < bits.length; index += 1) {
    if (bits[index] === "1") packed[Math.floor(index / 8)] |= 1 << (7 - (index % 8));
  }
  return packed;
}

function unpackFrameBits(packed, frameCount) {
  if (!Number.isInteger(frameCount) || frameCount < 1 || frameCount > MAX_MESSAGE_CHARS) return null;
  const bitCount = frameCount * 11;
  if (packed.length !== Math.ceil(bitCount / 8)) return null;
  let bits = "";
  for (let index = 0; index < bitCount; index += 1) {
    bits += (packed[Math.floor(index / 8)] >> (7 - (index % 8))) & 1;
  }
  return bits;
}

function frameCountAdditionalData(frameCount) {
  const data = new Uint8Array(4);
  new DataView(data.buffer).setUint32(0, frameCount);
  return data;
}

async function encryptFrame(frameBits, roomKey) {
  if (!frameBits || frameBits.length % 11 !== 0 || !/^[01]+$/.test(frameBits)) {
    throw new Error("Frame pesan tidak valid.");
  }
  const key = await crypto.subtle.importKey(
    "raw",
    base64UrlToBytes(roomKey),
    { name: "AES-GCM" },
    false,
    ["encrypt"],
  );
  const iv = crypto.getRandomValues(new Uint8Array(12));
  const cipher = await crypto.subtle.encrypt(
    { name: "AES-GCM", iv, additionalData: frameCountAdditionalData(frameBits.length / 11) },
    key,
    packFrameBits(frameBits),
  );
  return {
    frameCount: frameBits.length / 11,
    iv: bytesToBase64Url(iv),
    cipher: bytesToBase64Url(new Uint8Array(cipher)),
  };
}

async function decryptFrame(envelope, roomKey) {
  if (
    !Number.isInteger(envelope.frameCount)
    || envelope.frameCount < 1
    || envelope.frameCount > MAX_MESSAGE_CHARS
  ) throw new Error("Jumlah frame tidak valid.");
  const key = await crypto.subtle.importKey(
    "raw",
    base64UrlToBytes(roomKey),
    { name: "AES-GCM" },
    false,
    ["decrypt"],
  );
  const plaintext = await crypto.subtle.decrypt(
    {
      name: "AES-GCM",
      iv: base64UrlToBytes(envelope.iv),
      additionalData: frameCountAdditionalData(envelope.frameCount),
    },
    key,
    base64UrlToBytes(envelope.cipher),
  );
  const frameBits = unpackFrameBits(new Uint8Array(plaintext), envelope.frameCount);
  if (!frameBits) throw new Error("Panjang frame terenkripsi tidak valid.");
  return frameBits;
}

function frameBitsToBytes(bits) {
  if (!bits || bits.length % 11 !== 0 || !/^[01]+$/.test(bits)) return null;
  const bytes = [];
  for (let index = 0; index < bits.length; index += 11) {
    const frame = bits.slice(index, index + 11);
    const data = frame.slice(1, 9);
    if (
      frame[0] !== "1"
      || frame[9] !== String([...data].filter((bit) => bit === "1").length % 2)
      || frame[10] === data[7]
    ) return null;
    bytes.push(Number.parseInt(data, 2));
  }
  return Uint8Array.from(bytes);
}

function bytesToBinary(bytes) {
  return [...bytes]
    .map((value) => value.toString(2).padStart(8, "0"))
    .join("");
}

function bytesToHex(bytes) {
  return [...bytes]
    .map((value) => value.toString(16).padStart(2, "0").toUpperCase())
    .join(" ");
}

function createSignalFrame(bytes) {
  const dataBits = bytesToBinary(bytes);
  const byteBits = dataBits.match(/.{8}/g) || [];
  const frames = byteBits.map((byte) => {
    const parityBit = [...byte].filter((bit) => bit === "1").length % 2 === 0 ? "0" : "1";
    const startBit = "1";
    const endBit = byte[7] === "1" ? "0" : "1";

    return {
      bits: `${startBit}${byte}${parityBit}${endBit}`,
      labels: [
        { name: "START", value: startBit, width: SIGNAL_BIT_WIDTH },
        { name: "DATA", value: "8 bit", width: 8 * SIGNAL_BIT_WIDTH },
        { name: "PARITY", value: parityBit, width: SIGNAL_BIT_WIDTH },
        { name: "END", value: endBit, width: SIGNAL_BIT_WIDTH },
      ],
    };
  });
  const bits = frames.map((frame) => frame.bits).join("");

  return {
    bits,
    labels: frames.flatMap((frame) => frame.labels),
    dataBits,
  };
}

// Frame bit dipakai untuk visualisasi; record database menyimpan bitstream
// terkemas dan ciphertext AES-GCM.
function encodeStoredMessage(bytes) {
  return createSignalFrame(bytes).bits;
}

function createSignalImage(frameBits) {
  // Satu bit memiliki dua bagian. Setiap bit selalu berganti level di tengah.
  const bitWidth = SIGNAL_BIT_WIDTH;
  const leftMargin = 30;
  const signalWidth = frameBits.length * bitWidth;
  const signalEnd = leftMargin + signalWidth;
  const imageWidth = signalEnd + 1;
  const high = 43;
  const low = 93;
  let level = 0;

  let path = `M ${leftMargin} ${level ? high : low}`;
  let bitLabels = "";

  frameBits.split("").forEach((bit, index) => {
    const left = leftMargin + index * bitWidth;
    const middle = left + bitWidth / 2;
    const right = left + bitWidth;

    // Level awal LOW; bit 0 bertransisi di awal bit, dan semua bit di tengah.
    if (bit === "0") {
      level ^= 1;
      path += ` L ${left} ${level ? high : low}`;
    }

    path += ` L ${middle} ${level ? high : low}`;
    level ^= 1;
    path += ` L ${middle} ${level ? high : low} L ${right} ${level ? high : low}`;

    bitLabels += `
      <text x="${left + bitWidth / 2}" y="18" text-anchor="middle">${bit}</text>
      <line x1="${left}" y1="27" x2="${left}" y2="104" class="grid"/>`;
  });

  const svg = `
    <svg xmlns="http://www.w3.org/2000/svg" width="${imageWidth}" height="120"
         viewBox="0 0 ${imageWidth} 120">
      <style>
        text { font: 12px system-ui, sans-serif; fill: #f2c8f5; }
        .level { font-weight: bold; }
        .grid { stroke: #d99ae155; stroke-dasharray: 3 3; }
        .guide { stroke: #d99ae133; stroke-dasharray: 2 4; }
        .signal { stroke: #f8d8fa; stroke-width: 3; stroke-linejoin: round; }
      </style>
      <rect width="100%" height="100%" fill="#61006f"/>
      <text x="8" y="48" class="level">H</text>
      <text x="8" y="98" class="level">L</text>
      <line x1="${leftMargin}" y1="${high}" x2="${imageWidth}" y2="${high}" class="guide"/>
      <line x1="${leftMargin}" y1="${low}" x2="${imageWidth}" y2="${low}" class="guide"/>
      ${bitLabels}
      <line x1="${signalEnd}" y1="27" x2="${signalEnd}" y2="104" class="grid"/>
      <path d="${path}" class="signal" fill="none"/>
    </svg>`;

  return `data:image/svg+xml;charset=UTF-8,${encodeURIComponent(svg)}`;
}

function navigation(activePage) {
  return `
    <header class="navigation">
      <div class="navigation-inner">
        <a href="#/home">P2P Chat</a>
        <nav>
          <a href="#/home">Beranda</a>
          <a href="#/profile">Profil</a>
        </nav>
      </div>
    </header>`;
}

async function api(path, options = {}) {
  const requestOptions = { credentials: "include", ...options };
  const headers = { ...requestOptions.headers };
  if (requestOptions.body) headers["Content-Type"] = "application/json";

  const response = await fetch(path, {
    ...requestOptions,
    headers,
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.message || "Permintaan gagal.");
  return data;
}

function showEntryPage(mode = "login", message = "") {
  const isLogin = mode === "login";
  app.innerHTML = `
    <main class="center">
      <section class="card small-card">
        <div class="logo">P2P</div>
        <h1>${isLogin ? "Masuk" : "Daftar"} ke P2P Chat</h1>
        <p class="muted">Pesan dikirim langsung antar-browser melalui WebRTC.</p>
        <form id="auth-form" class="form">
          <label>
            Username
            <input id="username-input" maxlength="100" required autofocus>
          </label>
          <label>
            Password
            <input id="password-input" type="password" minlength="8" maxlength="72" required>
          </label>
          <div id="auth-error" class="error">${escapeHtml(message)}</div>
          <button type="submit">${isLogin ? "Masuk" : "Daftar"}</button>
        </form>
        <p class="muted">${isLogin ? "Belum punya akun?" : "Sudah punya akun?"}
          <a href="#/${isLogin ? "register" : "login"}">${isLogin ? "Daftar" : "Masuk"}</a>
        </p>
      </section>
    </main>`;

  document.querySelector("#auth-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const error = document.querySelector("#auth-error");
    try {
      const data = await api(`/api/${isLogin ? "login" : "register"}`, {
        method: "POST",
        body: JSON.stringify({
          username: document.querySelector("#username-input").value.trim(),
          password: document.querySelector("#password-input").value,
        }),
      });
      username = data.username;
      location.hash = "#/home";
    } catch (requestError) {
      error.textContent = requestError.message;
    }
  });
}

function showHomePage(initialError = "") {
  app.innerHTML = `
    ${navigation("home")}
    <main class="content">
      <h1>Selamat datang, ${escapeHtml(username)}!</h1>
      <p class="muted">Satu room dapat digunakan oleh maksimal dua orang.</p>
      <div class="columns">
        <section class="card">
          <h2>Buat room baru</h2>
          <p class="muted">Kunci AES-GCM acak dibuat terpisah dari Room ID. Bagikan keduanya lewat kanal tepercaya.</p>
          <button id="generate-room">Buat Room ID</button>
          <div id="new-room"></div>
        </section>
        <section class="card">
          <h2>Gabung ke room</h2>
          <form id="join-form" class="form">
            <label>Room ID
              <input id="room-input" maxlength="32" placeholder="Contoh: ABCD-2345" required>
            </label>
            <label>Kode enkripsi (43 karakter)
              <input id="room-key-input" type="password" minlength="43" maxlength="43"
                     autocomplete="off" required>
            </label>
            <div id="join-error" class="error">${escapeHtml(initialError)}</div>
            <button type="submit">Gabung</button>
          </form>
        </section>
      </div>
    </main>`;

  document.querySelector("#generate-room").addEventListener("click", async (event) => {
    // Room ID dibuat di server agar dicek dulu ke database (tidak duplikat).
    const button = event.currentTarget;
    const output = document.querySelector("#new-room");
    button.disabled = true;
    let newRoom;
    let newRoomKey;
    try {
      ({ roomId: newRoom } = await api("/api/rooms", { method: "POST" }));
      newRoomKey = createRoomKey();
    } catch (requestError) {
      output.innerHTML = `<div class="error">${escapeHtml(requestError.message)}</div>`;
      return;
    } finally {
      button.disabled = false;
    }
    output.innerHTML = `
      <p>Room ID: <code>${escapeHtml(newRoom)}</code></p>
      <p>Kunci rahasia: <code>${escapeHtml(newRoomKey)}</code></p>
      <p class="muted">Kirim kunci melalui kanal tepercaya yang berbeda. Kunci tidak disimpan di server.</p>
      <button id="open-room" class="secondary">Masuk ke room</button>`;
    document.querySelector("#open-room").addEventListener("click", () => {
      pendingRoomKey = newRoomKey;
      location.hash = `#/room/${newRoom}`;
    });
  });

  document.querySelector("#join-form").addEventListener("submit", (event) => {
    event.preventDefault();
    const roomId = normalizeRoomId(document.querySelector("#room-input").value);
    const error = document.querySelector("#join-error");

    if (!roomPattern.test(roomId)) {
      error.textContent = "Room ID harus 4-32 karakter.";
      return;
    }
    const roomKey = document.querySelector("#room-key-input").value.trim();
    try {
      if (!validateRoomKey(roomKey)) throw new Error("Panjang kunci harus 32 byte.");
    } catch {
      error.textContent = "Kode enkripsi tidak valid. Masukkan kunci 43 karakter yang dibagikan pembuat room.";
      return;
    }

    pendingRoomKey = roomKey;
    location.hash = `#/room/${roomId}`;
  });
}

function showProfilePage() {
  app.innerHTML = `
    ${navigation("profile")}
    <main class="content">
      <section class="card small-card">
        <div class="logo">${escapeHtml(username[0].toUpperCase())}</div>
        <p class="muted">USERNAME</p>
        <h1>${escapeHtml(username)}</h1>
        <button id="logout">Reset / Keluar</button>
        <div id="logout-error" class="error"></div>
      </section>
    </main>`;

  document.querySelector("#logout").addEventListener("click", async (event) => {
    const button = event.currentTarget;
    const error = document.querySelector("#logout-error");
    button.disabled = true;
    try {
      await api("/api/logout", { method: "POST" });
      username = "";
      pendingRoomKey = "";
      location.hash = "#/login";
    } catch (requestError) {
      error.textContent = requestError.message;
      button.disabled = false;
    }
  });
}

function statusLabel(name, value) {
  const goodValues = ["connected", "open", "completed"];
  const badValues = ["failed", "error", "closed", "room-full", "disconnected"];
  const className = goodValues.includes(value) ? "good" : badValues.includes(value) ? "bad" : "";
  return `<span class="${className}">${name}: ${value}</span>`;
}

function showRoomPage(roomId, roomKey) {
  app.innerHTML = `
    <div class="room">
      <header class="room-header">
        <div class="room-header-inner">
          <a href="#/home" id="back-home">← Beranda</a>
          <h1>Room <code>${roomId}</code></h1>
          <div class="muted">Kamu: ${escapeHtml(username)} · Lawan: <b id="peer-name">menunggu...</b></div>
          <div id="statuses" class="status"></div>
          <div id="room-error" class="error"></div>
        </div>
      </header>
      <section id="metrics-panel" class="metrics-panel" aria-live="polite"></section>
      <main id="messages" class="messages"></main>
      <footer class="composer">
        <form id="message-form">
          <input id="message-input" maxlength="${MAX_MESSAGE_CHARS}" disabled
                 placeholder="Menunggu koneksi P2P...">
          <button disabled>Kirim</button>
        </form>
      </footer>
    </div>`;

  closeActiveRoom = startWebRTC(roomId, roomKey);

  document.querySelector("#back-home").addEventListener("click", (event) => {
    event.preventDefault();

    // Putuskan session room sebelum berpindah ke halaman beranda.
    closeActiveRoom?.();
    closeActiveRoom = null;
    location.hash = "#/home";
  });
}

function startWebRTC(roomId, roomKey) {
  const socket = io();
  const statuses = { signaling: "connecting", peer: "waiting", ice: "new", channel: "closed" };
  const messages = document.querySelector("#messages");
  const input = document.querySelector("#message-input");
  const sendButton = document.querySelector("#message-form button");
  const metrics = {
    startedAt: performance.now(),
    signalingMs: null,
    connectionMs: null,
    historyMs: null,
    serverHistoryMs: null,
    historyCount: 0,
    iceRoute: "menunggu",
    sent: 0,
    delivered: 0,
    persisted: 0,
    rtts: [],
  };
  const pendingMessages = new Map();
  let activeRoomKey = roomKey;
  let historyRequestedAt = metrics.startedAt;
  const iceServersPromise = api("/api/ice-config")
    .then((config) => config.iceServers)
    .catch((error) => {
      document.querySelector("#room-error").textContent = error.message;
      return null;
    });
  let peerConnection = null;
  let dataChannel = null;
  let remoteSocketId = null;
  let waitingCandidates = [];
  let isClosed = false;

  function updateStatus() {
    document.querySelector("#statuses").innerHTML = [
      statusLabel("Signaling", statuses.signaling),
      statusLabel("Peer", statuses.peer),
      statusLabel("ICE", statuses.ice),
      statusLabel("DataChannel", statuses.channel),
    ].join("");

    const ready = statuses.channel === "open";
    input.disabled = !ready;
    sendButton.disabled = !ready;
    renderMetrics();
  }

  function renderMetrics() {
    const panel = document.querySelector("#metrics-panel");
    if (!panel) return;
    const averageRtt = metrics.rtts.length
      ? metrics.rtts.reduce((sum, value) => sum + value, 0) / metrics.rtts.length
      : null;
    const values = [
      ["Waktu buka DataChannel", metrics.connectionMs],
      ["Latensi RTT rata-rata", averageRtt],
      ["Pengambilan riwayat", metrics.historyMs],
      ["Waktu query riwayat server", metrics.serverHistoryMs],
    ];
    const bars = values.filter(([, value]) => Number.isFinite(value));
    const maxValue = Math.max(1, ...bars.map(([, value]) => value));
    panel.innerHTML = `
      <details>
        <summary>Pengukuran sesi (hasil langsung dari browser ini)</summary>
        <table>
          <thead><tr><th>Indikator</th><th>Hasil</th></tr></thead>
          <tbody>
            <tr><td>Waktu signaling</td><td>${metrics.signalingMs === null ? "menunggu" : `${metrics.signalingMs.toFixed(1)} ms`}</td></tr>
            <tr><td>Waktu koneksi P2P hingga DataChannel terbuka</td><td>${metrics.connectionMs === null ? "menunggu" : `${metrics.connectionMs.toFixed(1)} ms`}</td></tr>
            <tr><td>Tipe kandidat ICE terpilih (lokal / peer)</td><td>${metrics.iceRoute}</td></tr>
            <tr><td>Pesan terkirim / diterima</td><td>${metrics.delivered} / ${metrics.sent} (${metrics.sent ? `${((metrics.delivered / metrics.sent) * 100).toFixed(1)}%` : "belum ada"})</td></tr>
            <tr><td>Pesan tersimpan di server</td><td>${metrics.persisted}</td></tr>
            <tr><td>Jumlah riwayat dimuat</td><td>${metrics.historyCount}</td></tr>
            <tr><td>Latensi RTT rata-rata</td><td>${averageRtt === null ? "menunggu pesan balasan" : `${averageRtt.toFixed(1)} ms`}</td></tr>
            <tr><td>Waktu pengambilan riwayat (client)</td><td>${metrics.historyMs === null ? "menunggu" : `${metrics.historyMs.toFixed(1)} ms`}</td></tr>
            <tr><td>Waktu query riwayat (server)</td><td>${metrics.serverHistoryMs === null ? "menunggu" : `${metrics.serverHistoryMs.toFixed(1)} ms`}</td></tr>
          </tbody>
        </table>
        <div class="metric-chart" role="img" aria-label="Grafik durasi sesi">
          ${bars.map(([label, value]) => `
            <div class="metric-bar-row">
              <span>${label}</span>
              <div><i style="width:${Math.max(1, (value / maxValue) * 100)}%"></i></div>
              <b>${value.toFixed(1)} ms</b>
            </div>`).join("")}
        </div>
        <small>RTT dihitung dari pengiriman sampai balasan browser lawan; bukan latensi satu arah. Data ini hanya untuk sesi ini.</small>
      </details>`;
  }

  function showSystemMessage(text) {
    messages.insertAdjacentHTML("beforeend", `<div class="system">${escapeHtml(text)}</div>`);
  }

  function showChatMessage(dataBytes, sender, outgoing, timestamp) {
    const signal = createSignalFrame(dataBytes);
    const frameCount = signal.bits.length / 11;
    messages.insertAdjacentHTML("beforeend", `
      <article class="message ${outgoing ? "outgoing" : ""}">
        <div class="meta">${escapeHtml(sender)} · ${new Date(timestamp).toLocaleTimeString("id-ID")}</div>
        <div class="signal-card">
          <div class="signal-title">
            DIFFERENTIAL MANCHESTER · EVEN PARITY
            <span>${frameCount} FRAME · ${signal.bits.length} BIT</span>
          </div>
          <div class="signal-scroll">
            <div class="signal-labels">
              ${signal.labels.map((label) => `
                <span class="signal-label ${label.name.toLowerCase()}" style="width:${label.width}px">
                  ${label.name}<b>${label.value}</b>
                </span>`).join("")}
            </div>
            <img class="signal-image"
                 src="${createSignalImage(signal.bits)}"
                 alt="Gambar sinyal Differential Manchester">
          </div>
          <div class="signal-help">
            Setiap byte: START 1 + 8 bit DATA + PARITY genap + END
          </div>
          <div class="signal-data">
            <div><b>HEX</b> ${bytesToHex(dataBytes)}</div>
            <div><b>DATA</b> ${signal.dataBits}</div>
            <div><b>FRAME</b> ${signal.bits}</div>
          </div>
          <button type="button" class="translate-button secondary">Terjemahkan</button>
          <form class="translation-form form" hidden>
            <label>
              Password akun
              <input type="password" name="password" minlength="8" maxlength="72"
                     autocomplete="current-password" required>
            </label>
            <div class="translation-error error" role="alert"></div>
            <button type="submit">Buka teks asli</button>
          </form>
          <div class="translated-text" hidden></div>
        </div>
      </article>`);

    const message = messages.lastElementChild;
    const translateButton = message.querySelector(".translate-button");
    const form = message.querySelector(".translation-form");
    const passwordInput = form.elements.password;
    const error = message.querySelector(".translation-error");
    const translatedText = message.querySelector(".translated-text");
    translateButton.addEventListener("click", () => {
      translateButton.hidden = true;
      form.hidden = false;
      passwordInput.focus();
    });

    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const submitButton = form.querySelector('button[type="submit"]');
      submitButton.disabled = true;
      error.textContent = "";
      try {
        await api("/api/verify-password", {
          method: "POST",
          body: JSON.stringify({ password: passwordInput.value }),
        });
        translatedText.textContent = bytesToText(dataBytes);
        translatedText.hidden = false;
        form.hidden = true;
      } catch (requestError) {
        error.textContent = requestError.message;
      } finally {
        passwordInput.value = "";
        submitButton.disabled = false;
      }
    });

    messages.scrollTop = messages.scrollHeight;
  }

  function setupDataChannel(channel) {
    dataChannel = channel;
    statuses.channel = channel.readyState;
    updateStatus();

    channel.onopen = () => {
      if (metrics.connectionMs === null) {
        metrics.connectionMs = performance.now() - metrics.startedAt;
      }
      statuses.channel = "open";
      updateStatus();
      showSystemMessage("DataChannel terbuka. Pesan dikirim langsung.");
      channel.send(JSON.stringify({ type: "hello", username }));
    };

    channel.onclose = () => {
      statuses.channel = "closed";
      updateStatus();
    };

    channel.onmessage = async (event) => {
      try {
        const message = JSON.parse(event.data);
        if (message.type === "hello") {
          document.querySelector("#peer-name").textContent = message.username;
          return;
        }
        if (message.type === "receipt") {
          const sentAt = pendingMessages.get(message.id);
          if (sentAt !== undefined) {
            metrics.delivered += 1;
            metrics.rtts.push(performance.now() - sentAt);
            pendingMessages.delete(message.id);
            renderMetrics();
          }
          return;
        }
        if (message.type === "chat") {
          const frameBits = await decryptFrame(message, activeRoomKey);
          const dataBytes = frameBitsToBytes(frameBits);
          if (!dataBytes) throw new Error("Frame pesan tidak valid (START/PARITY/END).");
          showChatMessage(dataBytes, message.sender, false, message.timestamp);
          channel.send(JSON.stringify({ type: "receipt", id: message.id }));
        }
      } catch (error) {
        showSystemMessage(`Pesan tidak dapat diverifikasi atau dibuka: ${error.message}`);
      }
    };
  }

  async function createPeerConnection(peerId) {
    peerConnection?.close();
    remoteSocketId = peerId;
    waitingCandidates = [];

    const iceServers = await iceServersPromise;
    if (!iceServers) throw new Error("Konfigurasi ICE tidak tersedia.");
    peerConnection = new RTCPeerConnection({
      iceServers,
    });

    peerConnection.onicecandidate = (event) => {
      if (event.candidate) {
        socket.emit("ice-candidate", {
          to: peerId,
          candidate: event.candidate.toJSON(),
        });
      }
    };

    peerConnection.onconnectionstatechange = () => {
      statuses.peer = peerConnection.connectionState;
      updateStatus();
      if (peerConnection.connectionState === "connected") {
        updateIceRoute().catch((error) => {
          document.querySelector("#room-error").textContent = `Gagal membaca rute ICE: ${error.message}`;
        });
      }
    };

    peerConnection.oniceconnectionstatechange = () => {
      statuses.ice = peerConnection.iceConnectionState;
      updateStatus();
    };

    peerConnection.ondatachannel = (event) => setupDataChannel(event.channel);
    statuses.peer = "new";
    updateStatus();
    return peerConnection;
  }

  async function updateIceRoute() {
    if (!peerConnection) return;
    const stats = await peerConnection.getStats();
    const transport = [...stats.values()].find((item) => item.type === "transport");
    const pair = transport?.selectedCandidatePairId
      ? stats.get(transport.selectedCandidatePairId)
      : [...stats.values()].find(
        (item) => item.type === "candidate-pair" && item.state === "succeeded" && item.nominated,
      );
    const localCandidate = pair && stats.get(pair.localCandidateId);
    const remoteCandidate = pair && stats.get(pair.remoteCandidateId);
    metrics.iceRoute = `${localCandidate?.candidateType || "?"} / ${remoteCandidate?.candidateType || "?"}`;
    renderMetrics();
  }

  async function addWaitingCandidates() {
    for (const candidate of waitingCandidates) {
      await peerConnection.addIceCandidate(candidate);
    }
    waitingCandidates = [];
  }

  socket.on("connect", () => {
    metrics.signalingMs = performance.now() - metrics.startedAt;
    statuses.signaling = "connected";
    updateStatus();
    historyRequestedAt = performance.now();
    socket.emit("join-room", { roomId, username });
  });

  socket.on("connect_error", () => {
    statuses.signaling = "error";
    document.querySelector("#room-error").textContent = "Gagal terhubung ke server.";
    updateStatus();
  });

  // Server mengirim riwayat chat dari database saat kita masuk (atau tersambung
  // ulang ke) room. Tampilan dikosongkan dulu agar pesan tidak dobel.
  socket.on("room-joined", async ({ history = [], historyLoadMs = 0 }) => {
    metrics.historyMs = performance.now() - historyRequestedAt;
    metrics.serverHistoryMs = Number(historyLoadMs);
    metrics.historyCount = history.length;
    messages.innerHTML = "";
    for (const item of history) {
      try {
        let dataBytes;
        if (item.iv && item.cipher) {
          const frameBits = await decryptFrame(item, activeRoomKey);
          dataBytes = frameBitsToBytes(frameBits);
          if (!dataBytes) throw new Error("Frame riwayat tidak valid.");
        } else {
          dataBytes = Uint8Array.from(item.bytes || []);
        }
        showChatMessage(dataBytes, item.sender, item.outgoing, item.timestamp);
      } catch (error) {
        showSystemMessage(`Riwayat ${escapeHtml(item.sender)} tidak dapat dibuka: ${error.message}`);
      }
    }
    showSystemMessage(
      history.length
        ? `Riwayat dimuat (${history.length} pesan terakhir).`
        : "Belum ada riwayat chat di room ini.",
    );
    renderMetrics();
  });

  socket.on("room-full", () => {
    statuses.peer = "room-full";
    document.querySelector("#room-error").textContent = "Room sudah penuh.";
    updateStatus();
  });

  socket.on("join-error", ({ message }) => {
    document.querySelector("#room-error").textContent = message || "Tidak dapat bergabung ke room.";
  });

  socket.on("peer-joined", async ({ socketId, username: peerName }) => {
    document.querySelector("#peer-name").textContent = peerName;
    try {
      const connection = await createPeerConnection(socketId);
      setupDataChannel(connection.createDataChannel("chat"));
      await connection.setLocalDescription(await connection.createOffer());
      socket.emit("offer", { to: socketId, sdp: connection.localDescription.toJSON() });
    } catch (error) {
      document.querySelector("#room-error").textContent = `Gagal menyiapkan koneksi: ${error.message}`;
    }
  });

  socket.on("offer", async ({ from, sdp, username: peerName }) => {
    document.querySelector("#peer-name").textContent = peerName;
    try {
      const connection = await createPeerConnection(from);
      await connection.setRemoteDescription(sdp);
      await addWaitingCandidates();
      await connection.setLocalDescription(await connection.createAnswer());
      socket.emit("answer", { to: from, sdp: connection.localDescription.toJSON() });
    } catch (error) {
      document.querySelector("#room-error").textContent = `Gagal menanggapi signaling: ${error.message}`;
    }
  });

  socket.on("answer", async ({ from, sdp }) => {
    if (peerConnection && remoteSocketId === from) {
      await peerConnection.setRemoteDescription(sdp);
      await addWaitingCandidates();
    }
  });

  socket.on("ice-candidate", async ({ from, candidate }) => {
    if (!peerConnection || remoteSocketId !== from) return;
    if (!peerConnection.remoteDescription) {
      waitingCandidates.push(candidate);
      return;
    }
    await peerConnection.addIceCandidate(candidate);
  });

  socket.on("peer-left", ({ username: peerName }) => {
    peerConnection?.close();
    statuses.peer = "waiting";
    statuses.channel = "closed";
    document.querySelector("#peer-name").textContent = "menunggu...";
    showSystemMessage(`${peerName || "Lawan bicara"} keluar dari room.`);
    updateStatus();
  });

  function closeRoom() {
    if (isClosed) return;
    isClosed = true;

    // Beri tahu server sebelum memutus Socket.IO.
    socket.emit("leave-room");
    socket.removeAllListeners();
    socket.disconnect();

    dataChannel?.close();
    peerConnection?.close();
    dataChannel = null;
    peerConnection = null;
    remoteSocketId = null;
    waitingCandidates = [];
    pendingMessages.clear();
    activeRoomKey = "";
  }

  document.querySelector("#message-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const text = input.value.trim();
    if (!text || !dataChannel || dataChannel.readyState !== "open") return;

    if (!isAscii(text)) {
      showSystemMessage("Pesan hanya boleh berisi karakter Extended ASCII (kode 0-255, mis. € é ©). Emoji tidak didukung.");
      return;
    }

    const dataBytes = asciiToBytes(text);
    const frame = encodeStoredMessage(dataBytes);
    if (dataBytes.length > MAX_MESSAGE_CHARS) {
      showSystemMessage("Pesan terlalu panjang (maksimal 5955 karakter).");
      return;
    }

    try {
      const envelope = await encryptFrame(frame, activeRoomKey);
      const id = bytesToBase64Url(crypto.getRandomValues(new Uint8Array(16)));
      const message = {
        type: "chat",
        id,
        ...envelope,
        sender: username,
        timestamp: Date.now(),
      };
      dataChannel.send(JSON.stringify(message));
      metrics.sent += 1;
      pendingMessages.set(id, performance.now());
      socket.timeout(5000).emit("save-chat", envelope, (error, result) => {
        if (error || !result?.saved) {
          showSystemMessage("Pesan terkirim langsung, tetapi penyimpanan riwayat gagal.");
          return;
        }
        metrics.persisted += 1;
        renderMetrics();
      });
      showChatMessage(dataBytes, username, true, message.timestamp);
      input.value = "";
      renderMetrics();
    } catch (error) {
      showSystemMessage(`Pesan gagal dienkripsi atau dikirim: ${error.message}`);
    }
  });

  updateStatus();
  return closeRoom;
}

function routePage() {
  const parts = location.hash.slice(2).split("/");

  // Route lama harus dibersihkan sebelum halaman baru dibuat.
  closeActiveRoom?.();
  closeActiveRoom = null;

  if (!username) {
    showEntryPage(parts[0] === "register" ? "register" : "login");
    return;
  }

  if (parts[0] === "profile") {
    pendingRoomKey = "";
    showProfilePage();
  } else if (parts[0] === "room" && roomPattern.test(normalizeRoomId(parts[1]))) {
    const roomKey = pendingRoomKey;
    pendingRoomKey = "";
    if (!roomKey) {
      showHomePage("Kunci rahasia tidak ada di URL. Masukkan kembali Room ID dan kunci.");
      return;
    }
    showRoomPage(normalizeRoomId(parts[1]), roomKey);
  } else {
    pendingRoomKey = "";
    showHomePage();
  }
}

window.addEventListener("hashchange", routePage);
window.addEventListener("pagehide", () => closeActiveRoom?.());

api("/api/me")
  .then((data) => {
    username = data.authenticated ? data.username : "";
    routePage();
  })
  .catch((requestError) => {
    username = "";
    showEntryPage("login", requestError.message);
  });