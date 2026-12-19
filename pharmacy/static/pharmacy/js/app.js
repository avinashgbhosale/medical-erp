(() => {
    const navToggle = document.getElementById("nav-toggle");
    if (navToggle) {
        navToggle.addEventListener("click", () => {
            document.getElementById("main-nav").classList.toggle("is-open");
        });
    }
    document.querySelectorAll(".confirm-cancel").forEach((form) => {
        form.addEventListener("submit", (event) => {
            if (!window.confirm("Cancel this invoice and restore stock?")) event.preventDefault();
        });
    });
    const printButton = document.querySelector("[data-print-invoice]");
    if (printButton) printButton.addEventListener("click", () => window.print());
})();
