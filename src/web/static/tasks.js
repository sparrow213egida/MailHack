const taskForm = document.querySelector("#task-form");
const repeatUnit = taskForm.elements.unit;
const intervalField = document.querySelector("#task-interval");

function updateScheduleFields() {
    const repeats = repeatUnit.value !== "";
    intervalField.hidden = !repeats;
    taskForm.elements.interval.disabled = !repeats;
    taskForm.elements.interval.required = repeats;
    taskForm.elements.first_at.required = repeats;
}

repeatUnit.addEventListener("change", updateScheduleFields);
updateScheduleFields();
