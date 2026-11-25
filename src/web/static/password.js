const password = document.getElementById("password");
const toggle = document.getElementById("toggle-password");

toggle.hidden = false;
toggle.addEventListener("click", () => {
    const visible = password.type === "password";
    password.type = visible ? "text" : "password";
    toggle.setAttribute("aria-pressed", String(visible));
    toggle.title = visible ? "Скрыть пароль" : "Показать пароль";
});
