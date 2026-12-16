"use strict";
// Shared by every page: API calls with the session cookie, sign-in check, header.

const ROLE_LABELS = { user: "Utilisateur", caregiver: "Accompagnant", admin: "Administrateur" };

const $ = (id) => document.getElementById(id);

class ApiError extends Error {
  constructor(status, message) { super(message); this.status = status; }
}

// FastAPI errors: {"detail": "text"} or {"detail": [{"msg": "Value error, text"}, ...]}
function detailText(d) {
  if (!d) return "";
  if (typeof d === "string") return d;
  if (Array.isArray(d)) return d.map((x) => String(x.msg || "").replace(/^Value error, /, "")).join(" ");
  return "";
}

// opts.body (object) is sent as JSON. A 401 sends the browser to the sign-in page,
// unless opts.noRedirect is set.
async function api(path, opts = {}) {
  const init = { method: opts.method || "GET", credentials: "same-origin", headers: {} };
  if (opts.body !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(opts.body);
  }
  let r;
  try {
    r = await fetch(path, init);
  } catch {
    throw new ApiError(0, "Impossible de joindre le serveur MedAId. Vérifiez que le backend (uvicorn) est lancé.");
  }
  if (r.status === 401 && !opts.noRedirect) {
    goLogin();
    throw new ApiError(401, "Connexion requise.");
  }
  if (!r.ok) {
    let msg = `Erreur ${r.status}`;
    try { msg = detailText((await r.json()).detail) || msg; } catch { /* not JSON */ }
    throw new ApiError(r.status, msg);
  }
  return r.json();
}

function goLogin() {
  location.replace("login.html?next=" + encodeURIComponent(location.pathname + location.search));
}

const homeFor = (me) => (me.role === "admin" ? "admin.html" : "index.html");

// Same-site relative paths only, so ?next= cannot send someone to another site.
function safeNext(n) {
  return n && /^\/(?!\/)/.test(n) && !n.includes("login.html") && !n.includes("\\") ? n : null;
}

// API datetimes are UTC without a "Z": add it so the browser does not read them as local time.
const parseUtc = (s) => Date.parse(/(Z|[+-]\d\d:\d\d)$/.test(s) ? s : s + "Z");
const fmtDate = (s) => new Date(parseUtc(s)).toLocaleDateString("fr-FR", { day: "2-digit", month: "2-digit", year: "numeric" });

function el(tag, props = {}, ...children) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (k === "class") e.className = v;
    else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else if (k in e && typeof v !== "string") e[k] = v;
    else e.setAttribute(k, v);
  }
  e.append(...children.filter((c) => c != null));
  return e;
}

function renderHeader(me) {
  const links = me.role === "admin"
    ? [["admin.html", "Administration"], ["compte.html", "Mon compte"]]
    : [["index.html", "Tableau de bord"], ["compte.html", "Mon compte"]];
  const brand = document.querySelector(".topbar .brand");
  if (brand) brand.href = homeFor(me);
  const here = location.pathname.split("/").pop() || "index.html";
  $("nav").replaceChildren(...links.map(([href, text]) =>
    el("a", { href, ...(href === here && { "aria-current": "page" }) }, text)));
  const out = el("button", { type: "button", onclick: logout }, "Se déconnecter");
  $("user-menu").replaceChildren(
    el("span", { class: "user-who" },
      el("span", { class: "user-name" }, me.name || me.email),
      el("span", { class: "user-role" }, ROLE_LABELS[me.role] || me.role)),
    out);
}

async function logout() {
  try { await api("/api/v1/auth/logout", { method: "POST", noRedirect: true }); } catch { /* signed out anyway */ }
  location.replace("login.html");
}

// Every protected page starts with this. Wrong role -> that role's home page.
async function initPage(roles) {
  const me = await api("/api/v1/auth/me");
  if (roles && !roles.includes(me.role)) {
    location.replace(homeFor(me));
    throw new ApiError(403, "redirect");
  }
  renderHeader(me);
  document.body.classList.remove("auth-pending");
  return me;
}

// Page messages: one success line and one error line at the top of <main>.
function notify(msg, kind = "ok") {
  const ok = $("notice"), err = $("error");
  if (ok) ok.hidden = true;
  if (err) err.hidden = true;
  const box = kind === "ok" ? ok : err;
  if (!box || !msg) return;
  box.textContent = msg;
  box.hidden = false;
  box.scrollIntoView({ block: "nearest" });
}

// Random password for an account an admin creates (to hand over, then changed by its owner).
function generatePassword() {
  const chars = "abcdefghijkmnopqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789";
  const v = crypto.getRandomValues(new Uint32Array(16));
  return Array.from(v, (x) => chars[x % chars.length]).join("");
}
