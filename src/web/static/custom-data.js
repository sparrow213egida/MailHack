const customForm = document.querySelector("#office-custom-data");
const monthField = customForm.elements.month;
const customFields = document.querySelector("#custom-data-fields");
const monthStatus = document.querySelector("#custom-month-status");
let monthRequest;
let selectedYear = customFields.dataset.month.slice(0, 4);

function selectedCustomMonth(allowShort = false) {
    const input = monthField.value;
    const full = /^(0[1-9]|1[0-2])\.(?!0000)([0-9]{4})$/.exec(input);
    if (full) {
        selectedYear = full[2];
        return selectedYear + "-" + full[1];
    }
    const short = allowShort && /^(0?[1-9]|1[0-2])\.?$/.exec(input);
    return short ? selectedYear + "-" + short[1].padStart(2, "0") : null;
}

function confirmMonth() {
    const month = selectedCustomMonth(true);
    if (!month) {
        monthField.setCustomValidity("Укажите месяц от 01 до 12 и год из четырёх цифр, например 12.2026.");
        monthField.setAttribute("aria-invalid", "true");
        return null;
    }
    monthField.value = month.slice(5) + "." + month.slice(0, 4);
    return month;
}

async function updateCustomMonth(month) {
    if (monthRequest?.month === month) return;
    monthRequest?.controller.abort();
    monthRequest = undefined;
    customFields.inert = false;
    customFields.removeAttribute("aria-busy");
    monthStatus.textContent = "";
    if (!month || customFields.dataset.month === month) return;

    const controller = new AbortController();
    const pending = {month, controller};
    monthRequest = pending;
    customFields.inert = true;
    customFields.setAttribute("aria-busy", "true");
    const source = new URL(customForm.action);
    source.searchParams.set("month", month);
    try {
        const response = await fetch(source, {signal: controller.signal, cache: "no-store"});
        if (!response.ok) throw new Error("Unable to load monthly data");
        const page = new DOMParser().parseFromString(await response.text(), "text/html");
        const replacement = page.querySelector("#custom-data-fields");
        if (monthRequest !== pending) return;
        if (!replacement || replacement.dataset.month !== month) throw new Error("Unexpected monthly data");
        customFields.replaceChildren(...replacement.childNodes);
        customFields.dataset.month = month;
    } catch (error) {
        if (monthRequest === pending && error.name !== "AbortError") {
            monthStatus.textContent = "Не удалось показать данные. Проверьте соединение и введите месяц снова.";
        }
    } finally {
        if (monthRequest === pending) {
            monthRequest = undefined;
            customFields.inert = false;
            customFields.removeAttribute("aria-busy");
        }
    }
}

document.addEventListener("input", event => {
    if (event.target !== monthField) return;
    monthField.removeAttribute("aria-invalid");
    updateCustomMonth(selectedCustomMonth());
});

monthField.addEventListener("blur", () => {
    const month = confirmMonth();
    if (monthField.validity.valid) updateCustomMonth(month);
});

customForm.addEventListener("keydown", event => {
    if (event.key !== "Enter" || !(event.target instanceof HTMLInputElement)) return;
    if (event.target === monthField) {
        event.preventDefault();
        const month = confirmMonth();
        if (monthField.reportValidity()) updateCustomMonth(month);
        return;
    }
    const save = event.target.closest("article")?.querySelector("button[name=definition_id]");
    if (save) {
        event.preventDefault();
        customForm.requestSubmit(save);
    }
});

customForm.addEventListener("submit", event => {
    const month = confirmMonth();
    if (!monthField.reportValidity() || !event.submitter) {
        event.preventDefault();
    } else if (customFields.dataset.month !== month || monthRequest) {
        event.preventDefault();
        updateCustomMonth(month);
    }
});
