(() => {
    const form = document.getElementById("billing-form");
    if (!form) return;

    const searchInput = document.getElementById("medicine-search");
    const searchResults = document.getElementById("search-results");
    const cartBody = document.getElementById("cart-rows");
    const initialCart = form.dataset.initialCart;
    let cart = [];
    let results = [];
    let activeResult = -1;
    let searchTimer;

    const money = (value) => `₹${Number(value || 0).toFixed(2)}`;
    const escapeHtml = (value) => String(value ?? "").replace(/[&<>"']/g, (char) => ({
        "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
    }[char]));

    async function findMedicine(query, id) {
        const response = await fetch(`/api/medicines/search?q=${encodeURIComponent(query)}`);
        const payload = await response.json();
        return payload.results.find((item) => item.id === Number(id));
    }

    function renderResults() {
        if (!results.length) {
            searchResults.innerHTML = searchInput.value.trim()
                ? '<div class="search-empty">No matching medicine with stock.</div>'
                : "";
            searchResults.classList.toggle("is-visible", Boolean(searchInput.value.trim()));
            return;
        }
        searchResults.innerHTML = results.map((medicine, index) => `
            <button type="button" class="search-result ${index === activeResult ? "is-active" : ""}" data-index="${index}">
                <span><strong>${escapeHtml(medicine.name)}</strong><small>${escapeHtml(medicine.salt_composition)} · ${escapeHtml(medicine.rack_location || "No rack")}</small></span>
                <span class="result-stock">${medicine.stock_strips} strips · ₹${Number(medicine.mrp).toFixed(2)}<small>${escapeHtml(medicine.schedule)} · exp ${escapeHtml(medicine.nearest_expiry || "—")}</small></span>
            </button>`).join("");
        searchResults.classList.add("is-visible");
        searchResults.querySelectorAll(".search-result").forEach((button) => {
            button.addEventListener("click", () => addMedicine(results[Number(button.dataset.index)]));
        });
    }

    async function search() {
        const query = searchInput.value.trim();
        if (!query) {
            results = [];
            renderResults();
            return;
        }
        try {
            const response = await fetch(`/api/medicines/search?q=${encodeURIComponent(query)}`);
            const payload = await response.json();
            results = payload.results.filter((item) => item.stock_units > 0);
            activeResult = results.length ? 0 : -1;
            renderResults();
        } catch {
            searchResults.innerHTML = '<div class="search-empty">Medicine search is unavailable.</div>';
            searchResults.classList.add("is-visible");
        }
    }

    function selectedBatch(line) {
        return line.batches.find((batch) => Number(batch.id) === Number(line.batch_id));
    }

    function addMedicine(medicine) {
        const existing = cart.find((line) => line.medicine.id === medicine.id && !line.batch_id);
        if (existing) {
            existing.qty = Number(existing.qty) + 1;
        } else {
            cart.push({medicine, qty: 1, unit_mode: "strip", discount_pct: 0, batch_id: ""});
        }
        searchInput.value = "";
        results = [];
        renderResults();
        renderCart();
        searchInput.focus();
    }

    function lineAmounts(line) {
        const pack = Number(line.medicine.pack_size);
        const quantity = Math.max(0, Number(line.qty) || 0);
        let units = line.unit_mode === "tablet" ? quantity : quantity * pack;
        const allocations = [];
        if (line.batch_id) {
            allocations.push({batch: selectedBatch(line), units});
        } else {
            for (const batch of line.medicine.batches || []) {
                if (units <= 0) break;
                const take = Math.min(units, Number(batch.qty_units));
                allocations.push({batch, units: take});
                units -= take;
            }
        }
        return allocations.reduce((sum, allocation) => {
            const batchMrp = Number(allocation.batch?.mrp || line.medicine.mrp);
            const quantityInMode = line.unit_mode === "tablet"
                ? allocation.units
                : allocation.units / pack;
            const unitMrp = line.unit_mode === "tablet" ? batchMrp / pack : batchMrp;
            const gross = Math.round(unitMrp * quantityInMode * 100) / 100;
            const discount = Math.round(gross * Number(line.discount_pct || 0)) / 100;
            const net = Math.round((gross - discount) * 100) / 100;
            const taxable = Math.round((net / (1 + Number(line.medicine.gst_rate) / 100)) * 100) / 100;
            const tax = Math.round((net - taxable) * 100) / 100;
            const interstate = document.getElementById("customer-id").selectedOptions[0]?.dataset.state
                && document.getElementById("customer-id").selectedOptions[0].dataset.state !== form.dataset.storeState;
            const cgst = interstate ? 0 : Math.round(tax / 2 * 100) / 100;
            const sgst = interstate ? 0 : Math.round((tax - cgst) * 100) / 100;
            return {
                gross: sum.gross + gross,
                discount: sum.discount + discount,
                taxable: sum.taxable + taxable,
                cgst: sum.cgst + cgst,
                sgst: sum.sgst + sgst,
                igst: sum.igst + (interstate ? tax : 0),
                net: sum.net + net
            };
        }, {gross: 0, discount: 0, taxable: 0, cgst: 0, sgst: 0, igst: 0, net: 0});
    }

    function renderCart() {
        if (!cart.length) {
            cartBody.innerHTML = '<tr class="empty-cart"><td colspan="6">Search and add a medicine to begin.</td></tr>';
            updateTotals();
            return;
        }
        cartBody.innerHTML = cart.map((line, index) => {
            const availableBatches = line.medicine.batches || [];
            const amount = lineAmounts(line).net;
            return `<tr data-row="${index}">
                <td class="cart-medicine"><strong>${escapeHtml(line.medicine.name)}</strong><small>${escapeHtml(line.medicine.salt_composition)} · <span class="schedule-badge schedule-${escapeHtml(line.medicine.schedule.toLowerCase())}">${escapeHtml(line.medicine.schedule)}</span></small>
                    <select class="form-control batch-choice" aria-label="Batch">
                        <option value="">Auto (FEFO)</option>
                        ${availableBatches.map((batch) => `<option value="${batch.id}" ${Number(line.batch_id) === Number(batch.id) ? "selected" : ""}>${escapeHtml(batch.batch_no)} · exp ${escapeHtml(batch.expiry_date)} · ${batch.qty_units} units</option>`).join("")}
                    </select>
                    <button class="button-link substitute-button" type="button">Substitutes</button>
                    <div class="substitute-list"></div>
                </td>
                <td><select class="form-control unit-choice" aria-label="Unit"><option value="strip" ${line.unit_mode === "strip" ? "selected" : ""}>Strip</option><option value="tablet" ${line.unit_mode === "tablet" ? "selected" : ""}>Tablet</option></select></td>
                <td><input class="form-control qty-input" type="number" min="0.001" step="0.001" value="${escapeHtml(line.qty)}" aria-label="Quantity"></td>
                <td><input class="form-control discount-input" type="number" min="0" max="100" step="0.01" value="${escapeHtml(line.discount_pct)}" aria-label="Discount percent"></td>
                <td class="numeric line-amount">${money(amount)}</td>
                <td><button class="remove-line" type="button" aria-label="Remove ${escapeHtml(line.medicine.name)}">×</button></td>
            </tr>`;
        }).join("");

        cartBody.querySelectorAll("tr[data-row]").forEach((row) => {
            const index = Number(row.dataset.row);
            const line = cart[index];
            row.querySelector(".batch-choice").addEventListener("change", (event) => {
                line.batch_id = event.target.value;
                renderCart();
            });
            row.querySelector(".unit-choice").addEventListener("change", (event) => {
                line.unit_mode = event.target.value;
                renderCart();
            });
            row.querySelector(".qty-input").addEventListener("input", (event) => {
                line.qty = event.target.value;
                row.querySelector(".line-amount").textContent = money(lineAmounts(line).net);
                updateTotals();
            });
            row.querySelector(".discount-input").addEventListener("input", (event) => {
                line.discount_pct = event.target.value;
                row.querySelector(".line-amount").textContent = money(lineAmounts(line).net);
                updateTotals();
            });
            row.querySelector(".remove-line").addEventListener("click", () => {
                cart.splice(index, 1);
                renderCart();
            });
            row.querySelector(".substitute-button").addEventListener("click", () => showSubstitutes(line, row));
        });
        updateTotals();
    }

    async function showSubstitutes(line, row) {
        const container = row.querySelector(".substitute-list");
        container.textContent = "Looking for substitutes…";
        try {
            const response = await fetch(`/api/medicines/${line.medicine.id}/substitutes`);
            const payload = await response.json();
            if (!payload.results.length) {
                container.textContent = "No in-stock substitutes found.";
                return;
            }
            container.innerHTML = payload.results.map((item) =>
                `<button class="substitute-option" type="button" data-id="${item.id}">${escapeHtml(item.name)} · ${item.stock_strips} strips</button>`
            ).join("");
            container.querySelectorAll(".substitute-option").forEach((button) => {
                button.addEventListener("click", async () => {
                    const replacement = await findMedicine(button.textContent.split(" · ")[0], button.dataset.id);
                    if (replacement) {
                        line.medicine = replacement;
                        line.batch_id = "";
                        renderCart();
                    }
                });
            });
        } catch {
            container.textContent = "Could not load substitutes.";
        }
    }

    function updateTotals() {
        const totals = cart.reduce((sum, line) => {
            const amount = lineAmounts(line);
            sum.taxable += amount.taxable;
            sum.discount += amount.discount;
            sum.cgst += amount.cgst;
            sum.sgst += amount.sgst;
            sum.igst += amount.igst;
            return sum;
        }, {taxable: 0, discount: 0, cgst: 0, sgst: 0, igst: 0});
        const unrounded = totals.taxable + totals.cgst + totals.sgst + totals.igst;
        const rounded = Math.round(unrounded);
        document.getElementById("total-taxable").textContent = money(totals.taxable);
        document.getElementById("total-cgst").textContent = money(totals.cgst);
        document.getElementById("total-sgst").textContent = money(totals.sgst);
        document.getElementById("total-igst").textContent = money(totals.igst);
        document.getElementById("total-round").textContent = money(rounded - unrounded);
        document.getElementById("total-grand").textContent = money(rounded);
        const restricted = cart.some((line) => ["H", "H1", "X"].includes(line.medicine.schedule));
        document.getElementById("prescription-panel").classList.toggle("is-required", restricted);
        ["patient-name", "doctor-name"].forEach((id) => {
            const input = document.getElementById(id);
            input.required = restricted;
            input.classList.toggle("field-required", restricted);
        });
    }

    searchInput.addEventListener("input", () => {
        clearTimeout(searchTimer);
        searchTimer = setTimeout(search, 120);
    });
    searchInput.addEventListener("keydown", (event) => {
        if (event.key === "ArrowDown" && results.length) {
            event.preventDefault();
            activeResult = (activeResult + 1) % results.length;
            renderResults();
        } else if (event.key === "ArrowUp" && results.length) {
            event.preventDefault();
            activeResult = (activeResult - 1 + results.length) % results.length;
            renderResults();
        } else if (event.key === "Enter" && results.length) {
            event.preventDefault();
            addMedicine(results[Math.max(activeResult, 0)]);
        } else if (event.key === "Escape") {
            results = [];
            renderResults();
        }
    });
    document.getElementById("customer-id").addEventListener("change", (event) => {
        const option = event.target.selectedOptions[0];
        document.getElementById("customer-name").value = option?.dataset.name || "Walk-in Customer";
        document.getElementById("customer-phone").value = option?.dataset.phone || "";
        updateTotals();
    });
    document.addEventListener("keydown", (event) => {
        if (event.key === "F2") {
            event.preventDefault();
            searchInput.focus();
            searchInput.select();
        }
        if (event.key === "F9") {
            event.preventDefault();
            form.requestSubmit();
        }
    });
    form.addEventListener("submit", (event) => {
        if (!cart.length) {
            event.preventDefault();
            searchInput.focus();
            return;
        }
        const data = {
            items: cart.map((line) => ({
                medicine_id: line.medicine.id,
                medicine_name: line.medicine.name,
                qty: line.qty,
                unit_mode: line.unit_mode,
                discount_pct: line.discount_pct,
                batch_id: line.batch_id || null
            })),
            customer_id: document.getElementById("customer-id").value || null,
            customer_name: document.getElementById("customer-name").value,
            customer_phone: document.getElementById("customer-phone").value,
            patient_name: document.getElementById("patient-name").value,
            patient_phone: document.getElementById("patient-phone").value,
            doctor_name: document.getElementById("doctor-name").value,
            doctor_reg_no: document.getElementById("doctor-reg").value,
            payment_mode: document.getElementById("payment-mode").value
        };
        document.getElementById("cart-json").value = JSON.stringify(data);
    });

    async function restoreCart() {
        if (!initialCart) return;
        try {
            const data = JSON.parse(initialCart);
            document.getElementById("customer-id").value = data.customer_id || "";
            document.getElementById("customer-name").value = data.customer_name || "Walk-in Customer";
            document.getElementById("customer-phone").value = data.customer_phone || "";
            document.getElementById("patient-name").value = data.patient_name || "";
            document.getElementById("patient-phone").value = data.patient_phone || "";
            document.getElementById("doctor-name").value = data.doctor_name || "";
            document.getElementById("doctor-reg").value = data.doctor_reg_no || "";
            document.getElementById("payment-mode").value = data.payment_mode || "Cash";
            for (const item of data.items || []) {
                const medicine = await findMedicine(item.medicine_name || "", item.medicine_id);
                if (medicine) {
                    cart.push({
                        medicine,
                        qty: item.qty,
                        unit_mode: item.unit_mode || "strip",
                        discount_pct: item.discount_pct || 0,
                        batch_id: item.batch_id || ""
                    });
                }
            }
            renderCart();
        } catch {
            renderCart();
        }
    }

    renderCart();
    restoreCart();
    searchInput.focus();
})();
