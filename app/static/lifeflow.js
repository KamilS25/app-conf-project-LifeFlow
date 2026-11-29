import { accountForm, codeField, passwordField, securitySettings } from "./account-ui.js";
import { announce, api, browserSession, button, closeEditor, el, field } from "./ui.js";
import { finance, goals, overview, tasks } from "./views.js";

const main = document.querySelector("main");
const nav = document.querySelector(".nav");
const accountBox = document.querySelector("#account");
const notices = document.querySelector("#notice");
const routes = { overview, tasks, goals, finance };
const titles = { overview: "Обзор", tasks: "Задачи", goals: "Цели", finance: "Финансы", security: "Безопасность" };
const sessionChannel = new BroadcastChannel("lifeflow-session");
let account = null;
let demoAvailable = false;
let emailConfirmation = false;
let generation = 0;
let sessionCheck = 0;

function signIn(register = false) {
  generation += 1;
  closeEditor();
  nav.hidden = true;
  accountBox.replaceChildren();
  main.setAttribute("aria-busy", "false");
  document.title = register ? "Регистрация — LifeFlow" : "Вход — LifeFlow";

  const emailFirst = register && emailConfirmation;
  const form = el("form", { class: "access-form" },
    emailField(), !emailFirst && passwordField("Пароль", "password", register));
  const error = el("p", { class: "form-error", role: "alert", hidden: true });
  const submit = el("button", { type: "submit", class: "button primary" }, register ? "Создать аккаунт" : "Войти");
  const toggle = button(register ? "Уже есть аккаунт? Войти" : "Создать аккаунт", () => {
    signIn(!register);
    main.querySelector("input").focus();
  }, "text-button accent-link");
  const demo = demoAvailable && button("Посмотреть демо →", async control => {
    control.disabled = true;
    submit.disabled = true;
    error.hidden = true;
    try {
      await enter(await api("/auth/demo", "POST"));
    } catch (problem) {
      error.textContent = problem.message;
      error.hidden = false;
    } finally {
      control.disabled = false;
      submit.disabled = false;
    }
  });

  form.append(error, submit);
  form.addEventListener("submit", async event => {
    event.preventDefault();
    error.hidden = true;
    submit.disabled = true;
    if (demo) demo.disabled = true;
    try {
      const data = Object.fromEntries(new FormData(form));
      await enter(await api(register ? "/auth/register" : "/auth/login", "POST", data));
    } catch (problem) {
      error.textContent = problem.message;
      error.hidden = false;
    } finally {
      submit.disabled = false;
      if (demo) demo.disabled = false;
    }
  });

  main.replaceChildren(el("div", { class: "access-grid" },
    el("section", { class: "welcome" },
      el("div", { class: "orange-rule", "aria-hidden": "true" }),
      el("h1", {}, "Задачи, цели и финансы"),
      el("p", {}, "Планируйте дела, отслеживайте прогресс и ведите учёт в четырёх валютах.")),
    el("section", { class: "feature-card access-card" },
      el("h2", {}, register ? "Регистрация" : "Вход"),
      register && el("p", { class: "muted" }, emailFirst
        ? "Подтвердите адрес, чтобы создать пароль."
        : "Используйте пароль из 15 символов или больше."),
      form, toggle, !register && emailConfirmation
        && button("Забыли пароль?", forgotPassword, "text-button accent-link"),
      demo && el("div", { class: "demo-action" }, demo))));
}

function emailField() {
  return field("Email", "email", { type: "email", required: true, autocomplete: "email", maxlength: 254 });
}

function accessPage(title, ...body) {
  generation += 1;
  closeEditor();
  nav.hidden = true;
  accountBox.replaceChildren();
  document.title = `${title} — LifeFlow`;
  main.setAttribute("aria-busy", "false");
  main.replaceChildren(el("section", { class: "feature-card access-card security-card" },
    el("h1", {}, title), ...body, button("Ко входу", () => signIn(), "text-button accent-link")));
  main.focus();
}

function checkEmail() {
  accessPage("Проверьте почту", el("p", {},
    "Если для этого адреса доступно запрошенное действие, LifeFlow отправит письмо со ссылкой."));
}

function forgotPassword() {
  accessPage("Восстановить пароль", accountForm([emailField()], "Отправить ссылку", async values => {
    await api("/auth/forgot", "POST", values);
    checkEmail();
  }));
}

function openMailLink(path, token) {
  history.replaceState(null, "", location.pathname);
  if (path === "reset") {
    accessPage("Новый пароль", accountForm([
      passwordField("Новый пароль", "password", true), codeField(false),
    ], "Восстановить доступ", async values => {
      await api("/auth/reset", "POST", { ...values, token });
      leave("Пароль изменён. Войдите снова.");
    }));
  } else {
    const newAccount = path === "verify";
    accessPage("Подтвердить email", accountForm([
      passwordField(newAccount ? "Создайте пароль" : "Текущий пароль", "password", newAccount),
    ], "Подтвердить", async values => enter(await api("/auth/verify", "POST", { ...values, token }))));
  }
}

