const role = document.getElementById("role-select");
const office = document.getElementById("office-field");
const region = document.getElementById("region-field");

function showField(field, shown) {
    if (!field) return;
    field.hidden = !shown;
    const select = field.querySelector("select");
    select.disabled = !shown;
    select.required = shown;
}

function updateFields() {
    showField(office, role.value !== "3" && role.value !== "revoke");
    showField(region, role.value === "3");
}

role.addEventListener("change", updateFields);
updateFields();
