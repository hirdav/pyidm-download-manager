const DEFAULTS = {
  enabled: true,
  port: 9614,
  minSizeKB: 0,
  extensions:
    "zip rar 7z tar gz bz2 xz iso img exe msi dmg pkg deb rpm apk appimage " +
    "mp4 mkv avi mov webm flv wmv m4v mp3 flac wav aac ogg m4a pdf epub",
  excludeSites: "",
};

const $ = (id) => document.getElementById(id);

function fmtSize(n) {
  if (!n) return "";
  const u = ["B", "KB", "MB", "GB"];
  let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return `${n.toFixed(i > 1 ? 1 : 0)} ${u[i]}`;
}

function nameOf(url) {
  try {
    const u = new URL(url);
    return decodeURIComponent(u.pathname.split("/").pop() || u.hostname);
  } catch {
    return url;
  }
}

async function load() {
  const s = await chrome.storage.sync.get(DEFAULTS);
  $("enabled").checked = s.enabled;
  $("port").value = s.port;
  $("minSizeKB").value = s.minSizeKB;
  $("extensions").value = s.extensions;
  $("excludeSites").value = s.excludeSites;
  refreshStatus();
  loadMedia();
}

function refreshStatus() {
  chrome.runtime.sendMessage({ type: "ping" }, (res) => {
    const el = $("status");
    if (res?.pairing) {
      el.textContent = "PyIDM is asking to connect this extension — click “Allow” in the PyIDM window.";
      el.className = "status bad";
    } else if (res?.alive) {
      el.textContent = "Connected to PyIDM ✓";
      el.className = "status ok";
    } else {
      el.textContent = "PyIDM app is not running — the browser will download normally.";
      el.className = "status bad";
    }
  });
}

async function loadMedia() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (!tab) return;
  chrome.runtime.sendMessage({ type: "popup:media", tabId: tab.id }, (res) => {
    const items = res?.items || [];
    if (!items.length) return;
    const box = $("media");
    box.textContent = "";
    for (const it of items.slice(0, 15)) {
      const row = document.createElement("div");
      row.className = "media";
      const kind = it.kind === "manifest" ? (/\.mpd/i.test(it.url) ? "DASH" : "HLS") : (it.ext || "file").toUpperCase();
      row.innerHTML = `<span class="k"></span><span class="n"></span><span class="s"></span><button>Get</button>`;
      row.querySelector(".k").textContent = kind;
      row.querySelector(".n").textContent = nameOf(it.url);
      row.querySelector(".n").title = it.url;
      row.querySelector(".s").textContent = fmtSize(it.size);
      const btn = row.querySelector("button");
      btn.onclick = () => {
        btn.disabled = true;
        btn.textContent = "…";
        // manifests go through yt-dlp (best quality), files through the fast engine
        chrome.runtime.sendMessage(
          { type: "popup:download", tabId: tab.id, url: it.url, stream: it.kind === "manifest", title: tab.title, ext: it.ext },
          (r) => { btn.textContent = r?.ok ? "✓" : "!"; if (!r?.ok) btn.disabled = false; }
        );
      };
      box.appendChild(row);
    }
  });
}

$("save").addEventListener("click", async () => {
  await chrome.storage.sync.set({
    enabled: $("enabled").checked,
    port: parseInt($("port").value, 10) || DEFAULTS.port,
    minSizeKB: parseInt($("minSizeKB").value, 10) || 0,
    extensions: $("extensions").value.trim() || DEFAULTS.extensions,
    excludeSites: $("excludeSites").value.trim(),
  });
  $("save").textContent = "Saved";
  setTimeout(() => ($("save").textContent = "Save"), 1200);
  refreshStatus();
});

load();
