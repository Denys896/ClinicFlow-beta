/* Shared helpers for the pages that need live updates. The browser sends the login cookie by itself. */
const $ = (s, root = document) => root.querySelector(s);
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

/* api("/api/x", {method, body}) returns JSON, or throws an Error with .status and .data */
async function api(path, { method = "GET", body } = {}) {
  const res = await fetch(path, {
    method, headers: body !== undefined ? { "Content-Type": "application/json" } : {},
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  const data = res.status === 204 ? null : await res.json().catch(() => ({}));
  if (res.status === 401) { location.href = "/login?next=" + encodeURIComponent(location.pathname); throw new Error("Please log in"); }
  if (!res.ok) {
    const err = new Error(typeof data.detail === "string" ? data.detail : "Request failed");
    err.status = res.status; err.data = data;
    throw err;
  }
  return data;
}

/* ---------- formatting in the clinic's time zone (CLINIC_TZ is set in base.html) ---------- */
const fmtDate = (iso) => new Date(iso).toLocaleDateString("en-GB", { timeZone: CLINIC_TZ, weekday: "short", day: "numeric", month: "short", year: "numeric" });
const fmtTime = (iso) => new Date(iso).toLocaleTimeString("en-GB", { timeZone: CLINIC_TZ, hour: "2-digit", minute: "2-digit" });
const fmtDateTime = (iso) => fmtDate(iso) + ", " + fmtTime(iso);
const todayISO = (offset = 0) => new Date(Date.now() + offset * 864e5).toLocaleDateString("en-CA", { timeZone: CLINIC_TZ });
const isoDay = (iso) => new Date(iso).toLocaleDateString("en-CA", { timeZone: CLINIC_TZ });
const WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];

/* ---------- messages ---------- */
function show(el, text, type = "err") {
  if (typeof el === "string") el = $(el);
  el.className = "msg " + type; el.textContent = text; el.hidden = false;
  el.scrollIntoView({ block: "nearest" });
}
const hide = (sel) => { $(sel).hidden = true; };
const errText = (e) => e.message || "Something went wrong";

/* ---------- slot picker used by booking, reschedule and reception ---------- */
function slotPicker(box, onPick) {
  let picked = null;
  return {
    async load(doctorId, day) {
      picked = null; onPick(null);
      if (!doctorId || !day) { box.innerHTML = ""; return; }
      try {
        const slots = await api(`/api/doctors/${doctorId}/slots?day=${day}`);
        box.innerHTML = slots.length
          ? `<div class="slots">${slots.map((s) => `<button type="button" class="slot" data-s="${esc(s)}">${fmtTime(s)}</button>`).join("")}</div>`
          : `<p class="muted">No free times on this day. Try another date.</p>`;
        box.querySelectorAll(".slot").forEach((b) => (b.onclick = () => {
          box.querySelectorAll(".slot").forEach((x) => x.classList.remove("picked"));
          b.classList.add("picked"); picked = b.dataset.s; onPick(picked);
        }));
      } catch (e) { box.innerHTML = `<p class="msg err">${esc(errText(e))}</p>`; }
    },
    get value() { return picked; },
  };
}

/* ---------- reschedule dialog shared by patients and reception ---------- */
function openReschedule(appt, onDone) {
  const d = document.createElement("dialog");
  d.innerHTML = `<h3>Move appointment</h3>
    <p class="muted">${esc(appt.patient)} with ${esc(appt.doctor)}, now ${esc(fmtDateTime(appt.start_at))}</p>
    <div id="rs-msg" class="msg" hidden></div>
    <div class="field"><label for="rs-day">New date</label><input id="rs-day" type="date" min="${todayISO()}" max="${todayISO(30)}" value="${isoDay(appt.start_at)}"></div>
    <div id="rs-slots"></div>
    <div class="actions" style="margin-top:18px"><button class="btn" id="rs-ok" disabled>Move appointment</button><button class="btn secondary" id="rs-no">Close</button></div>`;
  document.body.appendChild(d); d.showModal();
  const picker = slotPicker($("#rs-slots", d), (v) => { $("#rs-ok", d).disabled = !v; });
  const load = () => picker.load(appt.doctor_id, $("#rs-day", d).value);
  $("#rs-day", d).onchange = load; load();
  $("#rs-no", d).onclick = () => { d.close(); d.remove(); };
  $("#rs-ok", d).onclick = async () => {
    try {
      await api(`/api/appointments/${appt.id}/reschedule`, { method: "POST", body: { start_at: picker.value } });
      d.close(); d.remove(); onDone();
    } catch (e) { show($("#rs-msg", d), errText(e)); }
  };
}

/* Buttons marked data-post="/api/..." call that endpoint, then reload the page. */
function wirePostButtons(messageBox) {
  document.querySelectorAll("[data-post]").forEach((b) => (b.onclick = async () => {
    if (b.dataset.confirm && !confirm(b.dataset.confirm)) return;
    try { await api(b.dataset.post, { method: "POST" }); location.reload(); }
    catch (e) { show(messageBox, errText(e)); }
  }));
}
