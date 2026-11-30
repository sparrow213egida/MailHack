const dateMaskSizes = { date: 8, minutes: 12, seconds: 14 };
const dateSeparators = { 2: ".", 4: ".", 8: " ", 10: ":", 12: ":" };

for (const field of document.querySelectorAll("[data-date-mask]")) {
    const maxDigits = dateMaskSizes[field.dataset.dateMask];
    field.addEventListener("paste", event => {
        const pasted = event.clipboardData.getData("text");
        if (pasted.replace(/[^0-9]/g, "").length > maxDigits) {
            event.preventDefault();
            field.setCustomValidity("Проверьте дату. Год должен содержать четыре цифры.");
            field.reportValidity();
        }
    });
    field.addEventListener("input", () => {
        field.setCustomValidity("");
        const cursor = field.selectionStart;
        const digitsBeforeCursor = field.value.slice(0, cursor).replace(/[^0-9]/g, "").length;
        const digits = field.value.replace(/[^0-9]/g, "").slice(0, maxDigits);
        let formatted = "";
        let newCursor = 0;
        for (let index = 0; index < digits.length; index++) {
            formatted += (dateSeparators[index] || "") + digits[index];
            if (index < digitsBeforeCursor) newCursor = formatted.length;
        }
        if (field.value !== formatted) {
            field.value = formatted;
            field.setSelectionRange(newCursor, newCursor);
        }
    });
}
