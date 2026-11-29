import { api, button, el, field } from "./ui.js";

export function passwordField(label = "Пароль", name = "password", fresh = false) {
  return field(label, name, {
    type: "password", required: true, autocomplete: fresh ? "new-password" : "current-password",
    maxlength: 128, minlength: fresh ? 15 : 1,
  });
}

export function codeField(required = true) {
  return field("Код приложения или резервный код", "code", {
    required, autocomplete: "one-time-code", maxlength: 24,
  });
}

export function accountForm(fields, label, submit) {
  const error = el("p", { class: "form-error", role: "alert", hidden: true });
  const control = el("button", { class: "button primary", type: "submit" }, label);
  const form = el("form", { class: "access-form" }, ...fields, error, control);
  form.addEventListener("submit", async event => {
    event.preventDefault();
    control.disabled = true;
    error.hidden = true;
    try {
      await submit(Object.fromEntries(new FormData(form)));
    } catch (problem) {
      error.textContent = problem.message;
      error.hidden = false;
    } finally {
      control.disabled = false;
    }
  });
  return form;
}

export async function securitySettings({ statusChanged, leave, refresh }) {
  const config = await api("/auth/security");
  const factor = config.mfa_enabled ? [codeField()] : [];
  const section = (title, ...body) => el("section", { class: "feature-card access-card security-card" },
    el("h2", {}, title), ...body);
  const mfa = section("Двухфакторная защита", el("p", { class: "muted" },
    config.mfa_enabled ? "Включена" : "Выключена"));
  if (config.mfa_enabled) {
    mfa.append(accountForm([passwordField(), codeField()], "Выключить защиту", async values => {
      await api("/auth/mfa/disable", "POST", values);
      await statusChanged();
      refresh();
    }));
  } else if (config.mfa_available) {
    const setup = accountForm([passwordField()], "Настроить защиту", async values => {
      const enrollment = await api("/auth/mfa/setup", "POST", values);
      mfa.replaceChildren(el("h2", {}, "Настройка двухфакторной защиты"),
        el("p", {}, "Добавьте этот ключ в приложение для одноразовых кодов."),
        el("code", { class: "mfa-secret" }, enrollment.secret),
        accountForm([passwordField(), codeField()], "Включить защиту", async confirmation => {
          const result = await api("/auth/mfa/enable", "POST", confirmation);
          await statusChanged();
          mfa.replaceChildren(el("h2", {}, "Сохраните резервные коды"),
            el("p", {}, "Каждый код можно использовать один раз. Сохраните их в надёжном месте."),
            el("ul", { class: "recovery-codes" }, ...result.recovery_codes.map(code => el("li", {}, el("code", {}, code)))),
            button("Готово", refresh));
        }));
    });
    mfa.append(setup);
  }
  return [
    el("h1", {}, "Безопасность аккаунта"),
    mfa,
    section("Изменить пароль", accountForm(
      [passwordField("Текущий пароль"), passwordField("Новый пароль", "new_password", true), ...factor],
      "Сменить пароль", async values => {
        await api("/auth/password", "POST", values);
        leave("Пароль изменён. Войдите снова.");
      })),
    section("Завершить все сеансы", accountForm(
      [passwordField(), ...factor.map(() => codeField())], "Выйти на всех устройствах", async values => {
        await api("/auth/logout-all", "POST", values);
        leave("Все сеансы завершены.");
      })),
    section("Удалить аккаунт", el("p", {}, "Задачи, цели и финансовые записи будут удалены."),
      accountForm([passwordField(), ...factor.map(() => codeField()),
        field("Подтвердить удаление аккаунта", "confirm", { type: "checkbox", required: true })],
      "Удалить аккаунт", async ({ confirm, ...values }) => {
        if (!confirm) return;
        await api("/auth/account", "DELETE", values);
        leave("Аккаунт удалён.");
      })),
  ];
}
