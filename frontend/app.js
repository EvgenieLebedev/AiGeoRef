/* Main controller: map territory selection, step flow, API calls, editor wiring. */
(function () {
  const $ = (id) => document.getElementById(id);
  const overlay = $("overlay");
  const showBusy = (t) => { $("overlayText").textContent = t || "Обработка…"; overlay.classList.remove("hidden"); };
  const hideBusy = () => overlay.classList.add("hidden");

  const state = { bbox: null, ref: null, image: null };

  // ---------------- Steps ----------------
  function goStep(n) {
    document.querySelectorAll(".panel").forEach(p => p.classList.remove("active"));
    $("step" + n).classList.add("active");
    document.querySelectorAll(".steps li").forEach(li => {
      const s = +li.dataset.step;
      li.classList.toggle("active", s === n);
      li.classList.toggle("done", s < n);
    });
    if (n === 3) setTimeout(() => { editor.vImg.fit(); editor.vRef.fit(); }, 50);
  }

  // ---------------- Map (Leaflet) ----------------
  const googleSat = L.tileLayer("https://mt{s}.google.com/vt/lyrs=s&x={x}&y={y}&z={z}",
    { subdomains: ["0", "1", "2", "3"], maxZoom: 21, attribution: "Google" });
  const esriSat = L.tileLayer(
    "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
    { maxZoom: 21, attribution: "Esri" });

  const map = L.map("map", { center: [48.857, 2.352], zoom: 12, layers: [googleSat] });
  map.attributionControl.setPrefix(false);  // убрать префикс «Leaflet 🇺🇦» (флажок)
  let activeBase = googleSat;

  $("basemapSelect").addEventListener("change", (e) => {
    map.removeLayer(activeBase);
    activeBase = e.target.value === "esri" ? esriSat : googleSat;
    map.addLayer(activeBase);
  });

  // Rectangle drawing
  let drawing = false, startLatLng = null, rect = null;
  $("drawBtn").addEventListener("click", () => {
    drawing = !drawing;
    $("drawBtn").classList.toggle("active", drawing);
    map.getContainer().style.cursor = drawing ? "crosshair" : "";
    if (drawing) map.dragging.disable(); else map.dragging.enable();
  });
  $("clearRectBtn").addEventListener("click", () => {
    if (rect) { map.removeLayer(rect); rect = null; }
    state.bbox = null; $("fetchRefBtn").disabled = true; $("step1status").textContent = "";
  });

  map.on("mousedown", (e) => {
    if (!drawing) return;
    startLatLng = e.latlng;
    if (rect) map.removeLayer(rect);
    rect = L.rectangle([startLatLng, startLatLng], { color: "#2f81f7", weight: 2 }).addTo(map);
  });
  map.on("mousemove", (e) => {
    if (!drawing || !startLatLng) return;
    rect.setBounds(L.latLngBounds(startLatLng, e.latlng));
  });
  map.on("mouseup", () => {
    if (!drawing || !startLatLng) return;
    const b = rect.getBounds();
    state.bbox = [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()];
    startLatLng = null;
    drawing = false; $("drawBtn").classList.remove("active");
    map.getContainer().style.cursor = ""; map.dragging.enable();
    $("fetchRefBtn").disabled = false;
    const km = haversineKm(b.getSouth(), b.getWest(), b.getNorth(), b.getEast());
    $("step1status").textContent = `Выбрано: ${state.bbox.map(v => v.toFixed(4)).join(", ")}  (~${km.toFixed(1)} км по диагонали)`;
  });

  function haversineKm(la1, lo1, la2, lo2) {
    const R = 6371, d = Math.PI / 180;
    const a = Math.sin((la2 - la1) * d / 2) ** 2 +
      Math.cos(la1 * d) * Math.cos(la2 * d) * Math.sin((lo2 - lo1) * d / 2) ** 2;
    return 2 * R * Math.asin(Math.sqrt(a));
  }

  // Fetch reference mosaic
  $("fetchRefBtn").addEventListener("click", async () => {
    if (!state.bbox) return;
    showBusy("Скачиваю подложку…");
    try {
      const r = await api("/api/reference", { bbox: state.bbox, source: $("refSourceSelect").value });
      state.ref = r;
      editor.setRef(r.ref_url + "?t=" + Date.now(), r.width, r.height);
      $("step1status").textContent =
        `Подложка готова: ${r.width}×${r.height}px, zoom ${r.zoom}, ${r.res.toFixed(2)} м/пиксель.`;
      goStep(2);
    } catch (err) { fail("step1status", err); } finally { hideBusy(); }
  });

  // ---------------- Step 2: upload ----------------
  $("fileInput").addEventListener("change", () => {
    $("uploadBtn").disabled = !$("fileInput").files.length;
  });
  $("uploadBtn").addEventListener("click", async () => {
    const f = $("fileInput").files[0];
    if (!f) return;
    showBusy("Загружаю и готовлю снимок…");
    const fd = new FormData(); fd.append("file", f);
    try {
      const res = await fetch("/api/upload", { method: "POST", body: fd });
      const r = await res.json();
      if (!res.ok) throw new Error(r.error || "upload failed");
      state.image = r;
      $("uploadPreview").src = r.img_url + "?t=" + Date.now();
      $("uploadInfo").textContent =
        `Снимок: ${r.full_width}×${r.full_height}px (рабочая копия ${r.preview_width}×${r.preview_height}, масштаб ${r.scale.toFixed(2)}×).`;
      editor.setImage(r.img_url + "?t=" + Date.now(), r.preview_width, r.preview_height);
      goStep(3);
    } catch (err) { fail("uploadInfo", err); } finally { hideBusy(); }
  });

  // ---------------- Step 3: control points ----------------
  const editor = new Editor($("canvasImg"), $("canvasRef"));
  editor.onChange = refreshPoints;

  function refreshPoints() {
    const complete = editor.completePoints();
    $("toStep4").disabled = complete.length < 3;
    renderTable();
  }

  function renderTable() {
    const rows = editor.points.map((p, i) => {
      const ll = (state.ref && p.ref) ? refToLonLat(p.ref.x, p.ref.y) : null;
      const ok = p.img && p.ref;
      return `<tr data-id="${p.id}" class="${p.id === editor.selectedId ? "sel" : ""}">
        <td style="color:${colorFor(i)}">●</td><td>${i + 1}</td>
        <td>${p.img ? p.img.x.toFixed(0) + "," + p.img.y.toFixed(0) : "—"}</td>
        <td>${p.ref ? p.ref.x.toFixed(0) + "," + p.ref.y.toFixed(0) : "—"}</td>
        <td>${ll ? ll[1].toFixed(5) + ", " + ll[0].toFixed(5) : "—"}</td>
        <td>${ok ? "✓" : "<span style='color:var(--warn)'>не завершена</span>"}</td></tr>`;
    }).join("");
    $("pointTable").innerHTML = `<table>
      <thead><tr><th></th><th>#</th><th>Снимок (px)</th><th>Подложка (px)</th><th>Lat, Lon</th><th></th></tr></thead>
      <tbody>${rows}</tbody></table>`;
    $("pointTable").querySelectorAll("tr[data-id]").forEach(tr =>
      tr.addEventListener("click", () => editor.select(+tr.dataset.id)));
  }

  // approximate ref pixel -> lon/lat for display (matches backend mercator math)
  const ORIGIN = Math.PI * 6378137;
  function refToLonLat(px, py) {
    const m = state.ref;
    if (!m) return [0, 0];
    const res = m.res;
    // need orig_x/orig_y; recompute from bbox+zoom is complex, so backend provides
    // them implicitly via res only — instead derive from stored ref meta endpoint.
    const mx = m.orig_x + px * res, my = m.orig_y - py * res;
    let lon = mx / ORIGIN * 180;
    let lat = my / ORIGIN * 180;
    lat = 180 / Math.PI * (2 * Math.atan(Math.exp(lat * Math.PI / 180)) - Math.PI / 2);
    return [lon, lat];
  }

  $("autoMatchBtn").addEventListener("click", async () => {
    showBusy("Ищу и сопоставляю ключевые точки…");
    try {
      const r = await api("/api/match", { detector: $("detectorSelect").value });
      if (r.error) throw new Error(r.error);
      editor.loadAuto(r.points);
      const s = r.stats;
      $("matchStats").textContent =
        `Особенностей: снимок ${s.keypoints_img}, подложка ${s.keypoints_ref}; ` +
        `совпадений ${s.good_matches}, инлайеров ${s.inliers}, точек ${s.returned}.`;
      if (r.points.length === 0)
        $("matchStats").textContent += " Совпадений мало — попробуйте другой детектор или добавьте точки вручную.";
      editor.vImg.fit(); editor.vRef.fit();
    } catch (err) { $("matchStats").textContent = "Ошибка: " + err.message; } finally { hideBusy(); }
  });

  let addOn = false;
  $("addPointBtn").addEventListener("click", () => {
    addOn = !addOn; editor.setAddMode(addOn);
    $("addPointBtn").classList.toggle("active", addOn);
  });
  $("delPointBtn").addEventListener("click", () => editor.deleteSelected());
  $("clearPointsBtn").addEventListener("click", () => editor.clear());
  window.addEventListener("keydown", (e) => {
    if ((e.key === "Delete" || e.key === "Backspace") && $("step3").classList.contains("active"))
      editor.deleteSelected();
  });

  $("toStep4").addEventListener("click", () => goStep(4));

  // ---------------- Step 4: georeference ----------------
  $("runGeorefBtn").addEventListener("click", async () => {
    const pts = editor.completePoints();
    if (pts.length < 3) { fail("georefStatus", new Error("Нужно минимум 3 точки.")); return; }
    const [method, order] = $("methodSelect").value.split(":");
    showBusy("Выполняю геопривязку и варп…");
    try {
      const r = await api("/api/georeference", {
        points: pts, method, poly_order: order ? +order : 1,
        dst_epsg: +$("crsSelect").value,
      });
      if (r.error) throw new Error(r.error);
      $("georefStatus").className = "status ok";
      $("georefStatus").textContent = "Готово!";
      const rmsePx = (r.rmse_meters / state.ref.res).toFixed(2);
      $("georefResult").innerHTML = `
        <div class="metric">Контрольных точек: <b>${r.n_gcps}</b></div>
        <div class="metric">RMSE: <b>${r.rmse_meters.toFixed(2)} м</b> (~${rmsePx}px подложки)</div>
        <div class="metric">Метод: <b>${r.method}</b></div>
        <div class="metric">СК: <b>EPSG:${r.dst_epsg}</b></div>
        <p><a class="dl" href="${r.out_url}?t=${Date.now()}" download>⬇ Скачать GeoTIFF</a></p>
        <p class="hint">Откройте результат в QGIS поверх той же подложки, чтобы проверить совмещение.</p>
        ${residualList(r.residuals_meters)}`;
    } catch (err) { fail("georefStatus", err); } finally { hideBusy(); }
  });

  function residualList(res) {
    if (!res || !res.length) return "";
    const items = res.map((v, i) =>
      `<tr><td>${i + 1}</td><td>${v.toFixed(2)} м</td></tr>`).join("");
    return `<details><summary>Остаточные ошибки по точкам</summary>
      <table><thead><tr><th>#</th><th>остаток</th></tr></thead><tbody>${items}</tbody></table></details>`;
  }

  // ---------------- nav buttons ----------------
  $("back1").addEventListener("click", () => goStep(1));
  $("back2").addEventListener("click", () => goStep(2));
  $("back3").addEventListener("click", () => goStep(3));

  // ---------------- helpers ----------------
  async function api(url, body) {
    const res = await fetch(url, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || ("HTTP " + res.status));
    return data;
  }
  function fail(elId, err) {
    const el = $(elId); el.className = "status err"; el.textContent = "Ошибка: " + err.message;
  }

  setTimeout(() => map.invalidateSize(), 200);
})();
