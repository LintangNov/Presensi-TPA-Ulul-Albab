(() => {
  const channel = new BroadcastChannel("absensi_tpa_channel");
  const idleView = document.querySelector("#tv-idle-view");
  const activeView = document.querySelector("#tv-active-view");
  const badgeEl = document.querySelector("#tv-status-badge");
  const nameEl = document.querySelector("#tv-student-name");
  const noEl = document.querySelector("#tv-student-no");
  const paketEl = document.querySelector("#tv-student-paket");
  const timeEl = document.querySelector("#tv-tap-time");
  const msgEl = document.querySelector("#tv-status-message");
  const dendaBox = document.querySelector("#tv-denda-box");
  const historyList = document.querySelector("#tv-history-list");
  const emptyHistory = document.querySelector("#tv-history-empty");

  let revertTimer = null;
  let buffer = "";
  let bufferTimer = null;

  // Helper Title Case
  function toTitleCase(str) {
    if (!str) return "";
    return str.toString().toLowerCase().split(" ").map(w => w.charAt(0).toUpperCase() + w.slice(1)).join(" ");
  }

  // Real-time Clock
  function updateClock() {
    const now = new Date();
    const timeStr = now.toLocaleTimeString("id-ID", { hour: "2-digit", minute: "2-digit", second: "2-digit" }) + " WIB";
    const dateStr = now.toLocaleDateString("id-ID", { weekday: "long", day: "numeric", month: "long", year: "numeric" });
    const clockEl = document.querySelector("#tv-time");
    const dateEl = document.querySelector("#tv-date");
    if (clockEl) clockEl.textContent = timeStr;
    if (dateEl) dateEl.textContent = dateStr;
  }
  setInterval(updateClock, 1000);
  updateClock();

  let lastShownTapSignature = "";
  let lastShownTapTime = 0;
  let lastTapTime = 0;
  let isScannerEnabled = localStorage.getItem("absensi_scanner_active") !== "false";
  let isSSEConnected = true;
  let isAdminPresent = false;
  let lastAdminPresence = Date.now();

  function showTapOnTV(result, uid) {
    if (!result) return;

    lastTapTime = Date.now();
    if (focusWarning) {
      focusWarning.style.display = "none";
    }

    // Cegah duplikasi tampilan jika event diterima ganda (via SSE dan BroadcastChannel sekaligus)
    const cardId = uid || result.uid || "";
    const signature = `${result.tap_id || ""}_${cardId}_${result.nama || ""}_${result.waktu || ""}_${result.hasil || ""}`;
    const now = Date.now();
    if (signature === lastShownTapSignature && (now - lastShownTapTime) < 2500) {
      return;
    }
    lastShownTapSignature = signature;
    lastShownTapTime = now;

    if (emptyHistory && emptyHistory.parentNode) {
      emptyHistory.remove();
    }

    const hasil = result.hasil || "berhasil";
    let badgeClass = "tv-badge-masuk";
    let badgeLabel = "Absen Masuk";

    if (hasil === "pulang") {
      badgeClass = "tv-badge-pulang";
      badgeLabel = "Penjemputan (Pulang)";
    } else if (hasil === "denda") {
      badgeClass = "tv-badge-denda";
      badgeLabel = "Denda Keterlambatan";
    } else if (hasil === "duplikat") {
      badgeClass = "tv-badge-duplikat";
      badgeLabel = "Sudah Tercatat";
    } else if (hasil === "tidak_dikenal" || hasil === "tidak_aktif") {
      badgeClass = "tv-badge-error";
      badgeLabel = hasil === "tidak_dikenal" ? "Kartu Belum Terdaftar" : "Anak Nonaktif";
    }

    badgeEl.className = `tv-active-badge ${badgeClass}`;
    badgeEl.textContent = badgeLabel;

    nameEl.textContent = toTitleCase(result.nama) || `Kartu: ${uid || "-"}`;
    const noText = result.nomor_urut ? `No. Absen: #${result.nomor_urut}` : "No. Absen: -";
    const cardInfo = result.card_label ? ` • ${result.card_label}` : "";
    noEl.textContent = `${noText}${cardInfo}`;
    paketEl.textContent = result.paket_label || (result.paket ? `Paket ${result.paket}` : "Paket Daycare");
    timeEl.textContent = `Pukul: ${result.waktu || new Date().toLocaleTimeString("id-ID", { hour: "2-digit", minute: "2-digit" })}`;
    msgEl.textContent = result.pesan || "";

    if (result.denda_menit && result.denda_menit > 0) {
      dendaBox.style.display = "block";
      dendaBox.textContent = `Perhatian Orang Tua: Penjemputan terlambat ${result.denda_menit} menit melewati batas toleransi operasional.`;
    } else {
      dendaBox.style.display = "none";
    }

    // Tampilkan Active View
    idleView.style.display = "none";
    activeView.style.display = "flex";

    clearTimeout(revertTimer);
    revertTimer = setTimeout(() => {
      activeView.style.display = "none";
      idleView.style.display = "flex";
    }, 5500);

    // Tambah ke riwayat list
    addToHistory(result, uid, badgeLabel, badgeClass);
  }

  function addToHistory(result, uid, badgeLabel, badgeClass) {
    const item = document.createElement("li");
    item.className = "history-item";
    const formattedNama = toTitleCase(result.nama || uid);
    const no = result.nomor_urut ? `#${result.nomor_urut}` : "-";
    const waktu = result.waktu || new Date().toLocaleTimeString("id-ID", { hour: "2-digit", minute: "2-digit" });
    const paket = result.paket ? `Paket ${result.paket}` : "Daycare";

    item.innerHTML = `
      <div class="child-info">
        <div class="avatar-pill">${no}</div>
        <div class="child-meta">
          <h3>${formattedNama}</h3>
          <p>${paket}</p>
        </div>
      </div>
      <div class="row-right">
        <span class="row-time">${waktu}</span>
        <span class="status-badge ${badgeClass}">${badgeLabel}</span>
      </div>
    `;

    historyList.prepend(item);
      while (historyList.children.length > 7) {
        historyList.lastElementChild.remove();
      }
    }

    // Terima event dari BroadcastChannel (dari admin tab)
    channel.onmessage = (event) => {
      if (!event.data) return;
      if (event.data.type === "tap_result") {
        lastTapTime = Date.now();
        showTapOnTV(event.data.data, event.data.uid);
        updateFocusUI();
      } else if (event.data.type === "scanner_status") {
        isScannerEnabled = !!event.data.active;
        updateFocusUI();
      } else if (event.data.type === "admin_presence") {
        isAdminPresent = true;
        lastAdminPresence = Date.now();
        if (typeof event.data.active === "boolean") {
          isScannerEnabled = event.data.active;
        }
        updateFocusUI();
      }
    };

    // Terima event langsung dari Server-Sent Events (SSE) untuk tap dari perangkat lain (HP)
    if (typeof EventSource !== "undefined") {
      try {
        const eventSource = new EventSource("/api/stream");
        eventSource.onopen = () => {
          isSSEConnected = true;
          updateFocusUI();
        };
        eventSource.onmessage = (event) => {
          isSSEConnected = true;
          try {
            const payload = JSON.parse(event.data);
            if (payload.type === "tap_result" && payload.data) {
              lastTapTime = Date.now();
              showTapOnTV(payload.data, payload.data.uid || "");
              updateFocusUI();
            }
          } catch (e) {
            // Abaikan kesalahan parsing keepalive
          }
        };
        eventSource.onerror = () => {
          isSSEConnected = false;
          updateFocusUI();
        };
      } catch (err) {
        console.warn("SSE di scanner gagal:", err);
      }
    }

    // Focus & Status Guard: Deteksi apakah sistem pemindai aktif
    const focusWarning = document.querySelector("#tv-focus-warning");
    const warningTitle = document.querySelector("#tv-warning-title") || focusWarning?.querySelector("h2");
    const warningDesc = document.querySelector("#tv-warning-desc") || focusWarning?.querySelector("p");
    const activateBtn = document.querySelector("#btn-activate-scanner");

    function updateFocusUI() {
      if (!focusWarning) return;

      // Jika sedang menampilkan hasil tap aktif (dalam 5.5 detik), jangan tutupi layar
      if (Date.now() - lastTapTime < 5500) {
        focusWarning.style.display = "none";
        return;
      }

      // 1. Scanner dinonaktifkan dari panel admin
      if (!isScannerEnabled) {
        if (warningTitle) warningTitle.textContent = "Scanner Dinonaktifkan";
        if (warningDesc) warningDesc.textContent = "Pemindaian kartu sedang dinonaktifkan dari panel admin. Aktifkan kembali melalui toggle status di dashboard admin.";
        if (activateBtn) activateBtn.style.display = "none";
        focusWarning.style.display = "flex";
        return;
      }

      // 2. Terputus dari server backend
      if (!isSSEConnected) {
        if (warningTitle) warningTitle.textContent = "Koneksi Server Terputus";
        if (warningDesc) warningDesc.textContent = "Layar display terputus dari server aplikasi. Sedang mencoba menghubungkan kembali secara otomatis...";
        if (activateBtn) activateBtn.style.display = "none";
        focusWarning.style.display = "flex";
        return;
      }

      // 3. Cek apakah Admin aktif (menangkap USB reader di background) ATAU jendela scanner ini punya fokus
      const adminActiveNow = isAdminPresent && (Date.now() - lastAdminPresence < 4000);
      if (adminActiveNow || document.hasFocus()) {
        focusWarning.style.display = "none";
        return;
      }

      // 4. Jika Admin tidak aktif dan jendela scanner tidak punya fokus:
      // USB reader butuh fokus jendela ini untuk menerima ketikan kartu
      if (warningTitle) warningTitle.textContent = "Scanner Tidak Aktif";
      if (warningDesc) warningDesc.textContent = "Jendela ini sedang tidak aktif (kehilangan fokus). Klik tombol di bawah atau klik area layar ini agar reader RFID dapat membaca kartu anak.";
      if (activateBtn) activateBtn.style.display = "inline-block";
      focusWarning.style.display = "flex";
    }

    window.addEventListener("focus", updateFocusUI);
    window.addEventListener("blur", updateFocusUI);
    document.addEventListener("visibilitychange", updateFocusUI);
    window.addEventListener("click", () => {
      window.focus();
      updateFocusUI();
    });
    if (activateBtn) {
      activateBtn.addEventListener("click", (e) => {
        e.stopPropagation();
        window.focus();
        updateFocusUI();
      });
    }
    setInterval(updateFocusUI, 1000);
    setTimeout(updateFocusUI, 300);

    // Direct keystroke listener untuk pembacaan kartu di jendela scanner
    async function sendLocalTap(uid) {
      try {
        const res = await fetch("/api/tap", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ uid }),
        });
        const data = await res.json();
        showTapOnTV(data, uid);
      } catch {
        // Abaikan error jaringan
      }
    }

    document.addEventListener("keydown", (e) => {
      // Jika jendela scanner sedang tidak aktif (kehilangan fokus), abaikan keystroke
      if (!document.hasFocus()) {
        buffer = "";
        return;
      }

      if (e.key === "Enter") {
        if (buffer.length >= 3) {
          e.preventDefault();
          const scannedUid = buffer;
          buffer = "";
          clearTimeout(bufferTimer);
          sendLocalTap(scannedUid);
          return;
        }
        buffer = "";
        return;
      }

      if (e.key.length === 1 && !e.ctrlKey && !e.altKey && !e.metaKey) {
        buffer += e.key;
        clearTimeout(bufferTimer);
        bufferTimer = setTimeout(() => { buffer = ""; }, 700);
      }
    });
  }) ();
