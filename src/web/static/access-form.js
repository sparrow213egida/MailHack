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

for (const group of facilities?.querySelectorAll(".facility-region") ?? []) {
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

if (role) {
    role.addEventListener("change", updateFields);
    updateFields();

    const search = facilities.querySelector("[data-office-search]");
    const empty = facilities.querySelector("[data-office-empty]");
    const groups = [...facilities.querySelectorAll(".facility-region")];
    let opened = null;
    search.closest("label").hidden = false;
    search.addEventListener("keydown", event => {
        if (event.key === "Enter") event.preventDefault();
    });
    search.addEventListener("input", () => {
        const query = search.value.trim().toLowerCase();
        if (query && opened === null) opened = groups.map(group => group.open);

        let hasMatches = false;
        for (const [index, group] of groups.entries()) {
            let groupMatches = false;
            for (const input of group.querySelectorAll('input[name="office"]')) {
                const matches = input.value.toLowerCase().includes(query);
                input.closest("label").hidden = !matches;
                groupMatches ||= matches;
            }
            group.hidden = !groupMatches;
            if (query) group.open = groupMatches;
            else if (opened !== null) group.open = opened[index];
            hasMatches ||= groupMatches;
        }
        empty.hidden = hasMatches || !query;
        if (!query) opened = null;
    });
}

for (const picker of document.querySelectorAll("[data-office-picker]")) {
    const search = picker.querySelector("[data-office-search]");
    const empty = picker.querySelector("[data-office-empty]");
    const select = picker.querySelector("select");
    const groups = [...select.children].map(element => ({
        element,
        options: element.tagName === "OPTGROUP" ? [...element.children] : [element],
    }));
    search.closest("label").hidden = false;
    select.size = 5;

    search.addEventListener("input", () => {
        const query = search.value.trim().toLowerCase();
        const selected = select.value;
        const results = [];
        let hasMatches = false;
        for (const {element, options} of groups) {
            const matches = options.filter(option => {
                const matchesQuery = option.value !== "" && option.value.toLowerCase().includes(query);
                hasMatches ||= matchesQuery;
                return matchesQuery || !option.value || option.value === selected;
            });
            if (!matches.length) continue;
            const result = element.cloneNode(false);
            if (element.tagName === "OPTGROUP") {
                result.append(...matches.map(option => option.cloneNode(true)));
            } else {
                result.textContent = element.textContent;
            }
            results.push(result);
        }
        select.replaceChildren(...results);
        select.value = selected;
        empty.hidden = hasMatches || !query;
    });

    search.addEventListener("keydown", event => {
        if (event.key !== "Enter") return;
        event.preventDefault();
        const query = search.value.trim().toLowerCase();
        if (!query) return;
        const matches = [...select.options].filter(option => option.value.toLowerCase().includes(query));
        const office = matches.find(option => option.value.toLowerCase() === query)
            || (matches.length === 1 ? matches[0] : null);
        if (office) {
            select.value = office.value;
            select.focus();
        }
    });
}

const teamOfficeBatch = 10;
for (const member of document.querySelectorAll("[data-team-member]")) {
    const more = member.querySelector("[data-team-more]");
    if (!more) continue;
    const offices = [...member.querySelectorAll("[data-team-office]")];
    let shown = teamOfficeBatch;
    for (const assignment of offices.slice(shown)) assignment.hidden = true;
    more.hidden = false;
    more.addEventListener("click", () => {
        for (const assignment of offices.slice(shown, shown + teamOfficeBatch)) {
            assignment.hidden = false;
        }
        shown += teamOfficeBatch;
        more.hidden = shown >= offices.length;
    });
}
