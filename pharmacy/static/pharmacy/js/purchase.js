(() => {
    const form = document.getElementById("purchase-form");
    if (!form) return;
    const rows = document.getElementById("purchase-rows");
    const medicineData = new Map();
    document.querySelectorAll("#medicine-options option").forEach((option) => {
        medicineData.set(option.value, Number(option.dataset.id));
    });
    const money = (value) => `₹${Number(value || 0).toFixed(2)}`;

    function addRow(values = {}) {
        const row = document.createElement("tr");
        row.innerHTML = `<td><input class="form-control medicine-name-input" list="medicine-options" placeholder="Search medicine" value="${values.medicine_name || ""}" required></td>
            <td><input class="form-control batch-no" required value="${values.batch_no || ""}"></td>
            <td><input class="form-control expiry" placeholder="MM/YYYY" required value="${values.expiry_date || ""}"></td>
            <td><input class="form-control qty-strips" type="number" min="1" value="${values.qty_strips || 1}" required></td>
            <td><input class="form-control free-strips" type="number" min="0" value="${values.free_strips || 0}"></td>
            <td><input class="form-control purchase-rate" type="number" min="0" step="0.01" value="${values.purchase_rate || ""}" required></td>
            <td><input class="form-control mrp" type="number" min="0" step="0.01" value="${values.mrp || ""}" required></td>
            <td><input class="form-control gst-rate" type="number" min="0" step="1" value="${values.gst_rate || 12}" required></td>
            <td><input class="form-control discount" type="number" min="0" max="100" step="0.01" value="${values.discount_pct || 0}"></td>
            <td><button class="remove-line" type="button" aria-label="Remove row">×</button></td>`;
        rows.appendChild(row);
        const medicineInput = row.querySelector(".medicine-name-input");
        const update = () => {
            medicineInput.setCustomValidity(medicineData.has(medicineInput.value) ? "" : "Choose a medicine from the list.");
            updateTotal();
        };
        medicineInput.addEventListener("input", update);
        row.querySelectorAll("input").forEach((input) => input.addEventListener("input", update));
        row.querySelector(".remove-line").addEventListener("click", () => {
            row.remove();
            updateTotal();
        });
        update();
    }

    function updateTotal() {
        let total = 0;
        rows.querySelectorAll("tr").forEach((row) => {
            const qty = Number(row.querySelector(".qty-strips").value) || 0;
            const rate = Number(row.querySelector(".purchase-rate").value) || 0;
            const discount = Number(row.querySelector(".discount").value) || 0;
            const gst = Number(row.querySelector(".gst-rate").value) || 0;
            total += qty * rate * (1 - discount / 100) * (1 + gst / 100);
        });
        document.getElementById("purchase-total").textContent = money(total);
    }

    document.getElementById("add-purchase-row").addEventListener("click", () => addRow());
    form.addEventListener("submit", (event) => {
        const items = [];
        for (const row of rows.querySelectorAll("tr")) {
            const medicineName = row.querySelector(".medicine-name-input").value.trim();
            if (!medicineData.has(medicineName)) {
                event.preventDefault();
                row.querySelector(".medicine-name-input").setCustomValidity("Choose a medicine from the list.");
                row.querySelector(".medicine-name-input").reportValidity();
                return;
            }
            row.querySelector(".medicine-name-input").setCustomValidity("");
            items.push({
                medicine_id: medicineData.get(medicineName),
                batch_no: row.querySelector(".batch-no").value,
                expiry_date: row.querySelector(".expiry").value,
                qty_strips: row.querySelector(".qty-strips").value,
                free_strips: row.querySelector(".free-strips").value || 0,
                purchase_rate: row.querySelector(".purchase-rate").value,
                mrp: row.querySelector(".mrp").value,
                gst_rate: row.querySelector(".gst-rate").value,
                discount_pct: row.querySelector(".discount").value || 0
            });
        }
        document.getElementById("purchase-json").value = JSON.stringify({
            supplier: document.getElementById("purchase-supplier").value,
            bill_no: document.getElementById("bill-no").value,
            bill_date: document.getElementById("bill-date").value,
            items
        });
    });
    addRow();
})();
