const taskLink = document.querySelector("[data-task-notifications]");
const taskDot = taskLink.querySelector(".task-notification-dot");
const renderedReminders = Array.from(
    document.querySelectorAll("[data-reminder-key]"),
    (item) => item.dataset.reminderKey,
);

let notificationRequestPending = false;

async function updateTaskNotifications() {
    if (document.visibilityState !== "visible" || notificationRequestPending) {
        return;
    }
    notificationRequestPending = true;
    try {
        const options = { cache: "no-store", redirect: "error" };
        if (renderedReminders.length > 0) {
            options.method = "POST";
            options.body = new URLSearchParams({ csrf: taskLink.dataset.csrf });
            for (const key of renderedReminders) {
                options.body.append("key", key);
            }
        }
        const response = await fetch(taskLink.dataset.taskNotifications, options);
        if (!response.ok) {
            return;
        }
        const { unread } = await response.json();
        if (options.method === "POST") {
            renderedReminders.length = 0;
        }
        taskDot.hidden = !unread;
        if (unread) {
            taskLink.setAttribute("aria-label", "Мои задачи, есть новые уведомления");
        } else {
            taskLink.removeAttribute("aria-label");
        }
    } catch {
        // Keep the last known state if the connection or session is unavailable.
    } finally {
        notificationRequestPending = false;
    }
}

if (renderedReminders.length > 0) {
    updateTaskNotifications();
}
document.addEventListener("visibilitychange", updateTaskNotifications);
window.addEventListener("pageshow", (event) => {
    if (event.persisted) {
        updateTaskNotifications();
    }
});
window.setInterval(updateTaskNotifications, 20000);
