"use strict";

let me = null;
let users = [];

const label = (u) => u.name || u.email;
const fmtLastSeen = (s) => (s ? new Date(parseUtc(s)).toLocaleString("fr-FR",
  { day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit" }) : "jamais");

// Runs an action, shows its result at the top of the page, then reloads every table.
async function act(fn, okMsg) {
  try {
    const r = await fn();
    if (okMsg) notify(typeof okMsg === "function" ? okMsg(r) : okMsg);
    return r;
  } catch (err) {
    notify(err.message, "error");
  } finally {
    await loadAll();
  }
}

const patchUser = (u, body) => api(`/api/v1/admin/users/${u.id}`, { method: "PATCH", body });

// ---------- accounts ----------
function roleSelect(u) {
  const s = el("select", { "aria-label": `Rôle de ${label(u)}`, disabled: u.id === me.id },
    ...Object.entries(ROLE_LABELS).map(([v, t]) => el("option", { value: v, selected: v === u.role }, t)));
  s.addEventListener("change", () => {
    const to = s.value;
    const warn = u.role === "user" ? "\nSes bracelets seront détachés et ses accompagnants perdront l’accès."
      : u.role === "caregiver" ? "\nIl perdra l’accès aux personnes qu’il suit." : "";
    if (!confirm(`Passer ${label(u)} en ${ROLE_LABELS[to]} ?${warn}`)) { s.value = u.role; return; }
    act(() => patchUser(u, { role: to }), `${label(u)} est maintenant ${ROLE_LABELS[to]}.`);
  });
  return s;
}

function renderUsers() {
  $("users-table").querySelector("tbody").replaceChildren(...users.map((u) => {
    const self = u.id === me.id;
    const toggle = el("button", {
      type: "button", class: u.active ? "danger" : "", disabled: self,
      onclick: () => {
        if (u.active && !confirm(`Désactiver le compte de ${label(u)} ? La personne ne pourra plus se connecter.`)) return;
        act(() => patchUser(u, { active: !u.active }),
          `Compte de ${label(u)} ${u.active ? "désactivé" : "réactivé"}.`);
      },
    }, u.active ? "Désactiver" : "Réactiver");
    const reset = el("button", { type: "button", onclick: () => openPwDialog(u) }, "Nouveau mot de passe");
    return el("tr", { class: u.active ? "" : "inactive" },
      el("td", {}, u.name || "—", self ? el("span", { class: "muted" }, " (vous)") : null),
      el("td", {}, u.email),
      el("td", {}, roleSelect(u)),
      el("td", {}, el("span", { class: `badge ${u.active ? "on" : "off"}` }, u.active ? "Actif" : "Désactivé")),
      el("td", { class: "actions" }, reset, toggle));
  }));
}

$("u-generate").addEventListener("click", () => { $("u-password").value = generatePassword(); });

$("user-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const body = { name: $("u-name").value.trim(), email: $("u-email").value.trim(),
                 role: $("u-role").value, password: $("u-password").value };
  const ok = await act(() => api("/api/v1/admin/users", { method: "POST", body }),
    `Compte ${ROLE_LABELS[body.role]} créé pour ${body.name}.`);
  if (ok) e.target.reset();
});

// password reset dialog
let pwTarget = null;
function openPwDialog(u) {
  pwTarget = u;
  $("pw-dialog-who").textContent = `${label(u)} · ${u.email}`;
  $("pw-dialog-value").value = generatePassword();
  $("pw-dialog").showModal();
}
$("pw-dialog-generate").addEventListener("click", () => { $("pw-dialog-value").value = generatePassword(); });
$("pw-dialog-cancel").addEventListener("click", () => $("pw-dialog").close());
$("pw-dialog-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const u = pwTarget, password = $("pw-dialog-value").value;
  $("pw-dialog").close();
  act(() => patchUser(u, { password }), `Mot de passe de ${label(u)} changé. Transmettez-le-lui.`);
});

// ---------- bracelets ----------
function ownerOptions(selectedId) {
  const wearers = users.filter((u) => u.role === "user" && u.active);
  return [el("option", { value: "", selected: selectedId == null }, "— personne —"),
    ...wearers.map((u) => el("option", { value: String(u.id), selected: u.id === selectedId }, `${label(u)} (${u.email})`))];
}

