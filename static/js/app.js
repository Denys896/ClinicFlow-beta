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

const fmtPhone = (v) => {  // the same readable form as the phone filter in the templates
  const d = String(v || "").replace(/\D/g, "");
  if (!d) return "";
  return d.startsWith("380") && d.length === 12 ? `+380 ${d.slice(3, 5)} ${d.slice(5, 8)} ${d.slice(8, 10)} ${d.slice(10)}` : "+" + d;
};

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

/* ---------- doctor picker used by booking and reception ----------
   A specialty list and a name box narrow the doctors; the server sends 12 at a time ("Show more" asks for the next 12),
   so a clinic with a hundred doctors never gets a wall of cards. root.dataset.specialties is a JSON list. */
let pickerCount = 0;
function doctorPicker(root, { onChange, initial = null }) {
  const PAGE = 12, group = "doctor-" + ++pickerCount;
  let picked = initial, offset = 0, timer, latest = 0;
  const specialties = JSON.parse(root.dataset.specialties || "[]");
  root.innerHTML = `<div class="row" style="max-width:640px">
      <div class="field"><label for="${group}-spec">Specialty</label><select id="${group}-spec"><option value="">All specialties</option>${specialties.map((s) => `<option>${esc(s)}</option>`).join("")}</select></div>
      <div class="field"><label for="${group}-q">Doctor's name</label><input id="${group}-q" type="search" placeholder="Start typing a name" autocomplete="off"></div></div>
    <p class="small" data-chosen></p>
    <div class="doctor-pick" data-list></div>
    <p class="muted" data-empty hidden>No doctor matches. Try another specialty or name.</p>
    <div class="actions" style="margin-top:12px"><button type="button" class="btn secondary small" data-more hidden>Show more doctors</button></div>`;
  const spec = $("select", root), q = $("input", root), list = $("[data-list]", root), more = $("[data-more]", root);
  const showChosen = () => ($("[data-chosen]", root).innerHTML = picked ? `Chosen: <strong>${esc(picked.name)}</strong>` : `<span class="muted">No doctor chosen yet.</span>`);
  const card = (d) => `<label><input type="radio" name="${group}" value="${d.id}" data-name="${esc(d.full_name)}" ${picked && picked.id === d.id ? "checked" : ""}>
    ${d.photo ? `<img src="${esc(d.photo)}" alt="" loading="lazy">` : `<span class="avatar"></span>`}<span><strong>${esc(d.full_name)}</strong><span class="muted small">${esc(d.specialty)}, ${d.slot_minutes} min</span></span></label>`;
  async function load(reset) {
    const mine = ++latest;  // a slow answer to an older search must not overwrite a newer one
    if (reset) offset = 0;
    const params = new URLSearchParams({ limit: PAGE + 1, offset });
    if (spec.value) params.set("specialty", spec.value);
    if (q.value.trim()) params.set("q", q.value.trim());
    const rows = await api("/api/doctors?" + params);
    if (mine !== latest) return;
    if (reset) list.innerHTML = "";
    list.insertAdjacentHTML("beforeend", rows.slice(0, PAGE).map(card).join(""));
    offset += PAGE;
    more.hidden = rows.length <= PAGE;  // one more than a page came back: there is a next page
    $("[data-empty]", root).hidden = list.children.length > 0;
  }
  list.onchange = (e) => { picked = { id: +e.target.value, name: e.target.dataset.name }; showChosen(); onChange(picked); };
  spec.onchange = () => load(true);
  q.oninput = () => { clearTimeout(timer); timer = setTimeout(() => load(true), 250); };
  more.onclick = () => load(false);
  showChosen(); load(true);
  return { get value() { return picked; } };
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
