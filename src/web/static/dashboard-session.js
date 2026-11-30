window.addEventListener("pagehide", () => {
    document.documentElement.style.visibility = "hidden";
});

window.addEventListener("pageshow", event => {
    if (event.persisted) {
        // A restored page can belong to a session that has since ended or changed.
        window.location.reload();
    }
});
