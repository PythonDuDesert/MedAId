"use strict";

async function loadCaregivers() {
  const list = await api("/api/v1/me/caregivers");
  $("cg-table").querySelector("tbody").replaceChildren(...list.map((c) => el("tr", {},
    el("td", {}, c.name || "—"),
    el("td", {}, c.email),
    el("td", {}, fmtDate(c.granted_at)),
    el("td", { class: "actions" }, el("button", {
      type: "button", class: "danger",
      onclick: async (e) => {
        if (!confirm(`Retirer l’accès de ${c.name || c.email} à vos données ?`)) return;
        e.target.disabled = true;
        try {
          await api(`/api/v1/me/caregivers/${c.id}`, { method: "DELETE" });
          notify(`${c.name || c.email} n’a plus accès à vos données.`);
        } catch (err) { notify(err.message, "error"); }
        loadCaregivers();
      },
    }, "Retirer l’accès")))));
  $("cg-table").hidden = !list.length;
  $("cg-empty").hidden = !!list.length;
}

async function loadFollowing() {
  const list = await api("/api/v1/me/devices");
  $("fw-table").querySelector("tbody").replaceChildren(...list.map((d) => el("tr", {},
    el("td", {}, d.owner_name || d.owner_email),
    el("td", {}, el("a", { href: `index.html?device=${encodeURIComponent(d.uid)}` }, d.uid)))));
  $("fw-table").hidden = !list.length;
  $("fw-empty").hidden = !!list.length;
}

$("cg-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const email = $("cg-email").value.trim();
  if (!email) return;
  try {
    await api("/api/v1/me/caregivers", { method: "POST", body: { email } });
    notify(`Accès donné à ${email}.`);
    $("cg-email").value = "";
  } catch (err) { notify(err.message, "error"); }
  loadCaregivers();
});

$("pw-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const current = $("pw-current").value, fresh = $("pw-new").value;
  if (fresh !== $("pw-confirm").value) {
    notify("Les deux nouveaux mots de passe sont différents.", "error");
    return;
  }
  try {
    await api("/api/v1/auth/password", { method: "POST", body: { current, new: fresh } });
    e.target.reset();
    notify("Mot de passe changé. Vos autres appareils connectés ont été déconnectés.");
  } catch (err) { notify(err.message, "error"); }
});

(async () => {
  const me = await initPage();
  $("p-name").textContent = me.name || "—";
  $("p-email").textContent = me.email;
  $("p-role").textContent = ROLE_LABELS[me.role] || me.role;
  if (me.role === "user") { $("sharing").hidden = false; await loadCaregivers(); }
  if (me.role === "caregiver") { $("following").hidden = false; await loadFollowing(); }
})().catch((e) => { if (e.status !== 401) notify(e.message, "error"); });
