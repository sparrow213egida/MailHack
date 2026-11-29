const role = document.getElementById("role-select");
const office = document.getElementById("office-field");
const region = document.getElementById("region-field");
const officeSelect = document.getElementById("office-select");
const officeLabel = document.getElementById("office-label");
const facilityHelp = document.getElementById("facility-help");

function showField(field, shown) {
    if (!field) return;
    field.hidden = !shown;
    const select = field.querySelector("select");
    select.disabled = !shown;
    select.required = shown;
}

function updateFields() {
    const facility = role.value === "2";
    if (officeSelect.multiple !== facility) {
        officeSelect.selectedIndex = -1;
        officeSelect.multiple = facility;
        if (!facility) officeSelect.selectedIndex = 0;
    }
    officeSelect.options[0].disabled = facility;
    officeLabel.textContent = facility ? "Отделения службы эксплуатации" : "Отделение";
    facilityHelp.hidden = !facility;
    showField(office, role.value !== "3" && role.value !== "revoke");
    showField(region, role.value === "3");
}

role.addEventListener("change", updateFields);
updateFields();