async function enter(result) {
  if (result.pending) {
    checkEmail();
    return;
  }
  if (result.challenge) {
    accessPage("Двухфакторная защита", accountForm([codeField()], "Подтвердить вход", async values => {
      await enter(await api("/auth/mfa/login", "POST", { ...values, token: result.challenge }));
    }));
    return;
  }
  await refreshSession({ localChange: true });
  history.replaceState(null, "", "#overview");
  render(true);
}

function leave(message, notify = true) {
  sessionCheck += 1;
  account = null;
  notices.hidden = true;
  history.replaceState(null, "", location.pathname);
  signIn();
  main.querySelector("input").focus();
  if (notify) sessionChannel.postMessage("changed");
  if (message) announce(message);
}

async function refreshSession({ localChange = false, clear = false } = {}) {
  const check = ++sessionCheck;
  const previous = browserSession();
  if (clear && account) {
    generation += 1;
    closeEditor();
    main.replaceChildren(el("p", { class: "loading", role: "status" }, "Проверяем сеанс…"));
    accountBox.replaceChildren();
  }
  try {
    const user = await api("/auth/me");
    if (check !== sessionCheck) return;
    const changed = browserSession() !== previous;
    account = user;
    if (changed) {
      generation += 1;
      closeEditor();
      notices.hidden = true;
      accountBox.replaceChildren();
    }
    if (localChange) {
      showAccount();
      sessionChannel.postMessage("changed");
    }
    else if (changed || clear) await render(true);
  } catch (problem) {
    if (check === sessionCheck && (problem.status === 401 || clear || localChange)) leave(null, false);
    if (problem.status !== 401) announce(problem.message);
  }
}

function showAccount() {
  nav.hidden = false;
  accountBox.replaceChildren(
    el("span", { class: account.demo ? "demo-label" : "account-email" }, account.demo ? "Демоданные" : account.email),
    !account.demo && el("a", { href: "#security", class: "button small" }, "Безопасность"),
    button("Выйти", async control => {
      control.disabled = true;
      try {
        await api("/auth/logout", "POST");
        leave();
      } catch (problem) {
        announce(problem.message);
        control.disabled = false;
      }
    }, "button small"));
}

async function render(moveFocus = false) {
  if (!account) return;
  const requestId = ++generation;
  const [route, action] = location.hash.slice(1).split("/");
  const page = Object.hasOwn(routes, route) || (route === "security" && !account.demo) ? route : "overview";
  if (!accountBox.childElementCount) showAccount();
  document.title = `${titles[page]} — LifeFlow`;
  for (const link of nav.querySelectorAll("a")) {
    if (link.dataset.page === page) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  main.setAttribute("aria-busy", "true");
  if (moveFocus) main.replaceChildren(el("p", { class: "loading", role: "status" }, "Загружаем раздел…"));
  try {
    const refresh = () => render();
    const content = page === "security"
      ? await securitySettings({ refresh, leave, statusChanged: () => refreshSession({ localChange: true }) })
      : await routes[page](refresh, action === "new", () => requestId === generation);
    if (requestId !== generation) return;
    main.replaceChildren(...content);
    if (moveFocus && !document.querySelector("dialog[open]")) main.focus();
  } catch (problem) {
    if (requestId !== generation) return;
    main.replaceChildren(el("section", { class: "feature-card empty" },
      el("h1", {}, "Раздел не загрузился"), el("p", { role: "alert" }, problem.message),
      button("Попробовать ещё раз", () => render(true))));
  } finally {
    if (requestId === generation) main.setAttribute("aria-busy", "false");
  }
}

window.addEventListener("hashchange", () => {
  if (location.hash === "#content") return;
  closeEditor();
  render(true);
});
window.addEventListener("session-expired", () => {
  refreshSession({ clear: true });
});
sessionChannel.addEventListener("message", () => refreshSession({ clear: true }));
window.addEventListener("pageshow", event => { if (event.persisted) refreshSession({ clear: true }); });
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible" && account) refreshSession();
});
document.querySelector(".skip").addEventListener("click", event => {
  event.preventDefault();
  main.focus();
});

try {
  const options = await api("/app/config");
  demoAvailable = options.demo_available;
  emailConfirmation = options.email_confirmation;
  const [path, token] = location.hash.slice(1).split("/");
  if (token && ["verify", "verify-existing", "reset"].includes(path)) openMailLink(path, token);
  else {
    account = await api("/auth/me");
    await render();
  }
} catch (problem) {
  signIn();
  if (problem.status !== 401) announce(problem.message);
}
