"use strict";

const next = safeNext(new URLSearchParams(location.search).get("next"));
const go = (me) => location.replace(next && me.role !== "admin" ? next : homeFor(me));

// Already signed in: skip this page.
api("/api/v1/auth/me", { noRedirect: true }).then(go).catch(() => {});

$("login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const email = $("email").value.trim(), password = $("password").value;
  if (!email || !password) {
    notify("Saisissez votre adresse e-mail et votre mot de passe.", "error");
    return;
  }
  $("submit").disabled = true;
  try {
    go(await api("/api/v1/auth/login", { method: "POST", body: { email, password }, noRedirect: true }));
  } catch (err) {
    notify(err.message, "error");
    $("password").value = "";
    $("password").focus();
    $("submit").disabled = false;
  }
});

$("email").focus();