function showToken(r) {
  $("token-uid").textContent = r.uid;
  $("token-value").value = r.token;
  $("token-box").hidden = false;
  $("token-value").select();
}
$("token-copy").addEventListener("click", async () => {
  try { await navigator.clipboard.writeText($("token-value").value); notify("Jeton copié."); }
  catch { $("token-value").select(); notify("Copie impossible : sélectionnez le jeton et faites Ctrl+C.", "error"); }
});
$("token-close").addEventListener("click", () => { $("token-box").hidden = true; $("token-value").value = ""; });

async function loadDevices() {
  const devices = await api("/api/v1/admin/devices");
  $("devices-table").querySelector("tbody").replaceChildren(...devices.map((d) => {
    const owner = el("select", { "aria-label": `Porteur de ${d.uid}` }, ...ownerOptions(d.owner_id));
    owner.addEventListener("change", () => {
      const id = owner.value ? Number(owner.value) : null;
      act(() => api(`/api/v1/admin/devices/${encodeURIComponent(d.uid)}`, { method: "PATCH", body: { owner_id: id } }),
        id ? `${d.uid} est attribué à ${label(users.find((u) => u.id === id))}.` : `${d.uid} n’est plus attribué.`);
    });
    const rotate = el("button", {
      type: "button",
      onclick: async () => {
        if (!confirm(`Créer un nouveau jeton pour ${d.uid} ?\nL’ancien ne marchera plus : il faudra reflasher le bracelet.`)) return;
        const r = await act(() => api(`/api/v1/admin/devices/${encodeURIComponent(d.uid)}/token`, { method: "POST" }));
        if (r) showToken(r);
      },
    }, "Nouveau jeton");
    return el("tr", {}, el("td", {}, el("code", {}, d.uid)), el("td", {}, owner),
      el("td", {}, fmtLastSeen(d.last_seen)), el("td", { class: "actions" }, rotate));
  }));
  $("devices-table").hidden = !devices.length;
  $("devices-empty").hidden = !!devices.length;
}

$("device-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const uid = $("d-uid").value.trim();
  const owner_id = $("d-owner").value ? Number($("d-owner").value) : null;
  const r = await act(() => api("/api/v1/admin/devices", { method: "POST", body: { uid, owner_id } }),
    `Bracelet ${uid} ajouté.`);
  if (r) { e.target.reset(); showToken(r); }
});

// ---------- caregiver access ----------
async function loadLinks() {
  const links = await api("/api/v1/admin/links");
  $("links-table").querySelector("tbody").replaceChildren(...links.map((l) => el("tr", {},
    el("td", {}, label(l.user)),
    el("td", {}, label(l.caregiver)),
    el("td", {}, fmtDate(l.granted_at)),
    el("td", { class: "actions" }, el("button", {
      type: "button", class: "danger",
      onclick: () => {
        if (!confirm(`Retirer l’accès de ${label(l.caregiver)} aux données de ${label(l.user)} ?`)) return;
        act(() => api(`/api/v1/admin/links/${l.id}`, { method: "DELETE" }), "Accès retiré.");
      },
    }, "Retirer")))));
  $("links-table").hidden = !links.length;
  $("links-empty").hidden = !!links.length;
}

function fillLinkSelects() {
  const opts = (role) => users.filter((u) => u.role === role && u.active)
    .map((u) => el("option", { value: String(u.id) }, `${label(u)} (${u.email})`));
  $("l-user").replaceChildren(...opts("user"));
  $("l-caregiver").replaceChildren(...opts("caregiver"));
}

$("link-form").addEventListener("submit", (e) => {
  e.preventDefault();
  const user_id = Number($("l-user").value), caregiver_id = Number($("l-caregiver").value);
  if (!user_id || !caregiver_id) {
    notify("Il faut au moins un compte Utilisateur et un compte Accompagnant actifs.", "error");
    return;
  }
  act(() => api("/api/v1/admin/links", { method: "POST", body: { user_id, caregiver_id } }), "Accès donné.");
});

// ---------- load ----------
async function loadAll() {
  users = await api("/api/v1/admin/users");
  renderUsers();
  const keep = $("d-owner").value;
  $("d-owner").replaceChildren(...ownerOptions(null));
  $("d-owner").value = keep;
  fillLinkSelects();
  await Promise.all([loadDevices(), loadLinks()]);
}

(async () => {
  me = await initPage(["admin"]);
  await loadAll();
})().catch((e) => { if (e.status !== 401 && e.message !== "redirect") notify(e.message, "error"); });
