const role = document.getElementById("role-select");
const office = document.getElementById("office-field");
const region = document.getElementById("region-field");
const facilities = document.getElementById("facility-field");

function showField(field, shown) {
    if (!field) return;
    field.hidden = !shown;
    for (const select of field.querySelectorAll("select")) {
        select.disabled = !shown;
        select.required = shown;
    }
}

function updateFields() {
    const facility = role.value === "2";
    showField(office, !facility && role.value !== "3" && role.value !== "revoke");
    showField(region, role.value === "3");
    facilities.hidden = !facility;
    facilities.disabled = !facility;
}

for (const group of facilities.querySelectorAll(".facility-region")) {
    const selectAll = group.querySelector("[data-select-region]");
    const offices = [...group.querySelectorAll('input[name="office"]')];
    selectAll.closest("label").hidden = false;
    function updateRegion() {
        selectAll.checked = offices.every(input => input.checked);
        selectAll.indeterminate = !selectAll.checked && offices.some(input => input.checked);
    }
    group.addEventListener("change", event => {
        if (event.target === selectAll) {
            for (const input of offices) input.checked = selectAll.checked;
        }
        updateRegion();
    });
    updateRegion();
}

role.addEventListener("change", updateFields);
updateFields();
