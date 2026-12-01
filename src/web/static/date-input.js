const dateMaskSizes = { month: 6, date: 8, minutes: 12, seconds: 14 };
const dateSeparators = { 2: ".", 4: ".", 8: " ", 10: ":", 12: ":" };

document.addEventListener("paste", event => {
    const field = event.target;
    const maxDigits = dateMaskSizes[field.dataset?.dateMask];
    if (maxDigits) {
        const pasted = event.clipboardData.getData("text");
        if (pasted.replace(/[^0-9]/g, "").length > maxDigits) {
            event.preventDefault();
            field.setCustomValidity(field.dataset.dateMask === "month"
                ? "Укажите месяц в формате ММ.ГГГГ."
                : "Проверьте дату. Год должен содержать четыре цифры.");
            field.reportValidity();
        }
    }
});

document.addEventListener("input", event => {
    const field = event.target;
    const maxDigits = dateMaskSizes[field.dataset?.dateMask];
    if (maxDigits) {
        const isMonth = field.dataset.dateMask === "month";
        const separators = isMonth ? {2: "."} : dateSeparators;
        field.setCustomValidity("");
        const cursor = field.selectionStart;
        const digitsBeforeCursor = field.value.slice(0, cursor).replace(/[^0-9]/g, "").length;
        const digits = field.value.replace(/[^0-9]/g, "").slice(0, maxDigits);
        let formatted = "";
        let newCursor = 0;
        for (let index = 0; index < digits.length; index++) {
            formatted += (separators[index] || "") + digits[index];
            if (index < digitsBeforeCursor) newCursor = formatted.length;
        }
        if (isMonth && digits.length === 2 && !event.inputType?.startsWith("delete")) {
            formatted += ".";
            if (digitsBeforeCursor >= 2) newCursor = formatted.length;
        }
        if (field.value !== formatted) {
            field.value = formatted;
            field.setSelectionRange(newCursor, newCursor);
        }
    }
});
